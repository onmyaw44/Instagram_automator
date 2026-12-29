import json
import re

from . import assist, publish
from .db import (
    CHANNELS,
    FIELDS,
    FORMATS,
    THEMES,
    encode,
    event,
    now,
    one,
    revision,
    transaction,
)
from .workflow import (
    CATEGORIES,
    KINDS,
    account,
    add_source,
    approve_asset,
    approve_question,
    hold_jobs,
    produce,
    record_idea,
    schedule,
    utc_due,
    weekly,
    write_question,
)


def persist_solution(db, qid, version, answer):
    item = revision(db, qid)
    if item["current"] != version:
        raise ValueError("풀이 중 문항이 변경되었습니다.")
    if item["state"] == "approved":
        raise ValueError("승인된 내용의 풀이를 바꾸려면 먼저 보류하세요.")
    body = json.loads(item["body"])
    body["independent"] = answer.strip()[:500]
    db.execute(
        "UPDATE revisions SET body=? WHERE question=? AND version=?",
        (encode(body), qid, version),
    )


def ai_context(db, channel, source_id):
    source = one(
        db,
        "SELECT * FROM sources WHERE id=? AND channel=? AND verified=1",
        (source_id, channel),
    )
    preferences = [
        dict(row)
        for row in db.execute(
            """SELECT f.category,f.note FROM feedback f JOIN questions q ON q.id=f.question
                    WHERE q.channel=? AND f.accepted=1 ORDER BY f.id DESC LIMIT 15""",
            (channel,),
        )
    ]
    reference = account(db, channel)
    examples = [
        json.loads(row["body"])
        for row in db.execute(
            """SELECT r.body FROM revisions r JOIN questions q ON q.id=r.question
                  JOIN assets a ON a.question=q.id AND a.version=r.version
                  WHERE q.channel=? AND q.demo=0 AND q.state='approved' AND q.current=r.version
                    AND a.state='approved' GROUP BY q.id ORDER BY q.id DESC LIMIT 2""",
            (channel,),
        )
    ]
    return {
        "channel": CHANNELS[channel],
        "audience": "2028학년도 이후 수능 준비 고등학생",
        "source": dict(source),
        "accepted_feedback": preferences,
        "design": reference["theme"],
        "examples": examples,
    }


def run_action(action, data):
    ident = int(data.get("id") or 0)
    channel = data.get("channel", "")
    if action == "produce":
        aid = produce(
            ident,
            data.get("format", ""),
            data.get("theme", ""),
            data.get("note", ""),
            data.get("replace_id") or None,
        )
        return "/preview?id=" + str(aid), "새 제작물을 저장했습니다."
    if action == "tick":
        processed = publish.tick(test_only=True)
        return "/ops", f"예약된 테스트 작업 {processed}개를 처리했습니다."
    if action in ("insights", "reconcile", "result"):
        with transaction() as db:
            job = publish.current_job(db, ident)
        if action == "insights":
            publish.insights(job)
            msg = "Meta에서 반환한 성과를 저장했습니다."
        elif action == "result":
            require_confirmed(data)
            publish.confirm_result(job, data.get("external", ""))
            msg = "대상 계정의 게시 결과를 확인했습니다."
        else:
            msg = publish.reconcile(job)
        return f"/job?id={ident}", msg
    if action in ("candidates", "draft-ai", "topic-ai", "assist", "connect"):
        return external_action(action, data, ident, channel)
    with transaction(True) as db:
        if action == "idea":
            record_idea(db, data)
            return "/ideas", "아이디어 원문을 저장했습니다."
        if action == "source":
            add_source(db, data)
            return "/bank", "근거를 등록했습니다."
        if action == "question":
            qid = write_question(db, data, ident or None)
            return f"/question?id={qid}", "초안을 저장했습니다."
        if action == "solution":
            item = revision(db, ident)
            persist_solution(db, ident, item["current"], data["answer"])
            return f"/question?id={ident}", "독립 풀이 결과를 저장했습니다."
        if action in ("question-decision", "asset-decision"):
            require_confirmed(data)
            if data.get("decision") not in ("approved", "held"):
                raise ValueError("검수 결정을 선택하세요.")
            fn, path = (
                (approve_question, "question")
                if action == "question-decision"
                else (approve_asset, "preview")
            )
            fn(db, ident, data["decision"])
            return f"/{path}?id={ident}", "검수 결정을 기록했습니다."
        if action == "feedback":
            item = revision(db, ident)
            category = data.get("category")
            if category not in CATEGORIES or not data.get("note", "").strip():
                raise ValueError("분류와 피드백을 입력하세요.")
            db.execute(
                "INSERT INTO feedback(question,category,note,accepted,created) VALUES(?,?,?,?,?)",
                (
                    item["id"],
                    category,
                    data["note"],
                    int(data.get("accepted") == "yes"),
                    now(),
                ),
            )
            return f"/question?id={ident}", "피드백을 저장했습니다."
        if action == "theme":
            theme = data.get("theme", "")
            account(db, channel)
            if theme not in THEMES or not data.get("note", "").strip():
                raise ValueError("디자인과 선택 이유를 입력하세요.")
            found = db.execute(
                """SELECT 1 FROM assets a JOIN questions q ON q.id=a.question WHERE
                             q.channel=? AND q.demo=1 AND a.theme=? AND a.format='feed'""",
                (channel, theme),
            ).fetchone()
            if not found:
                raise ValueError("먼저 해당 채널의 디자인 시안을 제작하세요.")
            brand = data.get("brand", "").strip()
            if len(brand) > 15 or any(not char.isprintable() for char in brand):
                raise ValueError("브랜드 표기는 15자 이내로 입력하세요.")
            db.execute(
                "UPDATE accounts SET theme=?,theme_reason=? WHERE channel=?",
                (theme, data["note"], channel),
            )
            db.execute(
                "INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
                ("brand:" + channel, brand),
            )
            reason = data["note"] + (" · 브랜드 표기: " + brand if brand else "")
            db.execute(
                "INSERT INTO design_history(channel,theme,reason,created) VALUES(?,?,?,?)",
                (channel, theme, reason, now()),
            )
            return "/designs", "디자인 기준과 변경 이력을 저장했습니다."
        if action == "schedule":
            trial = data.get("trial") == "yes"
            if trial:
                require_confirmed(data)
            jid = schedule(
                db, ident, data.get("account", ""), utc_due(data.get("due", "")), trial
            )
            return f"/job?id={jid}", "발행 예약을 저장했습니다."
        if action == "weekly":
            booked, missing = weekly(db, channel, data.get("start", ""))
            return (
                "/calendar?channel=" + channel,
                f"{booked}건을 예약했고 승인 제작물이 부족한 {missing}건은 건너뛰었습니다.",
            )
        if action == "job-state":
            state_ = data.get("state", "")
            job = publish.current_job(db, ident)
            if state_ not in ("held", "cancelled") or job["state"] != "queued":
                raise ValueError("대기 중인 예약만 보류 또는 취소할 수 있습니다.")
            if json.loads(job["progress"] or "{}").get("posted"):
                raise ValueError("일부 게시가 완료되었습니다. 발행 기록을 확인하세요.")
            db.execute(
                "UPDATE jobs SET state=?,detail=?,updated=? WHERE id=?",
                (state_, "운영자가 예약 상태를 변경했습니다.", now(), ident),
            )
            event(
                db, job["channel"], state_, "운영자가 예약 상태를 변경했습니다.", ident
            )
            return f"/job?id={ident}", "예약 상태를 저장했습니다."
        if action == "pause":
            if channel == "all":
                db.execute(
                    "UPDATE settings SET value=CASE value WHEN '1' THEN '0' ELSE '1' END WHERE key='paused'"
                )
            else:
                account(db, channel)
                db.execute(
                    "UPDATE accounts SET paused=1-paused WHERE channel=?", (channel,)
                )
            return "/home", "발행 중지 설정을 변경했습니다."
        if action == "times":
            account(db, channel)
            times = [data.get(fmt, "") for fmt in FORMATS]
            if not all(
                re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", time) for time in times
            ):
                raise ValueError("시각을 HH:MM 형식으로 입력하세요.")
            db.execute(
                "UPDATE accounts SET feed_time=?,story_time=?,reel_time=? WHERE channel=?",
                (*times, channel),
            )
            return "/ops", "채널 발행 시각을 저장했습니다."
        if action == "settings":
            if data.get("reels") not in ("2", "3"):
                raise ValueError("주간 릴스 횟수를 선택하세요.")
            db.execute(
                "UPDATE settings SET value=? WHERE key='reels'", (data["reels"],)
            )
            return "/ops", "릴스 주간 목표를 저장했습니다."
        if action == "auto":
            require_confirmed(data)
            current = account(db, channel)
            if (
                current["mode"] != "live"
                or not db.execute(
                    """SELECT 1 FROM jobs WHERE channel=? AND account=?
                AND mode='live' AND first_trial=1 AND state='published'""",
                    (channel, current["account"]),
                ).fetchone()
            ):
                raise ValueError(
                    "이 계정의 첫 실제 시험 발행이 먼저 확인되어야 합니다."
                )
            db.execute("UPDATE accounts SET auto=1 WHERE channel=?", (channel,))
            return "/ops", "승인된 예약 작업의 자동 발행을 활성화했습니다."
    raise ValueError("알 수 없는 작업입니다.")


def require_confirmed(data):
    if data.get("confirmed") != "yes":
        raise ValueError("확인 항목을 체크하세요.")


def external_action(action, data, ident, channel):
    if action == "connect":
        mode = data.get("mode", "")
        target = (
            data.get("account", "").strip() if mode == "live" else "demo-" + channel
        )
        if (
            channel not in CHANNELS
            or mode not in ("test", "live")
            or (mode == "live" and not re.fullmatch(r"\d{3,32}", target))
        ):
            raise ValueError("유효한 채널과 Instagram 계정 ID를 입력하세요.")
        name = (
            "@" + publish.check_connection(channel, target)
            if mode == "live"
            else CHANNELS[channel] + " 테스트 계정"
        )
        with transaction(True) as db:
            current = account(db, channel)
            if (current["mode"], current["account"]) != (mode, target):
                if db.execute(
                    "SELECT 1 FROM jobs WHERE channel=? AND state='running'", (channel,)
                ).fetchone():
                    raise ValueError("현재 발행 작업이 끝난 뒤 연결을 변경하세요.")
                if db.execute(
                    "SELECT 1 FROM accounts WHERE channel<>? AND account=? AND mode=?",
                    (channel, target, mode),
                ).fetchone():
                    raise ValueError(
                        "두 과목에는 서로 다른 Instagram 계정을 연결해야 합니다."
                    )
                hold_jobs(db, "channel=?", (channel,), "계정 연결 변경으로 재확인 필요")
                db.execute(
                    "UPDATE accounts SET mode=?,account=?,label=?,auto=0 WHERE channel=?",
                    (mode, target, name, channel),
                )
        return "/ops", "채널 계정 연결을 저장했습니다."
    if action == "candidates":
        with transaction() as db:
            idea = one(db, "SELECT * FROM ideas WHERE id=?", (ident,))
            materials = dict(idea)
            materials.pop("candidates", None)
        mode = "ai" if data.get("method") == "ai" else "local"
        if mode == "ai":
            result = assist.ask(
                "items 배열에 후보 2~3개를 만든다. 각 항목은 title, objective, misconception, structure, format(feed/story/reel), evidence 문자열을 가진다. 확인된 사실이나 정답 승인을 선언하지 않는다.",
                materials,
            )
            options = result.get("items", [])
        else:
            options = assist.local_candidates(idea)
        save_candidates(ident, mode, options)
        return "/ideas", "선택할 수 있는 후보를 저장했습니다."
    if action in ("draft-ai", "topic-ai"):
        with transaction() as db:
            material = ai_context(db, channel, data.get("source", ""))
            idea = (
                one(db, "SELECT * FROM ideas WHERE id=?", (data["idea"],))
                if action == "draft-ai"
                else None
            )
        if action == "topic-ai":
            material["focus"] = data.get("focus", "")
            response = assist.ask(
                "본문 없이 소재만 제안한다. items 배열의 각 항목에는 title, objective, misconception, structure, format(feed/story/reel), evidence 문자열을 넣는다.",
                material,
            )
            with transaction(True) as db:
                iid = record_idea(
                    db,
                    {
                        "channel": channel,
                        "memo": data.get("focus", "").strip()
                        or material["source"]["title"],
                    },
                )
            save_candidates(iid, "ai", response.get("items"))
            return "/ideas", "근거에 기반한 소재 후보를 저장했습니다."
        index = data.get("candidate", "")
        if index and idea["candidates"]:
            options = json.loads(idea["candidates"])["items"]
            position = int(index)
            if not 0 <= position < len(options):
                raise ValueError("후보를 다시 선택하세요.")
            material["selected"] = options[position]
        else:
            raise ValueError("AI 초안으로 발전시킬 후보를 먼저 선택하세요.")
        material["original_memo"] = idea["memo"]
        result = assist.ask(
            "입력한 후보의 초안을 작성한다. title, unit, objective, misconception, question, answer, reason, conditions, exception, review를 문자열로 작성하고 kind에는 ox, comparison, condition, chart, review 중 하나를 넣는다.",
            material,
        )
        fields = {
            key: value[:5000]
            for key, value in result.items()
            if key in FIELDS and isinstance(value, str)
        }
        fields.update(
            channel=channel,
            source=data["source"],
            idea_id=idea["id"],
            kind=result.get("kind")
            if isinstance(result.get("kind"), str) and result["kind"] in KINDS
            else "ox",
            change="AI 초안 · 운영자 검수 대기",
        )
        with transaction(True) as db:
            qid = write_question(db, fields)
        return f"/question?id={qid}", "AI 초안을 저장했습니다. 내용 검수가 필요합니다."
    with transaction() as db:
        item = revision(db, ident)
        body = json.loads(item["body"])
        q_version = item["current"]
        context = (
            ai_context(db, item["channel"], item["source"])
            if data.get("role") == "edit"
            else {}
        )
    if data.get("role") == "solve":
        result = assist.ask(
            "입력에서 정답을 보지 않고 문제를 푼다. answer 및 rationale 문자열을 반환한다. O/X에는 O 또는 X로 답한다.",
            {
                key: body.get(key, "")
                for key in ("kind", "question", "conditions", "chart")
            },
        )
        if not isinstance(result.get("answer"), str) or not result["answer"].strip():
            raise ValueError("독립 풀이 답을 받지 못했습니다.")
        with transaction(True) as db:
            persist_solution(db, ident, q_version, result["answer"])
            if result["answer"].strip().casefold() != body[
                "answer"
            ].strip().casefold() and isinstance(result.get("rationale"), str):
                event(
                    db,
                    item["channel"],
                    "검수 쟁점",
                    "독립 풀이 불일치 · " + result["rationale"][:500],
                )
        return f"/question?id={ident}", "정답을 가린 AI 풀이를 저장했습니다."
    if not data.get("note", "").strip() or data.get("category") not in CATEGORIES:
        raise ValueError("수정 지시와 피드백 종류를 입력하세요.")
    context.update(body=body, note=data["note"], category=CATEGORIES[data["category"]])
    result = assist.ask(
        "수정 요청을 반영하고 변경된 항목만 본문과 같은 키의 문자열 값으로 반환한다. 주장이나 조건을 바꾸면 검수 쟁점을 review에 기록한다.",
        context,
    )
    editable = set(FIELDS) - {"independent", "change"}
    new_fields = {
        key: value[:5000]
        for key, value in result.items()
        if key in editable and isinstance(value, str)
    }
    if not new_fields:
        raise ValueError("AI 응답에 편집 가능한 필드가 없습니다.")
    with transaction(True) as db:
        if revision(db, ident)["current"] != q_version:
            raise ValueError("편집 중 문항이 변경되었습니다.")
        write_question(
            db,
            dict(body, **new_fields)
            | {"source": item["source"], "change": data["note"]},
            ident,
        )
        db.execute(
            "INSERT INTO feedback(question,category,note,accepted,created) VALUES(?,?,?,?,?)",
            (ident, data["category"], data["note"], 0, now()),
        )
    return f"/question?id={ident}", "편집 초안을 새 버전으로 저장했습니다."


def save_candidates(ident, mode, options):
    if not isinstance(options, list):
        raise ValueError("구성 후보를 받지 못했습니다.")
    items = [
        {
            key: str(option.get(key, ""))[:700]
            for key in (
                "title",
                "objective",
                "misconception",
                "structure",
                "format",
                "evidence",
            )
        }
        for option in options[:5]
        if isinstance(option, dict) and isinstance(option.get("title"), str)
    ]
    if not items:
        raise ValueError("구성 후보를 받지 못했습니다.")
    with transaction(True) as db:
        db.execute(
            "UPDATE ideas SET candidates=? WHERE id=?",
            (encode({"mode": mode, "items": items}), ident),
        )
