import argparse
import logging
import time

from .db import CHANNELS, THEMES, init, one, transaction
from .publish import tick
from .samples import seed
from .web import serve
from .workflow import produce


def main():
    parser = argparse.ArgumentParser(description="수능 콘텐츠 스튜디오")
    commands = parser.add_subparsers(dest="command", required=True)
    web = commands.add_parser("serve", help="한국어 운영 화면")
    web.add_argument("--host", default="127.0.0.1")
    web.add_argument("--port", default=8000, type=int)
    worker = commands.add_parser("worker", help="발행 작업 실행기")
    worker.add_argument("--once", action="store_true")
    worker.add_argument("--test-only", action="store_true")
    commands.add_parser("samples", help="두 채널의 디자인 시안 6개 제작")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    init()
    if args.command == "serve":
        serve(args.host, args.port)
    elif args.command == "samples":
        with transaction(True) as db:
            seed(db)
        for channel in CHANNELS:
            for theme in THEMES:
                with transaction() as db:
                    qid = one(
                        db,
                        "SELECT id FROM questions WHERE channel=? AND demo=1",
                        (channel,),
                    )["id"]
                    exists = db.execute(
                        "SELECT 1 FROM assets WHERE question=? AND theme=? AND format='feed'",
                        (qid, theme),
                    ).fetchone()
                if not exists:
                    aid = produce(qid, "feed", theme, "초기 디자인 비교용 샘플")
                    logging.info(
                        "제작물 #%s 준비됨 (%s · %s)",
                        aid,
                        CHANNELS[channel],
                        THEMES[theme],
                    )
    else:
        while True:
            tick(test_only=args.test_only)
            if args.once:
                break
            time.sleep(30)


if __name__ == "__main__":
    main()
