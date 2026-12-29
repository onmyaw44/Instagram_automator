import html
import json
import secrets
from datetime import date, datetime, timedelta
from urllib.parse import quote

from . import publish
from .db import (
    CHANNELS,
    FIELDS,
    FORMATS,
    SEOUL,
    THEMES,
    datefmt,
    one,
    revision,
    transaction,
)
from .workflow import (
    CATEGORIES,
    KINDS,
    STATES,
    account,
    inspect_question,
)

CSRF = secrets.token_urlsafe(32)
NAV = [
    ("home", "전체 현황", "⊞"),
    ("ideas", "아이디어 보관함", "◇"),
    ("bank", "문제 검수함", "▤"),
    ("assets", "제작물 보관함", "▧"),
    ("calendar", "발행 달력", "▦"),
    ("ops", "운영 · 성과", "⌁"),
]
STATE_CLASS = {
    "published": "good",
    "simulated": "good",
    "approved": "good",
    "queued": "info",
    "ready": "info",
    "uncertain": "warn",
    "failed": "warn",
    "held": "warn",
}


def esc(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def state(value):
    return f'<span class="pill {STATE_CLASS.get(value, "")}">{esc(STATES.get(value, value))}</span>'


def hidden(name, value):
    return f'<input type="hidden" name="{esc(name)}" value="{esc(value)}">'


def form(action, body, class_="form"):
    return f'<form method="post" action="/action/{action}" class="{class_}">{hidden("csrf", CSRF)}{body}</form>'


def button(title, class_="primary", **values):
    return (
        "".join(hidden(k, v) for k, v in values.items())
        + f'<button class="button {class_}">{esc(title)}</button>'
    )


def link(label, url, cls=""):
    return f'<a class="{esc(cls)}" href="{esc(url)}">{esc(label)}</a>'


def select(name, options, current="", blank=None):
    entries = [] if blank is None else [("", blank)]
    entries.extend(options.items())
    return (
        f'<select name="{esc(name)}">'
        + "".join(
            f'<option value="{esc(k)}"{" selected" if str(k) == str(current) else ""}>{esc(v)}</option>'
            for k, v in entries
        )
        + "</select>"
    )


def field(label, name, value="", kind="text", placeholder="", required=False):
    if kind == "area":
        control = f'<textarea name="{name}" placeholder="{esc(placeholder)}" maxlength="12000">{esc(value)}</textarea>'
    else:
        control = (
            f'<input type="{kind}" name="{name}" value="{esc(value)}" placeholder="{esc(placeholder)}"'
            + (" required" if required else "")
            + ">"
        )
    return f"<label>{esc(label)}{control}</label>"


def label(title, control):
    return f"<label>{esc(title)}{control}</label>"


def checkbox(name, title):
    return f'<label class="checkbox"><input type="checkbox" name="{name}" value="yes" required> {esc(title)}</label>'


def panel(title, content, cls=""):
    return f'<section class="card {cls}"><h2>{esc(title)}</h2>{content}</section>'


def empty(text):
    return f'<div class="empty">{esc(text)}</div>'


def channel_pill(channel):
    return f'<span class="pill channel-{esc(channel)}"><i></i>{esc(CHANNELS.get(channel, "미분류"))}</span>'


def table(headers, rows, fallback="표시할 항목이 없습니다."):
    if not rows:
        return empty(fallback)
    return (
        '<div class="table-scroll"><table><thead><tr>'
        + "".join(f"<th>{esc(x)}</th>" for x in headers)
        + "</tr></thead><tbody>"
        + "".join(
            "<tr>" + "".join(f"<td>{x}</td>" for x in row) + "</tr>" for row in rows
        )
        + "</tbody></table></div>"
    )


def image(file, alt, lazy=True):
    return f'<img src="/files/{quote(file)}" alt="{esc(alt)}"{" loading=lazy" if lazy else ""}>'


def tabs(page, selected):
    return (
        '<div class="tabs">'
        + "".join(
            link(
                title,
                "/" + page + ("?channel=" + value if value else ""),
                "selected" if value == selected else "",
            )
            for value, title in [("", "전체 채널"), *CHANNELS.items()]
        )
        + "</div>"
    )


def frame(page, title, details, body, channel="", action="", feedback=""):
    active = {
        "question": "bank",
        "designs": "assets",
        "preview": "assets",
        "job": "calendar",
    }.get(page, page)
    navigation = "".join(
        f'<a class="{"active" if key == active else ""}" href="/{key}"><span aria-hidden="true">{icon}</span>{name}</a>'
        for key, name, icon in NAV
    )
    notice = f'<p class="notice" role="status">{esc(feedback)}</p>' if feedback else ""
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)} | 수능 콘텐츠 스튜디오</title>
<link rel="stylesheet" href="/static/studio.css"><script src="/static/studio.js" defer></script></head>
<body><aside class="sidebar"><a class="brand" href="/home"><span class="logo">∴</span><span>수능 콘텐츠<br><strong>스튜디오</strong></span></a>
<div class="nav-label">워크스페이스</div><nav>{navigation}</nav>
<div class="side-footer"><div class="avatar">운</div><div><strong>운영자</strong><small>개인 워크스페이스</small></div></div></aside>
<main><div class="topbar"><span>콘텐츠 운영 <span class="slash">/</span> {esc(title)}</span><span>Asia/Seoul <span class="clock">◷</span></span></div>
<div class="workspace"><header class="hero"><div><h1>{esc(title)}</h1><p>{esc(details)}</p></div>{action}</header>
{notice}{body}</div></main></body></html>"""


def dashboard(db, channel):
    global_pause = (
        one(db, "SELECT value FROM settings WHERE key='paused'")["value"] == "1"
    )
    reels = int(one(db, "SELECT value FROM settings WHERE key='reels'")["value"])
    rows = db.execute(
        'SELECT * FROM accounts WHERE (?="" OR channel=?) ORDER BY channel DESC',
        (channel, channel),
    )
    accounts = list(rows)
    jobs = list(
        db.execute(
            """SELECT j.*,a.format,r.body FROM jobs j JOIN assets a ON a.id=j.asset
                              JOIN revisions r ON r.question=a.question AND r.version=a.version
                              WHERE (?="" OR j.channel=?) AND j.state='queued' ORDER BY j.due LIMIT 7""",
            (channel, channel),
        )
    )
    stock = 0
    cards = []
    for row in accounts:
        counts = {}
        for fmt in FORMATS:
            counts[fmt] = one(
                db,
                """SELECT count(*) AS total FROM assets a JOIN questions q ON q.id=a.question
                WHERE q.channel=? AND a.format=? AND a.state='approved' AND q.state='approved' AND a.version=q.current
                AND (q.demo=0 OR ?='test') AND NOT EXISTS(SELECT 1 FROM jobs j WHERE j.asset=a.id AND j.mode=?
                    AND j.account=? AND j.state IN ('running','published','simulated','uncertain','failed'))""",
                (row["channel"], fmt, row["mode"], row["mode"], row["account"]),
            )["total"]
        stock += sum(counts.values())
        pending = one(
            db,
            "SELECT count(*) AS n FROM questions WHERE channel=? AND state='draft' AND demo=0",
            (row["channel"],),
        )["n"]
        fmt_rows = "".join(
            f"<div><span>{FORMATS[fmt]}</span><strong>{counts[fmt]}개</strong><small>{counts[fmt] * 7 / reels:.1f}일</small></div>"
            if fmt == "reel"
            else f"<div><span>{FORMATS[fmt]}</span><strong>{counts[fmt]}개</strong><small>{counts[fmt]}일</small></div>"
            for fmt in FORMATS
        )
        running = (
            "중지"
            if row["paused"] or global_pause
            else ("테스트 모드" if row["mode"] == "test" else "실제 계정")
        )
        ch = row["channel"]
        cards.append(f"""<article class="card channel-card {ch}"><div class="channel-head">
<div class="subject-icon">{"▥" if ch == "social" else "✳"}</div><div><h2>{CHANNELS[ch]}</h2><p>{esc(row["label"])} · {running}</p></div>
{form("pause", button("재개" if row["paused"] else "중지", "quiet", channel=ch), "inline")}</div>
<div class="format-grid">{fmt_rows}</div><div class="channel-foot"><span>내용 검수 대기 {pending}개</span>{link("문제 검수함 →", "/bank?channel=" + ch)}</div></article>""")
    counts = one(
        db,
        """SELECT sum(state='queued') AS queued,sum(state IN ('failed','held','uncertain')) AS issues
                      FROM jobs WHERE (?='' OR channel=?)""",
        (channel, channel),
    )
    metrics = [
        ("▧", "승인 콘텐츠", stock, "계정별 제작물 잔량 합계"),
        ("▦", "발행 예약", counts["queued"] or 0, "예약 대기 중인 작업"),
        ("◈", "조치 필요", counts["issues"] or 0, "실패 · 보류 · 결과 확인"),
    ]
    stats = (
        '<div class="stats">'
        + "".join(
            f'<article class="card stat"><span class="stat-icon">{icon}</span><span>{title}</span><strong>{n}<small>개</small></strong><p>{d}</p></article>'
            for icon, title, n, d in metrics
        )
        + "</div>"
    )
    upcoming = table(
        ["제작물", "채널", "형식", "발행 예정", "상태"],
        [
            [
                link(json.loads(j["body"])["title"], "/job?id=" + str(j["id"])),
                channel_pill(j["channel"]),
                FORMATS[j["format"]],
                datefmt(j["due"]),
                state(j["state"]),
            ]
            for j in jobs
        ],
        "예정된 발행이 없습니다.",
    )
    return (
        tabs("home", channel)
        + stats
        + '<div class="section-head"><h2>채널별 운영</h2><span>피드 · 스토리 매일 / 릴스 주 '
        + str(reels)
        + '회</span></div><div class="channels">'
        + "".join(cards)
        + "</div>"
        + '<section class="card upcoming"><div class="section-head"><h2>예정 발행</h2>'
        + link("발행 달력 →", "/calendar")
        + "</div>"
        + upcoming
        + "</section>"
        + '<div class="toolbar">'
        + form(
            "pause",
            button(
                "전체 발행 재개" if global_pause else "전체 발행 중지",
                "quiet",
                channel="all",
            ),
            "inline",
        )
        + link("디자인 시안 보기 →", "/designs", "button quiet")
        + "</div>"
    )


def ideas_page(db, q, channel):
    query = q.get("q", "")
    cards = []
    rows = db.execute(
        """SELECT * FROM ideas WHERE (?='' OR channel=?) AND (memo LIKE ? OR url LIKE ?)
                         ORDER BY id DESC""",
        (channel, channel, "%" + query + "%", "%" + query + "%"),
    )
    for row in rows:
        rid = row["id"]
        children = db.execute(
            "SELECT id FROM questions WHERE idea_id=? ORDER BY id", (rid,)
        ).fetchall()
        contents = f'<div class="row">{channel_pill(row["channel"])} <small>{esc(datefmt(row["created"]))}</small></div>'
        contents += f'<p class="preserve">{esc(row["memo"])}</p>'
        if row["url"]:
            contents += link(row["url"], row["url"])
        contents += '<div class="toolbar">' + form(
            "candidates",
            button("AI로 발전시키기", "quiet", id=rid, method="ai"),
            "inline",
        )
        contents += form(
            "candidates",
            button("검토 틀 만들기", "quiet", id=rid, method="local"),
            "inline",
        )
        contents += (
            link("직접 초안 작성", "/question?idea=" + str(rid), "button quiet")
            + "</div>"
        )
        if children:
            contents += (
                '<div class="toolbar">'
                + " ".join(
                    link(f"파생 문제 #{c['id']}", "/question?id=" + str(c["id"]))
                    for c in children
                )
                + "</div>"
            )
        if row["candidates"]:
            candidates = json.loads(row["candidates"])
            contents += (
                "<h3>"
                + ("AI 해석" if candidates["mode"] == "ai" else "작성 틀 제안")
                + "</h3>"
            )
            for i, option in enumerate(candidates["items"]):
                details = "".join(
                    f"<p><b>{desc}</b> {esc(option.get(key))}</p>"
                    for key, desc in [
                        ("objective", "학습 목표"),
                        ("misconception", "오개념"),
                        ("structure", "구성"),
                        ("evidence", "확인할 근거"),
                    ]
                )
                contents += (
                    f'<article class="candidate"><strong>{esc(option.get("title"))}</strong>{details}'
                    + channel_pill(row["channel"])
                    + f' <span class="pill">{esc(FORMATS.get(option.get("format"), "미정"))}</span> '
                    + link("후보 선택 →", f"/question?idea={rid}&candidate={i}")
                    + "</article>"
                )
        cards.append(panel("아이디어 #" + str(rid), contents))
    create = (
        field("메모", "memo", kind="area", placeholder="떠오른 생각을 그대로 남기세요.")
        + field("참고 URL", "url", kind="url", placeholder="https://")
        + '<div class="form-grid">'
        + label("과목", select("channel", CHANNELS, channel, "미분류"))
        + label("원하는 형식", select("format", FORMATS, blank="미정"))
        + "</div>"
        + button("아이디어 저장")
    )
    search = f'<form class="search" method="get" action="/ideas">{hidden("channel", channel)}{field("검색", "q", query, placeholder="메모 또는 URL")}{button("검색", "quiet")}</form>'
    return (
        tabs("ideas", channel)
        + '<div class="split">'
        + panel("빠른 메모", form("idea", create))
        + '<div class="stack">'
        + search
        + ("".join(cards) or empty("아직 저장한 아이디어가 없습니다."))
        + "</div></div>"
    )


def questions_page(db, q, channel):
    status_filter = q.get("state", "")
    search = q.get("q", "")
    unit_filter = q.get("unit", "")
    rows = db.execute(
        """SELECT q.*,r.body FROM questions q JOIN revisions r ON r.question=q.id AND r.version=q.current
                         WHERE (?='' OR q.channel=?) AND (?='' OR q.state=?) ORDER BY q.id DESC""",
        (channel, channel, status_filter, status_filter),
    )
    result = []
    for item in rows:
        body = json.loads(item["body"])
        if (
            search
            and search.lower() not in (body["title"] + " " + body["question"]).lower()
        ):
            continue
        if unit_filter and unit_filter.lower() not in body["unit"].lower():
            continue
        result.append(
            [
                link(body["title"], f"/question?id={item['id']}")
                + (' <span class="pill">디자인 시안</span>' if item["demo"] else ""),
                channel_pill(item["channel"]),
                esc(body["unit"]),
                f"v{item['current']}",
                state(item["state"]),
                datefmt(item["created"]),
            ]
        )
    filters = (
        '<form class="search" method="get" action="/bank">'
        + hidden("channel", channel)
        + field("검색", "q", search, placeholder="제목 또는 문제")
        + field("단원", "unit", unit_filter, placeholder="단원명")
        + label(
            "상태",
            select(
                "state",
                {k: STATES[k] for k in ("draft", "approved", "held")},
                status_filter,
                "전체",
            ),
        )
        + button("검색", "quiet")
        + "</form>"
    )
    source_rows = db.execute(
        'SELECT * FROM sources WHERE (?="" OR channel=?) ORDER BY id DESC',
        (channel, channel),
    )
    source_list = table(
        ["자료", "채널", "버전 · 위치", "확인 상태"],
        [
            [
                link(s["title"], s["url"]) if s["url"] else esc(s["title"]),
                channel_pill(s["channel"]),
                esc(s["version"] + " · " + s["locator"]),
                "확인" if s["verified"] else "미확인",
            ]
            for s in source_rows
        ],
    )
    source_form = (
        label("과목", select("channel", CHANNELS, channel))
        + field("자료명", "title", required=True)
        + field("공식 문서 주소", "url", kind="url")
        + field("버전 또는 공개일", "version")
        + field("페이지 또는 성취기준 위치", "locator")
        + field("근거 발췌 또는 요약", "excerpt", kind="area")
        + field("이용 조건", "license")
        + label("근거 확인", select("verified", {"no": "미확인", "yes": "운영자 확인"}))
        + button("근거 등록")
    )
    return (
        tabs("bank", channel)
        + panel(
            "문제 목록",
            filters + table(["문제", "채널", "단원", "버전", "상태", "등록"], result),
        )
        + panel(
            "근거 자료",
            source_list
            + "<details><summary>근거 자료 등록</summary>"
            + form("source", source_form)
            + "</details>",
        )
    )


def review_page(db, q):
    item = revision(db, q["id"]) if q.get("id") else None
    idea = (
        one(db, "SELECT * FROM ideas WHERE id=?", (q["idea"],))
        if q.get("idea")
        else None
    )
    body = json.loads(item["body"]) if item else {}
    candidate = None
    if idea and q.get("candidate") is not None and idea["candidates"]:
        candidates = json.loads(idea["candidates"])["items"]
        index = int(q["candidate"])
        if not 0 <= index < len(candidates):
            raise ValueError("선택한 후보가 없습니다.")
        candidate = candidates[index]
        body.update(
            {
                key: candidate.get(key, "")
                for key in ("title", "objective", "misconception")
            }
        )
    if idea and not body.get("title"):
        body["title"] = idea["memo"].split("\n")[0][:80]
    channel = (
        item["channel"] if item else (idea["channel"] if idea else q.get("channel", ""))
    )
    sources = db.execute(
        "SELECT * FROM sources WHERE (? IS NULL OR ?='' OR channel=?) ORDER BY id DESC",
        (channel, channel, channel),
    )
    source_opts = {
        s["id"]: f"{CHANNELS[s['channel']]} · {s['title']} · "
        + ("확인" if s["verified"] else "미확인")
        for s in sources
    }
    editor = ""
    if not item:
        editor += label(
            "채널", select("channel", CHANNELS, channel, "채널을 확정하세요")
        )
        if idea:
            editor += hidden("idea_id", idea["id"])
    else:
        editor += hidden("id", item["id"])
    editor += label("유형", select("kind", KINDS, body.get("kind", "ox")))
    for key, text in FIELDS.items():
        if key == "review" and not item:
            continue
        editor += field(
            text,
            key,
            body.get(key, ""),
            "area"
            if key in ("question", "reason", "conditions", "exception", "review")
            else "text",
            required=key == "title",
        )
    editor += label(
        "근거",
        select("source", source_opts, item["source"] if item else "", "근거 선택"),
    )
    editor += button("새 버전 저장" if item else "초안 저장")
    content = ""
    if idea:
        content += panel("사용자 원문", f'<p class="preserve">{esc(idea["memo"])}</p>')
        if candidate:
            content += panel(
                "선택한 후보",
                f"<p>{esc(candidate.get('structure'))}</p><p>{esc(candidate.get('evidence'))}</p>",
            )
        content += panel(
            "AI 초안 작성",
            form(
                "draft-ai",
                hidden("idea", idea["id"])
                + hidden("candidate", q.get("candidate", ""))
                + label("과목", select("channel", CHANNELS, channel, "과목 선택"))
                + label("확인된 근거", select("source", source_opts, blank="근거 선택"))
                + button("초안 생성", "quiet"),
            ),
        )
    if not item:
        if not idea:
            content += panel(
                "소재 선택",
                "<p>근거부터 등록한 다음 자료에서 소재를 제안받을 수 있습니다.</p>"
                + form(
                    "topic-ai",
                    label("과목", select("channel", CHANNELS, channel, "과목 선택"))
                    + label(
                        "확인된 근거", select("source", source_opts, blank="근거 선택")
                    )
                    + field("다룰 단원이나 학습 목표", "focus")
                    + button("소재 제안", "quiet"),
                ),
            )
        return content + panel("문제 입력", form("question", editor)), "새 초안"
    rid = item["id"]
    issues, warnings = inspect_question(db, item)
    findings = "".join(f"<li>{esc(msg)}</li>" for msg in issues + warnings)
    target = account(db, item["channel"])
    status = (
        f'<div class="toolbar">{channel_pill(item["channel"])}{state(item["state"])}<span>v{item["current"]} · {esc(target["label"])}</span></div>'
        + (
            empty(
                "디자인 검토용 예시입니다. 승인하더라도 테스트 계정에서만 사용할 수 있습니다."
            )
            if item["demo"]
            else ""
        )
        + (
            f'<ul class="issues">{findings}</ul>'
            if findings
            else "<p>자동 검사에서 차단 항목을 찾지 못했습니다.</p>"
        )
        + form(
            "question-decision",
            hidden("id", rid)
            + label(
                "처리", select("decision", {"approved": "내용 승인", "held": "보류"})
            )
            + checkbox("confirmed", "문제·정답·조건과 근거를 검토했습니다.")
            + button("검수 결과 저장"),
        )
    )
    if item["source"]:
        source = one(db, "SELECT * FROM sources WHERE id=?", (item["source"],))
        href = (
            link(source["title"], source["url"])
            if source["url"]
            else esc(source["title"])
        )
        status += f"<h3>근거</h3><p>{href} · {esc(source['version'])} · {esc(source['locator'])}</p><blockquote>{esc(source['excerpt'])}</blockquote><p>{esc(source['license'])}</p>"
    status += (
        '<div class="toolbar">'
        + link("정답 가린 풀이", "/solve?id=" + str(rid), "button quiet")
        + "</div>"
    )
    status += form(
        "assist",
        hidden("id", rid)
        + hidden("role", "solve")
        + button("AI 독립 풀이 저장", "quiet"),
    )
    ids = [
        r["id"]
        for r in db.execute(
            "SELECT id FROM questions WHERE channel=? ORDER BY id", (item["channel"],)
        )
    ]
    pos = ids.index(rid)
    nav = (
        link("← 이전 문제", "/question?id=" + str(ids[pos - 1]), "button quiet")
        if pos
        else ""
    )
    nav += (
        link("다음 문제 →", "/question?id=" + str(ids[pos + 1]), "button quiet")
        if pos + 1 < len(ids)
        else ""
    )
    edits = form(
        "assist",
        hidden("id", rid)
        + hidden("role", "edit")
        + field("수정 지시", "note", placeholder="예: 조건을 한 문장으로 정리해 줘")
        + label("피드백 종류", select("category", CATEGORIES))
        + button("AI 수정 초안", "quiet"),
    )
    fb = form(
        "feedback",
        hidden("id", rid)
        + label("피드백 종류", select("category", CATEGORIES))
        + field("피드백", "note", required=True)
        + label("다음 초안에 반영", select("accepted", {"no": "기록만", "yes": "반영"}))
        + button("피드백 저장", "quiet"),
    )
    stored = db.execute(
        "SELECT * FROM feedback WHERE question=? ORDER BY id DESC", (rid,)
    )
    edits += fb + table(
        ["분류", "내용", "반영"],
        [
            [
                CATEGORIES[r["category"]],
                esc(r["note"]),
                "승인" if r["accepted"] else "기록",
            ]
            for r in stored
        ],
    )
    approval = db.execute(
        "SELECT * FROM approvals WHERE question=? ORDER BY id DESC", (rid,)
    )
    history = table(
        ["버전", "대상", "결정", "승인자", "시점"],
        [
            [
                f"v{r['version']}",
                f"제작물 #{r['asset']}" if r["asset"] else "문제 내용",
                state(r["decision"]),
                esc(r["actor"]),
                datefmt(r["created"]),
            ]
            for r in approval
        ],
    )
    if item["current"] > 1:
        previous = one(
            db,
            "SELECT body FROM revisions WHERE question=? AND version=?",
            (rid, item["current"] - 1),
        )
        original = json.loads(previous["body"])
        difference = [
            [esc(FIELDS[key]), esc(original.get(key, "")), esc(body.get(key, ""))]
            for key in FIELDS
            if original.get(key, "") != body.get(key, "")
        ]
        history += table(["항목", "이전 버전", "현재 버전"], difference)
    theme_choices = (
        select("theme", THEMES, target["theme"] or "paper")
        if item["demo"]
        else hidden("theme", target["theme"] or "")
    )
    build = form(
        "produce",
        hidden("id", rid)
        + label("형식", select("format", FORMATS))
        + theme_choices
        + field("제작·변경 이유", "note")
        + button("제작물 생성"),
    )
    related = db.execute(
        "SELECT * FROM assets WHERE question=? ORDER BY id DESC", (rid,)
    )
    build += table(
        ["제작물", "형식", "상태"],
        [
            [
                link(f"#{a['id']} · v{a['version']}", "/preview?id=" + str(a["id"])),
                FORMATS[a["format"]],
                state(a["state"]),
            ]
            for a in related
        ],
    )
    page = (
        '<div class="toolbar">'
        + nav
        + '</div><div class="split review-split">'
        + panel("문제와 해설", form("question", editor))
    )
    page += (
        '<div class="stack">'
        + panel("내용 검수", status)
        + panel("제작", build)
        + panel("편집 피드백", edits)
        + "</div></div>"
    )
    return page + panel("버전 및 승인 기록", history), body["title"]


def assets_page(db, channel):
    records = db.execute(
        """SELECT a.*,q.channel,q.demo,r.body FROM assets a JOIN questions q ON q.id=a.question
                           JOIN revisions r ON r.question=a.question AND r.version=a.version
                           WHERE (?='' OR q.channel=?) AND a.state<>'obsolete' ORDER BY a.id DESC""",
        (channel, channel),
    )
    cards = []
    for item in records:
        body = json.loads(item["body"])
        first = json.loads(item["files"])[0]
        url = "/preview?id=" + str(item["id"])
        cards.append(
            f'<article class="card asset-card"><a href="{url}" class="thumb">{image(first, body["title"])}</a>'
            + f'<div class="asset-caption"><div class="row">{channel_pill(item["channel"])}{state(item["state"])}</div>'
            + f"<h3>{link(body['title'], url)}</h3><p>{FORMATS[item['format']]} · {THEMES[item['theme']]} · v{item['version']}"
            + (" · 디자인 시안" if item["demo"] else "")
            + "</p></div></article>"
        )
    return tabs("assets", channel) + (
        '<div class="asset-grid">' + "".join(cards) + "</div>"
        if cards
        else panel(
            "제작물",
            empty("문제 검수함에서 제작을 시작하거나 디자인 시안을 열어보세요."),
        )
    )


def designs_page(db):
    blocks = []
    for channel in CHANNELS:
        cards = []
        brand = db.execute(
            "SELECT value FROM settings WHERE key=?", ("brand:" + channel,)
        ).fetchone()
        for theme, title in THEMES.items():
            asset = db.execute(
                """SELECT a.* FROM assets a JOIN questions q ON q.id=a.question
                                 WHERE q.channel=? AND q.demo=1 AND a.theme=? AND a.format='feed' AND a.state<>'obsolete'
                                 ORDER BY a.id DESC LIMIT 1""",
                (channel, theme),
            ).fetchone()
            artwork = ""
            if asset:
                artwork = (
                    f'<a class="thumb" href="/preview?id={asset["id"]}">'
                    + image(json.loads(asset["files"])[0], title)
                    + "</a>"
                )
            cards.append(
                f'<article class="card asset-card">{artwork}<div class="asset-caption"><h3>{esc(title)}</h3>'
                + form(
                    "theme",
                    hidden("channel", channel)
                    + hidden("theme", theme)
                    + field(
                        "제작물 브랜드 표기", "brand", brand["value"] if brand else ""
                    )
                    + field("선택 또는 수정 이유", "note", required=True)
                    + button("이 디자인으로 확정", "quiet"),
                )
                + "</div></article>"
            )
        history = db.execute(
            "SELECT * FROM design_history WHERE channel=? ORDER BY id DESC", (channel,)
        )
        blocks.append(
            '<div class="section-head"><h2>'
            + CHANNELS[channel]
            + '</h2></div><div class="asset-grid">'
            + "".join(cards)
            + "</div>"
            + table(
                ["기준 디자인", "선택 이유", "시점"],
                [
                    [THEMES[row["theme"]], esc(row["reason"]), datefmt(row["created"])]
                    for row in history
                ],
                "아직 디자인 선택 기록이 없습니다.",
            )
        )
    return "".join(blocks)


def preview_page(db, aid):
    asset = one(db, "SELECT * FROM assets WHERE id=?", (aid,))
    item = revision(db, asset["question"])
    body = json.loads(
        one(
            db,
            "SELECT body FROM revisions WHERE question=? AND version=?",
            (asset["question"], asset["version"]),
        )["body"]
    )
    target = account(db, item["channel"])
    files = json.loads(asset["files"])
    jpgs = [file for file in files if file.endswith(".jpg")]
    video = next((file for file in files if file.endswith(".mp4")), None)
    viewer = (
        f'<video controls playsinline src="/files/{quote(video)}" poster="/files/{quote(jpgs[0])}"></video>'
        if video
        else ""
    )
    viewer += '<div class="carousel" data-carousel tabindex="0">' + "".join(
        image(f, f"{i}페이지", False) for i, f in enumerate(jpgs, 1)
    )
    viewer += (
        '</div><div class="carousel-controls"><button type="button" data-prev aria-label="이전 페이지">←</button><span data-count>1 / '
        + str(len(jpgs))
        + '</span><button type="button" data-next aria-label="다음 페이지">→</button></div>'
    )
    if video:
        viewer += '<p class="muted">화면 자막 포함 · 음성 및 배경음악 없음</p>'
    text_links = " ".join(
        link(f.rsplit("/", 1)[-1], "/files/" + quote(f) + "?download=1", "button quiet")
        for f in files
    )
    details = f'<div class="toolbar">{channel_pill(item["channel"])}{state(asset["state"])}</div><dl><dt>발행 대상</dt><dd>{esc(target["label"])} ({esc(target["account"])})</dd><dt>형식</dt><dd>{FORMATS[asset["format"]]}</dd><dt>원본 / 디자인</dt><dd>v{asset["version"]} · {THEMES[asset["theme"]]}</dd><dt>제작 또는 변경 이유</dt><dd>{esc(asset["change_note"] or "—")}</dd></dl>'
    previous = db.execute(
        "SELECT id,version,change_note FROM assets WHERE question=? AND format=? AND id<? ORDER BY id DESC LIMIT 1",
        (asset["question"], asset["format"], aid),
    ).fetchone()
    if previous:
        details += link(
            f"이전 제작물 #{previous['id']} · v{previous['version']}",
            "/preview?id=" + str(previous["id"]),
        )
    if item["demo"]:
        details += '<p class="notice">디자인 검토용 시안 · 실제 계정에는 게시할 수 없습니다.</p>'
    checks = json.loads(asset["checks"])
    details += f"<h3>자동 검사</h3><p>{checks['width']} × {checks['height']} · {checks['pages']}페이지"
    details += (
        f" · {checks['seconds']}초" if video else ""
    ) + f" · 정답 {esc(checks['answer'])}</p>"
    details += form(
        "asset-decision",
        hidden("id", aid)
        + label("처리", select("decision", {"approved": "최종 승인", "held": "보류"}))
        + checkbox("confirmed", "휴대전화 크기로 제작물과 발행 대상을 확인했습니다.")
        + button("제작물 검수 저장"),
    )
    details += form(
        "produce",
        hidden("id", item["id"])
        + hidden("replace_id", aid)
        + hidden("format", asset["format"])
        + hidden("theme", asset["theme"])
        + field("템플릿 재제작 사유", "note", required=True)
        + button("새 파일로 재제작", "quiet"),
    )
    details += (
        '<div class="toolbar">'
        + link(
            "내용 수정 및 AI 편집 요청", f"/question?id={item['id']}", "button quiet"
        )
        + "</div>"
    )
    if asset["state"] == "approved":
        latest = db.execute(
            "SELECT * FROM jobs WHERE asset=? AND mode=? AND account=? ORDER BY id DESC LIMIT 1",
            (aid, target["mode"], target["account"]),
        ).fetchone()
        value = (
            datetime.fromisoformat(latest["due"])
            .astimezone(SEOUL)
            .strftime("%Y-%m-%dT%H:%M")
            if latest
            else ""
        )
        bodyform = (
            hidden("id", aid)
            + hidden("account", target["account"])
            + field("발행 시각 (서울)", "due", value, "datetime-local", required=True)
        )
        if target["mode"] == "live" and not target["auto"]:
            bodyform += hidden("trial", "yes") + checkbox(
                "confirmed", f"{target['label']}의 첫 실제 시험 발행을 승인합니다."
            )
        details += "<h3>예약</h3>" + form("schedule", bodyform + button("예약 저장"))
    return '<div class="split preview-split">' + panel(
        "휴대전화 미리보기", viewer, "phone"
    ) + panel("제작물 확인", details) + "</div>" + panel(
        "파일 다운로드", '<div class="toolbar">' + text_links + "</div>"
    ), body["title"]


def calendar_page(db, q, channel):
    start = q.get("start") or datetime.now(SEOUL).date().isoformat()
    try:
        first = date.fromisoformat(start)
    except ValueError:
        raise ValueError("표시 시작 날짜를 확인하세요.") from None
    days = {first + timedelta(days=i): [] for i in range(7)}
    rows = []
    for item in db.execute(
        """SELECT j.*,a.format,r.body FROM jobs j JOIN assets a ON a.id=j.asset JOIN revisions r
                 ON r.question=a.question AND r.version=a.version WHERE (?='' OR j.channel=?) ORDER BY j.due DESC""",
        (channel, channel),
    ):
        local = datetime.fromisoformat(item["due"]).astimezone(SEOUL)
        if local.date().isoformat() < start:
            continue
        title = json.loads(item["body"])["title"]
        href = "/job?id=" + str(item["id"])
        rows.append(
            [
                datefmt(item["due"]),
                link(title, href),
                channel_pill(item["channel"]),
                FORMATS[item["format"]],
                esc(item["account"]),
                state(item["state"]),
            ]
        )
        if local.date() in days:
            label_ = local.strftime("%H:%M") + " · " + FORMATS[item["format"]]
            days[local.date()].append(
                f'<a class="calendar-entry {esc(item["channel"])}" href="{href}"><small>{label_}</small><span>{esc(title)}</span></a>'
            )
    headings = "월화수목금토일"
    grid = (
        '<div class="week-grid">'
        + "".join(
            f"<section><h3>{day.month}/{day.day} <small>{headings[day.weekday()]}</small></h3>"
            + "".join(reversed(entries))
            + "</section>"
            for day, entries in days.items()
        )
        + "</div>"
    )
    week = form(
        "weekly",
        label("채널", select("channel", CHANNELS, channel))
        + field("주 시작 날짜", "start", start, "date", required=True)
        + button("승인된 제작물로 7일 예약"),
        "search",
    )
    date_filter = (
        '<form class="search" method="get" action="/calendar">'
        + hidden("channel", channel)
        + field("표시 시작 날짜", "start", start, "date")
        + button("적용", "quiet")
        + "</form>"
    )
    return (
        tabs("calendar", channel)
        + panel(
            "발행 일정 · 서울",
            date_filter
            + grid
            + table(["일시", "콘텐츠", "채널", "형식", "대상 ID", "상태"], rows),
        )
        + panel("주간 예약", week)
    )


def job_page(db, jid):
    job = publish.current_job(db, jid)
    body = json.loads(job["body"])
    recorded = f'<div class="toolbar">{channel_pill(job["channel"])}{state(job["state"])}</div>'
    progress = json.loads(job["progress"] or "{}")
    recorded += f"<dl><dt>발행 대상 ID</dt><dd>{esc(job['account'])}</dd><dt>서울 시각</dt><dd>{datefmt(job['due'])}</dd><dt>시도 횟수</dt><dd>{job['attempts']}</dd><dt>게시물 ID</dt><dd>{esc(job['external_id'] or ', '.join(progress.get('posted', [])) or '—')}</dd><dt>확인 사항</dt><dd>{esc(job['detail'] or '—')}</dd></dl>"
    if job["mode"] == "test":
        recorded += (
            '<p class="notice">테스트 작업입니다. 실제 계정에 게시되지 않습니다.</p>'
        )
    durations = one(
        db,
        """SELECT r.created AS draft_at,a.created AS asset_at,
        (SELECT min(created) FROM approvals WHERE question=a.question AND version=a.version
         AND asset IS NULL AND decision='approved') AS content_at,
        (SELECT min(created) FROM approvals WHERE asset=a.id AND decision='approved') AS final_at
        FROM assets a JOIN revisions r ON r.question=a.question AND r.version=a.version WHERE a.id=?""",
        (job["asset"],),
    )
    stages = [
        ("내용 검수", "draft_at", "content_at"),
        ("제작 대기·처리", "content_at", "asset_at"),
        ("제작물 검수", "asset_at", "final_at"),
    ]
    timing = []
    for label_, start, end in stages:
        if durations[start] and durations[end]:
            elapsed = datetime.fromisoformat(durations[end]) - datetime.fromisoformat(
                durations[start]
            )
            timing.append(esc(label_) + f" {elapsed.total_seconds() / 60:.1f}분")
    if timing:
        recorded += "<p>" + " · ".join(timing) + "</p>"
    recorded += link("제작물 확인 →", "/preview?id=" + str(job["asset"]))
    if job["state"] in ("queued", "held", "cancelled", "skipped"):
        target = account(db, job["channel"])
        if (job["account"], job["mode"]) == (target["account"], target["mode"]):
            local = (
                datetime.fromisoformat(job["due"])
                .astimezone(SEOUL)
                .strftime("%Y-%m-%dT%H:%M")
            )
            change = (
                hidden("id", job["asset"])
                + hidden("account", job["account"])
                + field(
                    "발행 시각 (서울)", "due", local, "datetime-local", required=True
                )
            )
            if job["mode"] == "live" and not target["auto"]:
                change += hidden("trial", "yes") + checkbox(
                    "confirmed", "변경된 첫 실제 시험 발행을 승인합니다."
                )
            recorded += form("schedule", change + button("일정 변경", "quiet"))
        if job["state"] == "queued":
            recorded += form(
                "job-state",
                hidden("id", jid)
                + label(
                    "예약 변경", select("state", {"held": "보류", "cancelled": "취소"})
                )
                + button("예약 상태 변경", "quiet"),
            )
    if job["state"] == "uncertain" and job["mode"] == "live":
        recorded += form("reconcile", button("외부 상태 조회", "quiet", id=jid))
        recorded += form(
            "result",
            hidden("id", jid)
            + field(
                "확인한 게시물 ID (여러 개는 쉼표로 구분)", "external", required=True
            )
            + checkbox("confirmed", "게시물 내용과 대상 계정이 이 예약과 일치합니다.")
            + button("발행 결과 확인"),
        )
    metrics = json.loads(job["metrics"] or "{}")
    stats = table(
        ["게시물 ID", "지표", "값"],
        [
            [esc(mid), esc(metric), esc(value)]
            for mid, values in metrics.items()
            for metric, value in values.items()
        ],
        "조회된 지표가 없습니다.",
    )
    if job["state"] == "published":
        stats = form("insights", button("Meta 성과 새로고침", "quiet", id=jid)) + stats
    logs = db.execute("SELECT * FROM events WHERE job=? ORDER BY id DESC", (jid,))
    history = table(
        ["시각", "상태", "설명"],
        [[datefmt(e["created"]), esc(e["kind"]), esc(e["detail"])] for e in logs],
    )
    return '<div class="split">' + panel("발행 작업", recorded) + panel(
        "게시물 성과", stats
    ) + "</div>" + panel("처리 기록", history), body["title"]


def ops_page(db, channel):
    reels = one(db, "SELECT value FROM settings WHERE key='reels'")["value"]
    rows = db.execute(
        'SELECT * FROM accounts WHERE (?="" OR channel=?) ORDER BY channel DESC',
        (channel, channel),
    )
    cards = []
    for row in rows:
        ch = row["channel"]
        content = (
            f"<p>{esc(row['label'])} · {esc(row['account'])} · "
            + ("테스트 모드" if row["mode"] == "test" else "실제 연동")
            + "</p>"
        )
        content += form(
            "times",
            hidden("channel", ch)
            + "".join(
                field(
                    FORMATS[f] + " 발행 시각",
                    f,
                    row[f + "_time"],
                    "time",
                    required=True,
                )
                for f in FORMATS
            )
            + button("발행 시각 저장", "quiet"),
        )
        content += "<details><summary>Instagram 연결</summary>"
        content += form(
            "connect",
            hidden("channel", ch)
            + field("Instagram 프로페셔널 계정 ID", "account")
            + label(
                "발행 모드",
                select("mode", {"test": "테스트", "live": "실제 계정"}, row["mode"]),
            )
            + button("계정 연결 확인 및 저장", "quiet"),
        )
        if row["mode"] == "live":
            content += (
                form(
                    "auto",
                    hidden("channel", ch)
                    + checkbox("confirmed", "첫 실제 시험 발행을 확인했습니다.")
                    + button("자동 발행 활성화", "quiet"),
                )
                if not row["auto"]
                else "<p>자동 발행 활성화</p>"
            )
        content += "</details>"
        cards.append(panel(CHANNELS[ch], content))
    latest = db.execute(
        'SELECT * FROM events WHERE (?="" OR channel=?) ORDER BY id DESC LIMIT 80',
        (channel, channel),
    )
    event_rows = [
        [
            datefmt(row["created"]),
            channel_pill(row["channel"]),
            esc(row["kind"]),
            link(row["detail"], "/job?id=" + str(row["job"]))
            if row["job"]
            else esc(row["detail"]),
        ]
        for row in latest
    ]
    results = db.execute(
        """SELECT j.*,a.format,r.body FROM jobs j JOIN assets a ON a.id=j.asset JOIN revisions r
                         ON r.question=a.question AND r.version=a.version WHERE (?='' OR j.channel=?)
                         AND j.state NOT IN ('queued','running') ORDER BY j.updated DESC LIMIT 100""",
        (channel, channel),
    )
    outcome = []
    for job in results:
        metrics = json.loads(job["metrics"] or "{}")
        outcome.append(
            [
                channel_pill(job["channel"]),
                FORMATS[job["format"]],
                link(json.loads(job["body"])["title"], "/job?id=" + str(job["id"])),
                state(job["state"]),
                esc(job["external_id"] or "—"),
                str(sum(len(v) for v in metrics.values())) if metrics else "—",
            ]
        )
    settings = form(
        "settings",
        label(
            "계정당 릴스 주간 목표",
            select("reels", {"2": "주 2회", "3": "주 3회"}, reels),
        )
        + button("공통 설정 저장", "quiet"),
        "search",
    )
    return (
        tabs("ops", channel)
        + '<div class="channels">'
        + "".join(cards)
        + "</div>"
        + panel("공통 설정", settings)
        + panel(
            "발행 결과와 성과",
            table(
                ["채널", "형식", "제작물", "상태", "게시물 ID", "수집 지표 수"], outcome
            ),
        )
        + panel("계정별 알림", table(["시각", "채널", "상태", "설명"], event_rows))
        + panel(
            "테스트 실행기",
            "<p>현재 시각까지 예약된 테스트 작업을 처리합니다.</p>"
            + form("tick", button("테스트 작업 실행", "quiet")),
        )
    )


def solve_page(db, qid):
    item = revision(db, qid)
    body = json.loads(item["body"])
    return panel(
        body["title"],
        "<dl><dt>문제</dt><dd>"
        + esc(body["question"])
        + "</dd><dt>조건</dt><dd>"
        + esc(body["conditions"])
        + "</dd><dt>자료</dt><dd>"
        + esc(body.get("chart", ""))
        + "</dd></dl>"
        + form(
            "solution",
            hidden("id", qid)
            + field("독립 풀이 결과", "answer", required=True)
            + button("풀이 저장"),
        ),
    )


PAGE_INFO = {
    "home": ("전체 현황", "두 채널의 승인 콘텐츠와 발행 일정을 한눈에 확인하세요."),
    "ideas": (
        "아이디어 보관함",
        "운영 중 떠오른 소재를 기록하고 문제 후보로 발전시키세요.",
    ),
    "bank": ("문제 검수함", "발행 전에 정답, 조건, 근거를 확인하세요."),
    "assets": ("제작물 보관함", "카드, 스토리, 릴스를 확인하고 최종 승인하세요."),
    "calendar": ("발행 달력", "채널별 예약과 발행 시각을 관리하세요."),
    "ops": ("운영 · 성과", "계정, 발행 결과, 조치가 필요한 항목을 관리하세요."),
    "designs": (
        "디자인 시안",
        "같은 문제를 세 가지 스타일로 비교하고 채널별 기준을 선택하세요.",
    ),
    "solve": ("정답 가린 풀이", "제시된 자료와 조건만으로 독립 풀이를 기록하세요."),
}


def render_page(path, q):
    name = path.lstrip("/") or "home"
    channel = q.get("channel", "")
    if channel not in CHANNELS:
        channel = ""
    title, subtitle = PAGE_INFO.get(name, ("", ""))
    action = ""
    with transaction() as db:
        if name == "home":
            body = dashboard(db, channel)
            action = link("+ 새 아이디어", "/ideas", "button primary")
        elif name == "ideas":
            body = ideas_page(db, q, channel)
        elif name == "bank":
            body = questions_page(db, q, channel)
            action = link("+ 새 초안", "/question?channel=" + channel, "button primary")
        elif name == "question":
            body, title = review_page(db, q)
            subtitle = "문제 원본, 독립 풀이와 버전 기록"
        elif name == "solve":
            body = solve_page(db, int(q["id"]))
        elif name == "assets":
            body = assets_page(db, channel)
            action = link("디자인 시안", "/designs", "button quiet")
        elif name == "designs":
            body = designs_page(db)
        elif name == "preview":
            body, title = preview_page(db, int(q["id"]))
            subtitle = "발행 형식과 대상 계정을 확인하세요."
        elif name == "calendar":
            body = calendar_page(db, q, channel)
        elif name == "job":
            body, title = job_page(db, int(q["id"]))
            subtitle = "예약, 실제 발행 결과와 조치 사항"
        elif name == "ops":
            body = ops_page(db, channel)
        else:
            raise FileNotFoundError
    return frame(name, title, subtitle, body, channel, action, q.get("message", ""))
