import json
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from .db import encode, event, now, one, revision, transaction
from .workflow import account, verify_asset

LOG = logging.getLogger("studio")
MAX_ATTEMPTS = 4
LATE_MINUTES = 45


class PublishError(Exception):
    def __init__(self, kind, detail):
        super().__init__(detail)
        self.kind = kind


def future(**interval):
    return (datetime.now(timezone.utc) + timedelta(**interval)).isoformat(
        timespec="seconds"
    )


class Meta:
    def __init__(self, channel):
        self.token = os.environ.get("IG_" + channel.upper() + "_TOKEN", "")
        version = os.environ.get("IG_GRAPH_VERSION", "")
        if (
            os.environ.get("STUDIO_ENABLE_LIVE") != "1"
            or not self.token
            or not re.fullmatch(r"v\d+\.\d+", version)
        ):
            raise PublishError(
                "auth", "실제 발행 설정, API 버전 또는 계정 토큰을 확인하세요."
            )
        self.base = "https://graph.instagram.com/" + version

    def call(self, path, params=None, post=False, publish=False):
        params = params or {}
        suffix = urlencode(params)
        url = self.base + "/" + path
        if not post and suffix:
            url += "?" + suffix
        request = Request(
            url,
            data=suffix.encode() if post else None,
            headers={"Authorization": "Bearer " + self.token},
            method="POST" if post else "GET",
        )
        try:
            with urlopen(request, timeout=20) as response:
                return json.load(response)
        except HTTPError as error:
            try:
                info = json.load(error).get("error", {})
            except (ValueError, AttributeError):
                info = {}
            code = info.get("code")
            if not isinstance(code, int):
                code = "—"
            detail = f"Meta 응답 HTTP {error.code}, 오류 코드 {code}"
            if code in (102, 190) or error.code in (401, 403):
                raise PublishError("auth", detail) from None
            if error.code >= 500:
                raise PublishError(
                    "uncertain" if publish else "retry", detail
                ) from None
            if error.code == 429 or code in (4, 17, 32, 613):
                raise PublishError("retry", detail) from None
            raise PublishError("failed", detail) from None
        except (URLError, TimeoutError, OSError, ValueError):
            raise PublishError(
                "uncertain" if publish else "retry", "Meta 응답을 확인할 수 없습니다."
            ) from None


def public_file(name):
    base = os.environ.get("STUDIO_PUBLIC_URL", "").rstrip("/")
    url = urlsplit(base)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise PublishError(
            "config", "Meta가 접근할 수 있는 공개 HTTPS 미디어 주소가 필요합니다."
        )
    token = secrets.token_urlsafe(32)
    with transaction(True) as db:
        db.execute("DELETE FROM media WHERE expires<?", (now(),))
        db.execute("INSERT INTO media VALUES(?,?,?)", (token, name, future(hours=2)))
    return f"{base}/media/{token}"


def checkpoint(job, progress):
    with transaction(True) as db:
        db.execute(
            "UPDATE jobs SET progress=?,container=?,updated=? WHERE id=? AND state='running'",
            (encode(progress), progress.get("container"), now(), job["id"]),
        )


def current_job(db, jid):
    return one(
        db,
        """SELECT j.*,a.format,a.files,q.demo,r.body
                       FROM jobs j JOIN assets a ON a.id=j.asset
                       JOIN questions q ON q.id=a.question JOIN revisions r ON r.question=q.id
                       AND r.version=a.version WHERE j.id=?""",
        (jid,),
    )


def check_target(db, job):
    target = account(db, job["channel"])
    if (target["mode"], target["account"]) != (job["mode"], job["account"]):
        raise PublishError("held", "계정 연결이 변경되었습니다.")
    if (
        target["paused"]
        or one(db, "SELECT value FROM settings WHERE key='paused'")["value"] == "1"
    ):
        raise PublishError("paused", "채널 또는 전체 발행이 일시 중지되었습니다.")
    if job["mode"] == "live" and (
        job["demo"] or not (target["auto"] or job["first_trial"])
    ):
        raise PublishError("held", "실제 발행 승인이 필요합니다.")
    asset = one(db, "SELECT * FROM assets WHERE id=?", (job["asset"],))
    item = revision(db, asset["question"])
    if item["channel"] != job["channel"] or asset["state"] != "approved":
        raise PublishError("held", "채널 또는 제작물 승인을 확인하세요.")
    try:
        verify_asset(item, asset)
    except ValueError as error:
        raise PublishError("held", str(error)) from None


def meta_publish(job):
    api = Meta(job["channel"])
    target = job["account"]
    if not re.fullmatch(r"\d{3,32}", target):
        raise PublishError("config", "Instagram 계정 ID가 올바르지 않습니다.")
    identity = api.call("me", {"fields": "user_id,username"})
    if target not in (str(identity.get("id", "")), str(identity.get("user_id", ""))):
        raise PublishError("auth", "서버 토큰의 계정이 예약 대상과 다릅니다.")
    files = json.loads(job["files"])
    images = [file for file in files if file.endswith(".jpg")]
    body = json.loads(job["body"])
    caption = "\n\n".join(body[key] for key in ("title", "question", "reason"))[:2100]
    progress = json.loads(job["progress"] or "{}")
    children = progress.setdefault("children", [])
    posted = progress.setdefault("posted", [])
    fmt = job["format"]

    def create(values):
        identifier = api.call(target + "/media", values, post=True).get("id")
        if not identifier:
            raise PublishError("retry", "미디어 컨테이너 ID를 받지 못했습니다.")
        return str(identifier)

    def ready(container):
        status = api.call(container, {"fields": "status_code"}).get("status_code")
        if status == "IN_PROGRESS":
            raise PublishError("processing", "Meta 미디어 처리 중입니다.")
        if status in ("ERROR", "EXPIRED"):
            raise PublishError(
                "processing_failed", "Meta 미디어 처리 실패 또는 만료입니다."
            )
        if status == "PUBLISHED":
            raise PublishError("uncertain", "컨테이너가 이미 발행된 상태입니다.")
        if status != "FINISHED":
            raise PublishError("processing", "미디어 상태를 확인하는 중입니다.")

    if progress.get("publishing"):
        raise PublishError("uncertain", "이전 게시 요청의 결과를 확인해야 합니다.")
    total = len(images) if fmt == "story" else 1
    while len(posted) < total:
        if not progress.get("container"):
            if fmt == "feed" and len(images) > 1:
                for file in images[len(children) :]:
                    children.append(
                        create(
                            {"image_url": public_file(file), "is_carousel_item": "true"}
                        )
                    )
                    checkpoint(job, progress)
                for child in children:
                    ready(child)
                values = {
                    "media_type": "CAROUSEL",
                    "children": ",".join(children),
                    "caption": caption,
                }
            elif fmt == "reel":
                video = next(file for file in files if file.endswith(".mp4"))
                values = {
                    "media_type": "REELS",
                    "video_url": public_file(video),
                    "caption": caption,
                }
            elif fmt == "story":
                values = {
                    "media_type": "STORIES",
                    "image_url": public_file(images[len(posted)]),
                }
            else:
                values = {"image_url": public_file(images[0]), "caption": caption}
            progress["container"] = create(values)
            checkpoint(job, progress)
        container = progress["container"]
        ready(container)
        with transaction(True) as db:
            check_target(db, job)
            progress["publishing"] = True
            db.execute(
                "UPDATE jobs SET progress=?,updated=? WHERE id=?",
                (encode(progress), now(), job["id"]),
            )
        try:
            result = api.call(
                target + "/media_publish",
                {"creation_id": container},
                post=True,
                publish=True,
            )
        except PublishError as error:
            if error.kind != "uncertain":
                progress["publishing"] = False
                checkpoint(job, progress)
            raise
        if not result.get("id"):
            raise PublishError("uncertain", "게시 요청 응답에 게시물 ID가 없습니다.")
        posted.append(str(result["id"]))
        progress.update(container=None, publishing=False)
        checkpoint(job, progress)
    return ",".join(posted)


def simulate(job):
    return f"test-{job['account']}-{job['id']}"


def recover_stale(db, test_only):
    old = db.execute(
        """SELECT id,channel FROM jobs WHERE state='running' AND updated<? AND (?=0 OR mode='test')""",
        (future(minutes=-15), int(test_only)),
    ).fetchall()
    for job in old:
        detail = "실행기가 중단되어 결과 확인이 필요합니다."
        db.execute(
            "UPDATE jobs SET state='uncertain',detail=?,updated=? WHERE id=?",
            (detail, now(), job["id"]),
        )
        event(db, job["channel"], "uncertain", detail, job["id"])


def tick(test_publish=simulate, live_publish=meta_publish, test_only=False):
    with transaction(True) as db:
        recover_stale(db, test_only)
        ids = [
            r["id"]
            for r in db.execute(
                """SELECT id FROM jobs WHERE state='queued' AND available<=? AND due<=? AND (?=0 OR mode='test')
                                             ORDER BY due,id LIMIT 50""",
                (now(), now(), int(test_only)),
            )
        ]
    processed = 0
    for jid in ids:
        with transaction(True) as db:
            job = current_job(db, jid)
            if (
                job["state"] != "queued"
                or job["available"] > now()
                or job["due"] > now()
            ):
                continue
            try:
                check_target(db, job)
                if job["due"] < future(minutes=-LATE_MINUTES):
                    raise PublishError(
                        "uncertain"
                        if json.loads(job["progress"] or "{}").get("posted")
                        else "skipped",
                        "발행 시각이 45분 이상 지났습니다. 진행 기록을 확인하세요.",
                    )
            except PublishError as error:
                if error.kind != "paused":
                    finish(db, job, error.kind, str(error))
                continue
            db.execute(
                "UPDATE jobs SET state='running',attempts=attempts+1,updated=? WHERE id=?",
                (now(), jid),
            )
        processed += 1
        try:
            external = (test_publish if job["mode"] == "test" else live_publish)(job)
            if not external:
                raise PublishError("uncertain", "게시물 ID를 확인할 수 없습니다.")
        except PublishError as error:
            with transaction(True) as db:
                latest = current_job(db, jid)
                if latest["state"] != "running":
                    continue
                if error.kind == "paused":
                    retry = True
                else:
                    retry = (
                        error.kind in ("retry", "processing")
                        and latest["attempts"] < MAX_ATTEMPTS
                    )
                if retry:
                    db.execute(
                        "UPDATE jobs SET state='queued',available=?,detail=?,updated=? WHERE id=?",
                        (
                            future(seconds=30 * min(latest["attempts"], 4)),
                            str(error),
                            now(),
                            jid,
                        ),
                    )
                else:
                    partial = json.loads(latest["progress"] or "{}").get("posted")
                    finish(db, job, "uncertain" if partial else error.kind, str(error))
        except Exception:
            with transaction(True) as db:
                if current_job(db, jid)["state"] == "running":
                    finish(
                        db,
                        job,
                        "uncertain",
                        "실행 오류가 발생했습니다. 외부 게시 결과 확인이 필요합니다.",
                    )
        else:
            with transaction(True) as db:
                if current_job(db, jid)["state"] == "running":
                    finish(
                        db,
                        job,
                        "simulated" if job["mode"] == "test" else "published",
                        "실제 계정에 게시되지 않았습니다."
                        if job["mode"] == "test"
                        else "게시물 ID 확인",
                        external,
                    )
    return processed


def finish(db, job, kind, detail, external=None):
    state = (
        kind
        if kind in ("held", "skipped", "uncertain", "simulated", "published")
        else "failed"
    )
    db.execute(
        "UPDATE jobs SET state=?,detail=?,external_id=?,updated=? WHERE id=?",
        (state, detail, external, now(), job["id"]),
    )
    event(db, job["channel"], kind, detail, job["id"])
    LOG.info("job=%s channel=%s result=%s", job["id"], job["channel"], kind)


def check_connection(channel, target):
    profile = Meta(channel).call("me", {"fields": "user_id,username"})
    if target not in (str(profile.get("id", "")), str(profile.get("user_id", ""))):
        raise ValueError("토큰의 계정과 등록한 계정 ID가 다릅니다.")
    return profile.get("username") or target


def reconcile(job):
    progress = json.loads(job["progress"] or "{}")
    if job["mode"] == "test":
        raise ValueError("테스트 발행은 외부 게시물 조회 대상이 아닙니다.")
    api = Meta(job["channel"])
    if progress.get("container"):
        state = api.call(str(progress["container"]), {"fields": "status_code"}).get(
            "status_code", "미확인"
        )
        return (
            "Meta 컨테이너 상태: "
            + str(state)
            + " · 게시된 경우 계정에서 게시물 ID를 확인하세요."
        )
    return "기록된 컨테이너가 없습니다. 대상 계정에서 게시 여부를 확인하세요."


def confirm_result(job, identifiers):
    if job["mode"] != "live" or job["state"] != "uncertain":
        raise ValueError("결과 확인이 필요한 실제 게시 작업을 선택하세요.")
    ids = [value.strip() for value in identifiers.split(",")]
    files = json.loads(job["files"])
    count = (
        sum(name.endswith(".jpg") for name in files) if job["format"] == "story" else 1
    )
    if (
        len(ids) != count
        or len(set(ids)) != count
        or any(not re.fullmatch(r"\d{3,32}", value) for value in ids)
    ):
        raise ValueError(f"서로 다른 게시물 ID {count}개를 입력하세요.")
    api = Meta(job["channel"])
    edge = "stories" if job["format"] == "story" else "media"
    items = api.call(
        job["account"] + "/" + edge, {"fields": "id,timestamp", "limit": 100}
    ).get("data", [])
    recent = {
        str(item.get("id"))
        for item in items
        if item.get("timestamp", "")[:10] >= job["due"][:10]
    }
    if not set(ids) <= recent:
        raise ValueError(
            "해당 계정의 발행일 이후 게시 목록에서 ID를 확인할 수 없습니다."
        )
    with transaction(True) as db:
        latest = current_job(db, job["id"])
        if latest["state"] != "uncertain":
            raise ValueError("발행 상태가 변경되었습니다.")
        for row in db.execute(
            "SELECT external_id FROM jobs WHERE account=? AND mode='live' AND id<>?",
            (job["account"], job["id"]),
        ):
            if set(ids).intersection((row["external_id"] or "").split(",")):
                raise ValueError("다른 발행 기록에 이미 연결된 게시물입니다.")
        finish(
            db,
            latest,
            "published",
            "운영자가 대상 계정의 게시물 ID를 확인했습니다.",
            ",".join(ids),
        )


def insights(job):
    if job["state"] != "published" or job["mode"] != "live":
        raise ValueError("실제 발행이 확인된 게시물에서만 성과를 조회할 수 있습니다.")
    api = Meta(job["channel"])
    metrics = {}
    expected = ["reach", "views", "shares"] + (
        [] if job["format"] == "story" else ["saved"]
    )
    if job["format"] == "reel":
        expected += ["ig_reels_avg_watch_time", "ig_reels_video_view_total_time"]
    for mid in job["external_id"].split(","):
        result = {}
        for metric in expected:
            try:
                for entry in api.call(mid + "/insights", {"metric": metric}).get(
                    "data", []
                ):
                    if entry.get("name") == metric:
                        values = entry.get("values") or []
                        value = entry.get("total_value", {}).get(
                            "value", values[-1].get("value") if values else None
                        )
                        if type(value) in (int, float):
                            result[metric] = value
            except PublishError as error:
                if error.kind != "failed":
                    raise
        metrics[mid] = result
    with transaction(True) as db:
        db.execute("UPDATE jobs SET metrics=? WHERE id=?", (encode(metrics), job["id"]))
