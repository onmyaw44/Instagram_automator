import ast
import json
import math
import operator
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

from .db import (
    CHANNELS,
    FIELDS,
    FORMATS,
    SEOUL,
    encode,
    event,
    now,
    one,
    revision,
    transaction,
)
from .render import chart_values, digest, render

KINDS = {
    "ox": "O/X",
    "comparison": "개념 비교",
    "condition": "조건 확인",
    "chart": "자료 해석",
    "review": "복습",
}
CATEGORIES = {
    "accuracy": "정확성",
    "explanation": "설명",
    "style": "문체",
    "design": "디자인",
}
STATES = {
    "draft": "검수 대기",
    "approved": "승인",
    "held": "보류",
    "ready": "제작 완료",
    "queued": "예약 완료",
    "running": "발행 처리 중",
    "published": "발행 완료",
    "simulated": "테스트 발행 완료",
    "failed": "실패",
    "uncertain": "결과 확인 필요",
    "cancelled": "취소",
    "obsolete": "이전 버전",
    "skipped": "건너뜀",
}


def valid_url(value):
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError("출처와 참고 링크는 HTTPS 주소로 입력하세요.")
    return value


def choice(value, options, message):
    if value not in options:
        raise ValueError(message)
    return value


def account(db, channel):
    choice(channel, CHANNELS, "과목을 선택하세요.")
    return one(db, "SELECT * FROM accounts WHERE channel=?", (channel,))


def record_idea(db, data):
    memo = data.get("memo", "")
    url = data.get("url", "").strip()
    if not memo.strip() and not url:
        raise ValueError("메모나 참고 링크를 입력하세요.")
    channel = data.get("channel") or None
    fmt = data.get("format") or None
    if channel:
        choice(channel, CHANNELS, "과목을 선택하세요.")
    if fmt:
        choice(fmt, FORMATS, "형식을 선택하세요.")
    return db.execute(
        "INSERT INTO ideas(memo,url,channel,format,created) VALUES(?,?,?,?,?)",
        (memo, valid_url(url) if url else "", channel, fmt, now()),
    ).lastrowid


def add_source(db, data):
    verified = int(data.get("verified") == "yes")
    fields = [
        data.get(key, "").strip()
        for key in ("title", "url", "version", "locator", "excerpt", "license")
    ]
    if not fields[0] or verified and not all(fields):
        raise ValueError(
            "확인된 근거는 제목, 주소, 버전, 위치, 발췌, 이용 조건이 필요합니다."
        )
    if fields[1]:
        valid_url(fields[1])
    channel = account(db, data.get("channel"))["channel"]
    return db.execute(
        """INSERT INTO sources(channel,title,url,version,locator,excerpt,license,verified,created)
                         VALUES(?,?,?,?,?,?,?,?,?)""",
        (channel, *fields, verified, now()),
    ).lastrowid


def write_question(db, data, qid=None):
    previous = revision(db, qid) if qid else None
    channel = (
        previous["channel"] if previous else account(db, data.get("channel"))["channel"]
    )
    idea_id = data.get("idea_id") or None
    if idea_id and not previous:
        idea = one(db, "SELECT * FROM ideas WHERE id=?", (idea_id,))
        if idea["channel"] and idea["channel"] != channel:
            raise ValueError("아이디어와 문제의 과목이 다릅니다.")
    source_id = data.get("source") or None
    if (
        source_id
        and one(db, "SELECT * FROM sources WHERE id=?", (source_id,))["channel"]
        != channel
    ):
        raise ValueError("같은 과목의 근거를 선택하세요.")
    body = {key: data.get(key, "").strip() for key in FIELDS}
    body["kind"] = choice(data.get("kind", "ox"), KINDS, "문제 유형을 선택하세요.")
    if not body["title"]:
        raise ValueError("제목을 입력하세요.")
    version = previous["current"] + 1 if previous else 1
    if previous:
        invalidate(db, qid, "문제 내용 변경으로 재승인이 필요합니다.")
        if (
            body["question"] != json.loads(previous["body"])["question"]
            or any(
                body[key] != json.loads(previous["body"]).get(key, "")
                for key in ("answer", "conditions", "reason")
            )
            or str(source_id or "") != str(previous["source"] or "")
        ):
            body["independent"] = ""
        db.execute(
            "UPDATE questions SET current=?,state='draft' WHERE id=?", (version, qid)
        )
    else:
        qid = db.execute(
            """INSERT INTO questions(channel,idea_id,current,state,created)
                            VALUES(?,?,1,'draft',?)""",
            (channel, idea_id, now()),
        ).lastrowid
    db.execute(
        "INSERT INTO revisions VALUES(?,?,?,?,?)",
        (qid, version, encode(body), source_id, now()),
    )
    return qid


def hold_jobs(db, condition, arguments, detail):
    rows = db.execute(
        f"SELECT * FROM jobs WHERE state='queued' AND {condition}", arguments
    ).fetchall()
    for job in rows:
        progress = json.loads(job["progress"] or "{}")
        state = (
            "uncertain"
            if progress.get("posted") or progress.get("publishing")
            else "held"
        )
        db.execute(
            "UPDATE jobs SET state=?,detail=?,updated=? WHERE id=?",
            (state, detail, now(), job["id"]),
        )
        event(db, job["channel"], state, detail, job["id"])


def invalidate(db, qid, detail):
    active = db.execute(
        """SELECT 1 FROM jobs WHERE state='running'
                          AND asset IN (SELECT id FROM assets WHERE question=?)""",
        (qid,),
    ).fetchone()
    if active:
        raise ValueError("현재 발행 중입니다. 처리 결과를 확인한 뒤 변경하세요.")
    hold_jobs(db, "asset IN (SELECT id FROM assets WHERE question=?)", (qid,), detail)
    db.execute(
        "UPDATE assets SET state='obsolete' WHERE question=? AND state IN ('ready','approved')",
        (qid,),
    )


def calculate(expression):
    if len(expression) > 100:
        raise ValueError("계산식이 너무 깁니다.")
    left, separator, right = expression.partition("=")
    if not separator:
        raise ValueError("계산식은 2 * 3 = 6 형태로 입력하세요.")
    operations = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
    }

    def visit(node):
        if (
            isinstance(node, ast.Constant)
            and type(node.value) in (int, float)
            and abs(node.value) <= 1e12
        ):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            return (-1 if isinstance(node.op, ast.USub) else 1) * visit(node.operand)
        if isinstance(node, ast.BinOp) and type(node.op) in operations:
            return operations[type(node.op)](visit(node.left), visit(node.right))
        raise ValueError("계산 확인에는 숫자와 사칙연산만 사용할 수 있습니다.")

    try:
        return math.isclose(
            visit(ast.parse(left.strip(), mode="eval").body),
            visit(ast.parse(right.strip(), mode="eval").body),
            rel_tol=1e-9,
            abs_tol=1e-12,
        )
    except (SyntaxError, ZeroDivisionError, OverflowError) as error:
        raise ValueError("계산식이나 분모를 확인하세요.") from error


def inspect_question(db, item):
    body = json.loads(item["body"])
    issues, warnings = [], []
    for key in (
        "title",
        "unit",
        "objective",
        "question",
        "answer",
        "reason",
        "conditions",
        "exception",
    ):
        if not body.get(key):
            issues.append(FIELDS[key] + " 입력 필요")
    if body.get("kind") == "ox" and body.get("answer") not in ("O", "X"):
        issues.append("O/X 문항의 정답은 O 또는 X로 입력하세요.")
    if body.get("reason") and body["reason"] == body.get("question"):
        issues.append("해설이 문제 문장과 같습니다.")
    if not item["demo"]:
        if (
            not item["source"]
            or not one(
                db, "SELECT verified FROM sources WHERE id=?", (item["source"],)
            )["verified"]
        ):
            issues.append("확인된 근거가 필요합니다.")
        if not body.get("independent"):
            issues.append("독립 풀이 결과가 필요합니다.")
        elif (
            body["independent"].strip().casefold()
            != body.get("answer", "").strip().casefold()
        ):
            issues.append("독립 풀이와 정답이 다릅니다.")
    if body.get("review"):
        issues.append("미해결 검수 쟁점: " + body["review"])
    try:
        if body.get("calculation") and not calculate(body["calculation"]):
            issues.append("계산 결과가 기재된 값과 다릅니다.")
        chart_values(body.get("chart", ""))
    except ValueError as error:
        issues.append(str(error))
    if re.search("항상|모든|오직|반드시|절대", body.get("question", "")):
        warnings.append("전칭 표현이 제시한 조건에서 성립하는지 확인하세요.")
    if re.search("그리고|뿐만 아니라|동시에", body.get("question", "")):
        warnings.append("판단해야 할 독립 주장이 여러 개 섞여 있는지 확인하세요.")
    if re.search(
        "법률|제도|통계|최근|현재|20[0-9]{2}년",
        body.get("question", "") + body.get("reason", ""),
    ):
        warnings.append("자료의 적용 시점과 개정 여부를 확인하세요.")
    if re.search(
        r"정답률|출제 확정|무조건 출제|꼭 알아야 할|놀라운 비밀",
        body.get("title", "") + body.get("reason", ""),
    ):
        warnings.append("출제·정답률 단정이나 과장된 표현에 근거가 있는지 확인하세요.")
    return issues, warnings


def audit(db, item, decision, asset=None):
    db.execute(
        "INSERT INTO approvals(question,version,asset,actor,decision,created) VALUES(?,?,?,?,?,?)",
        (item["id"], item["current"], asset, "운영자", decision, now()),
    )


def approve_question(db, qid, decision):
    item = revision(db, qid)
    if decision == "approved":
        issues, _ = inspect_question(db, item)
        if issues:
            raise ValueError(" · ".join(issues))
    else:
        invalidate(db, qid, "문제 검수가 보류되었습니다.")
    db.execute("UPDATE questions SET state=? WHERE id=?", (decision, qid))
    audit(db, item, decision)


def produce(qid, fmt, theme, note="", replace_id=None):
    choice(fmt, FORMATS, "제작 형식을 선택하세요.")
    with transaction() as db:
        item = revision(db, qid)
        selected = account(db, item["channel"])["theme"]
        if item["state"] != "approved" and not item["demo"]:
            raise ValueError("먼저 문제 내용을 승인하세요.")
        if not item["demo"] and (not selected or theme and theme != selected):
            raise ValueError("채널 디자인을 먼저 확정하세요.")
        theme = theme or selected or "paper"
        body = json.loads(item["body"])
        brand = db.execute(
            "SELECT value FROM settings WHERE key=?", ("brand:" + item["channel"],)
        ).fetchone()
        if brand and not item["demo"]:
            body["brand"] = brand["value"]
        if item["source"]:
            ref = one(db, "SELECT * FROM sources WHERE id=?", (item["source"],))
            body["source_label"] = (
                f"{ref['title']} · {ref['version']}\n{ref['locator']}"
            )
    files, checks, checksum = render(
        body, item["channel"], fmt, theme, bool(item["demo"])
    )
    try:
        with transaction(True) as db:
            current = revision(db, qid)
            if (current["current"], current["state"]) != (
                item["current"],
                item["state"],
            ):
                raise ValueError("제작 중 문제가 변경되었습니다. 다시 제작하세요.")
            if (
                not current["demo"]
                and account(db, current["channel"])["theme"] != theme
            ):
                raise ValueError("제작 중 채널 디자인이 변경되었습니다.")
            if replace_id:
                old = one(db, "SELECT * FROM assets WHERE id=?", (replace_id,))
                if old["question"] != qid or old["format"] != fmt:
                    raise ValueError("같은 문제와 형식의 제작물을 선택하세요.")
                if db.execute(
                    "SELECT 1 FROM jobs WHERE asset=? AND state='running'",
                    (replace_id,),
                ).fetchone():
                    raise ValueError("현재 발행 중인 제작물입니다.")
                db.execute(
                    "UPDATE assets SET state='obsolete' WHERE id=?", (replace_id,)
                )
                hold_jobs(db, "asset=?", (replace_id,), "제작물 변경으로 재승인 필요")
            return db.execute(
                """INSERT INTO assets(question,version,format,theme,files,checks,digest,state,created,change_note)
                                 VALUES(?,?,?,?,?,?,?,'ready',?,?)""",
                (
                    qid,
                    item["current"],
                    fmt,
                    theme,
                    encode(files),
                    encode(checks),
                    checksum,
                    now(),
                    note,
                ),
            ).lastrowid
    except BaseException:
        import shutil

        from .render import media_path

        shutil.rmtree(media_path(files[0]).parent)
        raise


def verify_asset(item, asset):
    if item["current"] != asset["version"] or item["state"] != "approved":
        raise ValueError("현재 문제 버전의 내용 승인이 필요합니다.")
    body = json.loads(item["body"])
    checks = json.loads(asset["checks"])
    if checks["answer"] != body["answer"] or checks["conditions"] != body["conditions"]:
        raise ValueError("정답 또는 조건이 승인된 원본과 다릅니다.")
    try:
        if digest(json.loads(asset["files"])) != asset["digest"]:
            raise ValueError("제작물 파일이 변경되었습니다.")
    except OSError:
        raise ValueError("제작물 파일이 누락되었습니다.") from None


def approve_asset(db, aid, decision):
    asset = one(db, "SELECT * FROM assets WHERE id=?", (aid,))
    item = revision(db, asset["question"])
    if asset["state"] == "obsolete":
        raise ValueError("이전 제작물은 다시 승인할 수 없습니다.")
    if decision == "approved":
        verify_asset(item, asset)
    else:
        if db.execute(
            "SELECT 1 FROM jobs WHERE asset=? AND state='running'", (aid,)
        ).fetchone():
            raise ValueError("현재 발행 중인 제작물입니다.")
        hold_jobs(db, "asset=?", (aid,), "제작물 검수 보류")
    db.execute("UPDATE assets SET state=? WHERE id=?", (decision, aid))
    audit(db, item, decision, aid)


def utc_due(value):
    try:
        dt = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        raise ValueError("서울 기준 발행 날짜와 시각을 입력하세요.") from None
    if "T" not in value or dt.tzinfo is not None:
        raise ValueError("서울 기준 발행 날짜와 시각을 입력하세요.")
    return (
        dt.replace(tzinfo=SEOUL).astimezone(timezone.utc).isoformat(timespec="seconds")
    )


def schedule(db, aid, target, due, trial=False):
    asset = one(db, "SELECT * FROM assets WHERE id=?", (aid,))
    item = revision(db, asset["question"])
    current = account(db, item["channel"])
    mode = current["mode"]
    if target != current["account"]:
        raise ValueError("이 제작물의 발행 대상 계정이 다릅니다.")
    if asset["state"] != "approved":
        raise ValueError("최종 승인된 제작물만 예약할 수 있습니다.")
    verify_asset(item, asset)
    if mode == "live":
        if item["demo"]:
            raise ValueError("디자인 검토용 예시는 실제 계정에 예약할 수 없습니다.")
        if trial and (
            current["auto"]
            or db.execute(
                """SELECT 1 FROM jobs WHERE account=? AND mode='live' AND first_trial=1
               AND asset<>? AND state IN ('queued','running','published','uncertain')""",
                (target, aid),
            ).fetchone()
        ):
            raise ValueError("이미 처리 중이거나 성공한 첫 시험 발행이 있습니다.")
        if not trial and not current["auto"]:
            raise ValueError("첫 시험 발행 확인 후 자동 발행을 활성화하세요.")
    old = db.execute(
        "SELECT * FROM jobs WHERE mode=? AND account=? AND asset=?", (mode, target, aid)
    ).fetchone()
    if old and (
        old["state"] not in ("queued", "held", "cancelled", "skipped")
        or old["container"]
        or old["progress"]
    ):
        raise ValueError("이미 실행된 제작물입니다. 발행 기록을 확인하세요.")
    duplicate = db.execute(
        """
        SELECT 1 FROM jobs j JOIN assets a ON a.id=j.asset
        WHERE j.account=? AND j.mode=? AND a.question=? AND a.version=? AND a.format=?
        AND a.id<>? AND j.state IN ('queued','running','published','simulated','uncertain')
        """,
        (target, mode, asset["question"], asset["version"], asset["format"], aid),
    ).fetchone()
    if duplicate:
        raise ValueError(
            "같은 문제 버전과 형식의 제작물이 이미 이 계정의 발행 기록에 있습니다."
        )
    collision = db.execute(
        """SELECT 1 FROM jobs j JOIN assets a ON a.id=j.asset
                              WHERE j.account=? AND j.mode=? AND a.format=? AND j.due=?
                              AND j.state IN ('queued','running','published','simulated','uncertain') AND j.asset<>?""",
        (target, mode, asset["format"], due, aid),
    ).fetchone()
    if collision:
        raise ValueError("같은 계정·형식·시각에 이미 예약이 있습니다.")
    if old:
        db.execute(
            """UPDATE jobs SET due=?,available=?,state='queued',first_trial=?,detail=NULL,updated=? WHERE id=?""",
            (due, due, int(trial), now(), old["id"]),
        )
        return old["id"]
    return db.execute(
        """INSERT INTO jobs(asset,channel,account,mode,due,state,available,first_trial,updated)
                         VALUES(?,?,?,?,?,'queued',?,?,?)""",
        (aid, item["channel"], target, mode, due, due, int(trial), now()),
    ).lastrowid


def weekly(db, channel, first):
    current = account(db, channel)
    try:
        start = date.fromisoformat(first)
    except ValueError:
        raise ValueError("주간 시작 날짜를 입력하세요.") from None
    reels = int(one(db, "SELECT value FROM settings WHERE key='reels'")["value"])
    reel_days = (1, 4) if reels == 2 else (0, 2, 4)
    booked, missing = 0, 0
    for day in range(7):
        for fmt in FORMATS:
            if fmt == "reel" and day not in reel_days:
                continue
            slot = utc_due(f"{start + timedelta(days=day)}T{current[fmt + '_time']}")
            if slot < now():
                continue
            if db.execute(
                """SELECT 1 FROM jobs j JOIN assets a ON a.id=j.asset WHERE
                j.account=? AND j.mode=? AND a.format=? AND j.due=? AND
                j.state IN ('queued','running','published','simulated','uncertain')""",
                (current["account"], current["mode"], fmt, slot),
            ).fetchone():
                continue
            asset = db.execute(
                """SELECT a.id FROM assets a JOIN questions q ON q.id=a.question
                WHERE q.channel=? AND a.format=? AND a.state='approved' AND q.state='approved'
                AND a.version=q.current AND (q.demo=0 OR ?='test')
                AND NOT EXISTS(SELECT 1 FROM jobs j JOIN assets prior ON prior.id=j.asset
                    WHERE j.mode=? AND j.account=? AND prior.question=a.question AND prior.version=a.version
                    AND prior.format=a.format AND (prior.id=a.id OR j.state IN ('queued','running','published','simulated','uncertain')))
                ORDER BY a.id LIMIT 1""",
                (channel, fmt, current["mode"], current["mode"], current["account"]),
            ).fetchone()
            if asset:
                schedule(db, asset["id"], current["account"], slot)
                booked += 1
            else:
                missing += 1
                event(db, channel, "skipped", f"{fmt} · {slot} 승인된 제작물 부족")
    return booked, missing
