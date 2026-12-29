import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
SEOUL = ZoneInfo("Asia/Seoul")
CHANNELS = {"social": "통합사회", "science": "통합과학"}
FORMATS = {"feed": "피드", "story": "스토리", "reel": "릴스"}
THEMES = {"paper": "교과서 노트", "grid": "개념 실험실", "ink": "저녁 자습"}
FIELDS = {
    "title": "제목",
    "unit": "단원",
    "objective": "학습 목표",
    "misconception": "오개념",
    "question": "문제",
    "answer": "정답",
    "reason": "해설",
    "conditions": "조건",
    "exception": "예외와 주의점",
    "independent": "정답을 가린 독립 풀이의 답",
    "review": "남은 검수 쟁점",
    "calculation": "계산 확인 (예: 2 * 3 = 6)",
    "chart": "막대그래프 (예: A=3,B=6)",
    "change": "변경 이유",
}


def data_dir():
    path = Path(os.environ.get("STUDIO_DATA", ROOT / "data")).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def datefmt(value):
    return (
        datetime.fromisoformat(value).astimezone(SEOUL).strftime("%m월 %d일 %H:%M")
        if value
        else "—"
    )


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS accounts (
    channel TEXT PRIMARY KEY, account TEXT NOT NULL, label TEXT NOT NULL,
    paused INTEGER NOT NULL DEFAULT 0, auto INTEGER NOT NULL DEFAULT 0,
    theme TEXT, theme_reason TEXT, feed_time TEXT NOT NULL, story_time TEXT NOT NULL,
    reel_time TEXT NOT NULL, mode TEXT NOT NULL DEFAULT 'test'
);
CREATE TABLE IF NOT EXISTS ideas (
    id INTEGER PRIMARY KEY, memo TEXT NOT NULL, url TEXT NOT NULL, channel TEXT,
    format TEXT, candidates TEXT, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY, channel TEXT NOT NULL REFERENCES accounts(channel), title TEXT NOT NULL,
    url TEXT NOT NULL, version TEXT NOT NULL, locator TEXT NOT NULL, excerpt TEXT NOT NULL,
    license TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY, channel TEXT NOT NULL REFERENCES accounts(channel),
    idea_id INTEGER REFERENCES ideas(id), current INTEGER NOT NULL, state TEXT NOT NULL,
    demo INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS revisions (
    question INTEGER NOT NULL REFERENCES questions(id), version INTEGER NOT NULL,
    body TEXT NOT NULL, source INTEGER REFERENCES sources(id), created TEXT NOT NULL,
    PRIMARY KEY(question, version)
);
CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY, question INTEGER NOT NULL, version INTEGER NOT NULL,
    format TEXT NOT NULL, theme TEXT NOT NULL, files TEXT NOT NULL, checks TEXT NOT NULL,
    digest TEXT NOT NULL, state TEXT NOT NULL, created TEXT NOT NULL, change_note TEXT NOT NULL,
    FOREIGN KEY(question,version) REFERENCES revisions(question,version)
);
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY, question INTEGER NOT NULL, version INTEGER NOT NULL,
    asset INTEGER REFERENCES assets(id), actor TEXT NOT NULL, decision TEXT NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY, question INTEGER NOT NULL REFERENCES questions(id), category TEXT NOT NULL,
    note TEXT NOT NULL, accepted INTEGER NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY, asset INTEGER NOT NULL REFERENCES assets(id), channel TEXT NOT NULL,
    account TEXT NOT NULL, mode TEXT NOT NULL, due TEXT NOT NULL, state TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, available TEXT NOT NULL, first_trial INTEGER NOT NULL DEFAULT 0,
    container TEXT, progress TEXT, external_id TEXT, detail TEXT, metrics TEXT, updated TEXT NOT NULL,
    UNIQUE(mode,account,asset)
);
CREATE INDEX IF NOT EXISTS jobs_due ON jobs(state, available, due);
CREATE INDEX IF NOT EXISTS jobs_account ON jobs(mode,account,external_id);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, channel TEXT, job INTEGER, kind TEXT NOT NULL, detail TEXT NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS media (
    token TEXT PRIMARY KEY, file TEXT NOT NULL, expires TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS design_history (
    id INTEGER PRIMARY KEY, channel TEXT NOT NULL, theme TEXT NOT NULL, reason TEXT NOT NULL, created TEXT NOT NULL
);
"""


def connect():
    db = sqlite3.connect(data_dir() / "studio.sqlite3", timeout=20)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA journal_mode = WAL")
    return db


@contextmanager
def transaction(write=False):
    db = connect()
    try:
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def init():
    with transaction() as db:
        db.executescript(SCHEMA)
        db.execute("INSERT OR IGNORE INTO settings VALUES ('paused','0'),('reels','2')")
        for channel, label in CHANNELS.items():
            times = (
                ("08:00", "18:00", "20:00")
                if channel == "social"
                else ("09:00", "19:00", "21:00")
            )
            db.execute(
                """INSERT OR IGNORE INTO accounts(channel,account,label,feed_time,story_time,reel_time)
                          VALUES(?,?,?,?,?,?)""",
                (channel, "demo-" + channel, label + " 테스트 계정", *times),
            )


def one(db, sql, arguments=()):
    result = db.execute(sql, arguments).fetchone()
    if result is None:
        raise ValueError("항목을 찾을 수 없습니다.")
    return result


def event(db, channel, kind, detail, job=None):
    db.execute(
        "INSERT INTO events(channel,job,kind,detail,created) VALUES(?,?,?,?,?)",
        (channel, job, kind, detail, now()),
    )


def revision(db, qid):
    return one(
        db,
        """SELECT q.*,r.body,r.source,r.created AS revised FROM questions q
                      JOIN revisions r ON r.question=q.id AND r.version=q.current WHERE q.id=?""",
        (qid,),
    )
