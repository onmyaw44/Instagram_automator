import base64
import logging
import os
import re
import secrets
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from mimetypes import guess_type
from urllib.parse import parse_qs, quote, urlsplit

from . import publish
from .actions import run_action
from .db import (
    ROOT,
    now,
    transaction,
)
from .render import media_path
from .views import CSRF, frame, link, render_page

LOG = logging.getLogger("studio")


def query(raw):
    return {
        key: values[-1]
        for key, values in parse_qs(
            raw, keep_blank_values=True, max_num_fields=100
        ).items()
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "Studio"
    sys_version = ""

    def log_message(self, format, *args):
        # 요청 URL과 헤더를 기록하지 않는다. 공개 미디어 주소도 일회성 비밀이다.
        return

    def authenticate(self):
        password = os.environ.get("STUDIO_ADMIN_PASSWORD")
        if not password:
            return True
        expected = "Basic " + base64.b64encode(("admin:" + password).encode()).decode()
        received = self.headers.get("Authorization", "")
        if received.isascii() and secrets.compare_digest(received, expected):
            return True
        self.send_response(HTTPStatus.UNAUTHORIZED)
        self.send_header("WWW-Authenticate", 'Basic realm="Studio", charset="UTF-8"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        return False

    def common(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
        )
        self.send_header("Cache-Control", "no-store")

    def html(self, status, body):
        payload = body.encode()
        self.send_response(status)
        self.common()
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def file(self, path, download=False):
        length = path.stat().st_size
        start, end = 0, length - 1
        partial = False
        content_range = self.headers.get("Range", "")
        if content_range:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", content_range)
            if match and (match[1] or match[2]):
                if match[1]:
                    start = int(match[1])
                    end = min(end, int(match[2])) if match[2] else end
                else:
                    start = max(0, length - int(match[2]))
                partial = True
            if not partial or start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{length}")
                self.end_headers()
                return
        self.send_response(206 if partial else 200)
        self.common()
        self.send_header(
            "Content-Type", guess_type(path.name)[0] or "application/octet-stream"
        )
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{length}")
        if download:
            self.send_header(
                "Content-Disposition", f'attachment; filename="{path.name}"'
            )
        self.end_headers()
        if self.command != "HEAD":
            with path.open("rb") as stream:
                stream.seek(start)
                remaining = end - start + 1
                while remaining:
                    block = stream.read(min(65536, remaining))
                    if not block:
                        break
                    self.wfile.write(block)
                    remaining -= len(block)

    def error_page(self, status, reason, back="/home"):
        safe_back = (
            back if re.fullmatch(r"/[a-z]+(?:\?[a-z0-9=&-]+)?", back) else "/home"
        )
        self.html(
            status,
            frame(
                "home",
                "작업 확인",
                reason,
                link(
                    "이전 화면", "/home" if not safe_back else safe_back, "button quiet"
                ),
            ),
        )

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        uri = urlsplit(self.path)
        try:
            if uri.path.startswith("/media/"):
                token = uri.path.removeprefix("/media/")
                if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
                    raise FileNotFoundError
                with transaction() as db:
                    grant = db.execute(
                        "SELECT file FROM media WHERE token=? AND expires>?",
                        (token, now()),
                    ).fetchone()
                if not grant:
                    raise FileNotFoundError
                self.file(media_path(grant["file"]))
                return
            if not self.authenticate():
                return
            if uri.path in ("/static/studio.css", "/static/studio.js"):
                self.file(ROOT / uri.path.lstrip("/"))
            elif uri.path.startswith("/files/"):
                self.file(
                    media_path(uri.path.removeprefix("/files/")),
                    query(uri.query).get("download") == "1",
                )
            else:
                self.html(200, render_page(uri.path, query(uri.query)))
        except FileNotFoundError:
            self.error_page(404, "페이지 또는 파일을 찾을 수 없습니다.")
        except (ValueError, KeyError) as error:
            self.error_page(400, str(error))
        except (BrokenPipeError, ConnectionResetError):
            return

    def do_POST(self):
        if not self.authenticate():
            return
        uri = urlsplit(self.path)
        try:
            if not uri.path.startswith("/action/"):
                self.error_page(404, "작업을 찾을 수 없습니다.")
                return
            length = int(self.headers.get("Content-Length", "0"))
            if (
                not 0 < length <= 150000
                or self.headers.get_content_type()
                != "application/x-www-form-urlencoded"
            ):
                raise ValueError("입력 형식 또는 크기를 확인하세요.")
            data = query(self.rfile.read(length).decode())
            if data.get("csrf") != CSRF:
                self.error_page(403, "화면을 새로고침한 후 다시 시도하세요.")
                return
            path, message = run_action(uri.path.rsplit("/", 1)[-1], data)
            self.send_response(303)
            self.common()
            self.send_header(
                "Location",
                path + ("&" if "?" in path else "?") + "message=" + quote(message),
            )
            self.end_headers()
        except (ValueError, KeyError, publish.PublishError) as error:
            back = urlsplit(self.headers.get("Referer", ""))
            self.error_page(
                400,
                str(error),
                back.path
                + (
                    "?" + back.query.split("&message=", 1)[0]
                    if back.query and not back.query.startswith("message=")
                    else ""
                ),
            )
        except Exception:
            LOG.error("관리 화면 작업 처리 오류", exc_info=False)
            self.error_page(
                500, "처리 중 오류가 발생했습니다. 서버 환경과 작업 상태를 확인하세요."
            )


def serve(host, port):
    password = os.environ.get("STUDIO_ADMIN_PASSWORD", "")
    if (
        host not in ("127.0.0.1", "::1", "localhost")
        or os.environ.get("STUDIO_ENABLE_LIVE") == "1"
    ) and len(password) < 16:
        raise SystemExit(
            "외부 접근 또는 실제 발행을 사용하려면 16자 이상의 STUDIO_ADMIN_PASSWORD를 설정하세요."
        )
    with ThreadingHTTPServer((host, port), Handler) as server:
        LOG.info("운영 화면 http://%s:%s", host, port)
        server.serve_forever()
