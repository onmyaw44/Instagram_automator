import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from PIL import Image, ImageChops, ImageStat

from automator.db import SEOUL, init, now, one, revision, transaction
from automator.publish import PublishError, checkpoint, current_job, future, tick
from automator.render import font, font_runs, math_font, media_path
from automator.workflow import (
    add_source,
    approve_asset,
    approve_question,
    produce,
    record_idea,
    schedule,
    utc_due,
    weekly,
    write_question,
)


def question_fields():
    return {
        "title": "질량 보존과 CO₂",
        "unit": "물질의 변화",
        "objective": "반응 전후 질량을 비교한다.",
        "question": "밀폐한 용기에서 CO₂가 생기면 용기를 포함한 전체의 질량은 줄어든다.",
        "misconception": "기체에는 질량이 없다.",
        "answer": "X",
        "reason": "밀폐한 용기에서는 기체가 용기 안에 남는다. 질량을 비교하는 경계에는 용기와 그 안의 모든 물질이 포함된다. "
        * 7,
        "conditions": "반응 전과 반응 후 모두 밀폐 상태이며, H₂O와 CO₂도 측정 대상에 포함한다.",
        "exception": "열린 용기에서는 용기 밖으로 빠져나간 기체가 저울 위에 없다.",
        "calculation": "2 * (5 + 1) = 12",
        "chart": "반응 전=100,반응 후=100",
        "independent": "X",
        "kind": "ox",
    }


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        environment = patch.dict(os.environ, {"STUDIO_DATA": directory.name})
        environment.start()
        self.addCleanup(environment.stop)
        init()

    def item(self, channel="science", approved=True, suffix=""):
        with transaction(True) as db:
            iid = record_idea(
                db, {"memo": "  글자와 줄바꿈을  \n그대로 저장  ", "channel": channel}
            )
            source = add_source(
                db,
                {
                    "channel": channel,
                    "title": "테스트 전용 근거",
                    "url": "https://example.org/test-fixture",
                    "version": "테스트",
                    "locator": "테스트 절",
                    "excerpt": "검수 게이트 검증용 데이터",
                    "license": "테스트용 직접 작성",
                    "verified": "yes",
                },
            )
            fields = dict(
                question_fields(), source=source, idea_id=iid, channel=channel
            )
            fields["title"] += suffix
            qid = write_question(db, fields)
            db.execute("UPDATE accounts SET theme='paper' WHERE channel=?", (channel,))
            if approved:
                approve_question(db, qid, "approved")
        return qid, iid

    def asset(self, channel="science", fmt="feed", suffix=""):
        qid, iid = self.item(channel, suffix=suffix)
        aid = produce(qid, fmt, "paper")
        with transaction(True) as db:
            approve_asset(db, aid, "approved")
        return qid, iid, aid

    def test_idea_to_persisted_publication_with_approval_and_two_accounts(self):
        qid, iid = self.item(approved=False)
        with self.assertRaisesRegex(ValueError, "내용을 승인"):
            produce(qid, "feed", "paper")
        with transaction(True) as db:
            approve_question(db, qid, "approved")
        aid = produce(qid, "feed", "paper")
        with transaction(True) as db:
            with self.assertRaisesRegex(ValueError, "최종 승인"):
                schedule(db, aid, "demo-science", now())
            approve_asset(db, aid, "approved")
            with self.assertRaisesRegex(ValueError, "계정이 다릅니다"):
                schedule(db, aid, "demo-social", now())
            science = schedule(db, aid, "demo-science", now())
        _, _, social_aid = self.asset("social")
        with transaction(True) as db:
            social = schedule(db, social_aid, "demo-social", now())
        init()
        self.assertEqual(tick(), 2)
        self.assertEqual(tick(), 0)
        with transaction() as db:
            self.assertEqual(
                current_job(db, science)["external_id"], f"test-demo-science-{science}"
            )
            self.assertEqual(current_job(db, social)["state"], "simulated")
            self.assertEqual(revision(db, qid)["idea_id"], iid)
            self.assertEqual(
                one(db, "SELECT memo FROM ideas WHERE id=?", (iid,))["memo"],
                "  글자와 줄바꿈을  \n그대로 저장  ",
            )
        with transaction(True) as db:
            with self.assertRaisesRegex(ValueError, "이미 실행"):
                schedule(db, aid, "demo-science", now())

    def test_content_change_invalidates_schedule_and_requires_review(self):
        qid, _, aid = self.asset()
        with transaction(True) as db:
            jid = schedule(db, aid, "demo-science", now())
            old = revision(db, qid)
            body = dict(
                json.loads(old["body"]),
                source=old["source"],
                conditions="측정 대상의 경계를 다시 정한다.",
            )
            write_question(db, body, qid)
            self.assertEqual(current_job(db, jid)["state"], "held")
            self.assertEqual(
                one(db, "SELECT state FROM assets WHERE id=?", (aid,))["state"],
                "obsolete",
            )
            with self.assertRaisesRegex(ValueError, "독립 풀이"):
                approve_question(db, qid, "approved")
        self.assertEqual(tick(), 0)

    def test_replacement_of_scheduled_asset_requires_final_approval(self):
        qid, _, aid = self.asset()
        with transaction(True) as db:
            jid = schedule(db, aid, "demo-science", now())
        new_aid = produce(qid, "feed", "paper", "검토 수정", aid)
        with transaction(True) as db:
            self.assertEqual(current_job(db, jid)["state"], "held")
            with self.assertRaisesRegex(ValueError, "최종 승인"):
                schedule(db, new_aid, "demo-science", now())
            approve_asset(db, new_aid, "approved")
            new_job = schedule(db, new_aid, "demo-science", now())
        self.assertEqual(tick(), 1)
        with transaction() as db:
            self.assertEqual(current_job(db, new_job)["state"], "simulated")

    def test_isolation_and_uncertain_outcome(self):
        _, _, social_asset = self.asset("social")
        _, _, science_asset = self.asset("science")
        with transaction(True) as db:
            social = schedule(db, social_asset, "demo-social", now())
            science = schedule(db, science_asset, "demo-science", now())
        calls = []

        def fail_social(job):
            calls.append(job["channel"])
            if job["channel"] == "social":
                raise PublishError("auth", "테스트 인증 만료")
            return "test-science-success"

        self.assertEqual(tick(test_publish=fail_social), 2)
        self.assertEqual(calls, ["social", "science"])
        with transaction() as db:
            self.assertEqual(current_job(db, social)["state"], "failed")
            self.assertEqual(current_job(db, science)["state"], "simulated")
        _, _, other_asset = self.asset("science", fmt="story", suffix=" (추가)")
        with transaction(True) as db:
            other = schedule(db, other_asset, "demo-science", now())

        def unknown(job):
            raise PublishError("uncertain", "응답 확인 불가")

        self.assertEqual(tick(test_publish=unknown), 1)
        self.assertEqual(tick(test_publish=unknown), 0)
        with transaction() as db:
            self.assertEqual(current_job(db, other)["state"], "uncertain")

    def test_concurrent_claim_and_crash_recovery(self):
        _, _, aid = self.asset()
        with transaction(True) as db:
            jid = schedule(db, aid, "demo-science", now())
        started, release = threading.Event(), threading.Event()
        calls = []

        def test_publish(job):
            calls.append(job["id"])
            started.set()
            if not release.wait(10):
                raise RuntimeError("동시성 검증 시간 초과")
            return "test-verified"

        runner = threading.Thread(target=tick, kwargs={"test_publish": test_publish})
        runner.start()
        try:
            self.assertTrue(started.wait(10))
            self.assertEqual(tick(test_publish=test_publish), 0)
        finally:
            release.set()
            runner.join(10)
        self.assertEqual(calls, [jid])
        with transaction(True) as db:
            self.assertEqual(current_job(db, jid)["state"], "simulated")
            db.execute(
                "UPDATE jobs SET state='running',updated=? WHERE id=?",
                (future(minutes=-25), jid),
            )
        self.assertEqual(tick(test_publish=test_publish), 0)
        with transaction() as db:
            self.assertEqual(current_job(db, jid)["state"], "uncertain")

    def test_limited_retries_pause_and_late_jobs(self):
        _, _, aid = self.asset()
        with transaction(True) as db:
            jid = schedule(db, aid, "demo-science", now())
            db.execute("UPDATE accounts SET paused=1 WHERE channel='science'")
        self.assertEqual(tick(), 0)
        with transaction(True) as db:
            db.execute("UPDATE accounts SET paused=0 WHERE channel='science'")

        def reject(job):
            raise PublishError("retry", "테스트 연결 실패")

        for _ in range(4):
            self.assertEqual(tick(test_publish=reject), 1)
            with transaction(True) as db:
                db.execute("UPDATE jobs SET available=? WHERE id=?", (now(), jid))
        with transaction() as db:
            self.assertEqual(current_job(db, jid)["state"], "failed")
        _, _, old_asset = self.asset(suffix=" (오래된 작업)")
        with transaction(True) as db:
            old = schedule(db, old_asset, "demo-science", future(hours=-1))
        self.assertEqual(tick(), 0)
        with transaction() as db:
            self.assertEqual(current_job(db, old)["state"], "skipped")

    def test_weekly_targets_and_missing_approval_notice(self):
        _, _, aid = self.asset()
        first = (datetime.now(SEOUL).date() + timedelta(days=1)).isoformat()
        with transaction(True) as db:
            self.assertEqual(weekly(db, "science", first), (1, 15))
            db.execute("UPDATE settings SET value='3' WHERE key='reels'")
            self.assertEqual(weekly(db, "social", first), (0, 17))
            self.assertEqual(one(db, "SELECT count(*) n FROM jobs")["n"], 1)
            self.assertEqual(
                one(db, "SELECT due FROM jobs WHERE asset=?", (aid,))["due"],
                utc_due(first + "T09:00"),
            )

    def test_missing_source_calculation_and_disagreement_block_approval(self):
        with transaction(True) as db:
            qid = write_question(
                db,
                dict(
                    question_fields(),
                    channel="science",
                    independent="O",
                    calculation="2+2=9",
                ),
            )
            with self.assertRaisesRegex(
                ValueError, "확인된 근거.*독립 풀이와 정답.*계산 결과"
            ):
                approve_question(db, qid, "approved")

    def test_tampered_artifact_is_held(self):
        _, _, aid = self.asset()
        with transaction(True) as db:
            jid = schedule(db, aid, "demo-science", now())
            path = media_path(
                json.loads(
                    one(db, "SELECT files FROM assets WHERE id=?", (aid,))["files"]
                )[0]
            )
        path.write_bytes(path.read_bytes() + b"edit")
        self.assertEqual(tick(), 0)
        with transaction() as db:
            self.assertEqual(current_job(db, jid)["state"], "held")

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg 및 ffprobe 필요"
    )
    def test_reel_timing_captions_and_all_formats_share_original(self):
        qid, _ = self.item()
        for fmt, expected in [
            ("feed", (1080, 1350)),
            ("story", (1080, 1920)),
            ("reel", (1080, 1920)),
        ]:
            aid = produce(qid, fmt, "paper")
            with transaction() as db:
                item = one(db, "SELECT * FROM assets WHERE id=?", (aid,))
            checks = json.loads(item["checks"])
            self.assertEqual(checks["answer"], "X")
            self.assertEqual(checks["conditions"], question_fields()["conditions"])
            self.assertGreater(checks["pages"], 6)
            files = json.loads(item["files"])
            for jpg in [name for name in files if name.endswith(".jpg")]:
                with Image.open(media_path(jpg)) as decoded:
                    self.assertEqual(decoded.size, expected)
                    decoded.verify()
            if fmt == "reel":
                srt = media_path(
                    next(name for name in files if name.endswith(".srt"))
                ).read_text()
                self.assertIn("정답\nX", srt)
                self.assertIn("CO₂", srt)
                self.assertIn("생각할 시간", srt)
                self.assertLess(srt.index("생각할 시간"), srt.index("정답\nX"))
                self.assertTrue(all(caption in srt for caption in checks["captions"]))
                video = media_path(
                    next(name for name in files if name.endswith(".mp4"))
                )
                probes = json.loads(
                    subprocess.check_output(
                        [
                            "ffprobe",
                            "-v",
                            "error",
                            "-show_streams",
                            "-of",
                            "json",
                            str(video),
                        ]
                    )
                )
                self.assertEqual(
                    [s["codec_type"] for s in probes["streams"]], ["video"]
                )
                self.assertAlmostEqual(
                    float(probes["streams"][0]["duration"]), checks["seconds"], places=1
                )
                answer_index = next(
                    i
                    for i, caption in enumerate(checks["captions"])
                    if caption == "정답\nX"
                )
                cue = (
                    srt.split("\n\n")[answer_index]
                    .splitlines()[1]
                    .split(" --> ")[0]
                    .replace(",", ".")
                )
                pixels = subprocess.check_output(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-ss",
                        cue,
                        "-i",
                        str(video),
                        "-frames:v",
                        "1",
                        "-threads",
                        "1",
                        "-f",
                        "image2pipe",
                        "-c:v",
                        "png",
                        "pipe:1",
                    ]
                )
                with (
                    Image.open(io.BytesIO(pixels)) as frame,
                    Image.open(media_path(files[answer_index])) as card,
                ):
                    diff = ImageChops.difference(
                        frame.convert("RGB"), card.convert("RGB")
                    )
                    self.assertLess(max(ImageStat.Stat(diff).mean), 6)

    def test_korean_and_subscript_fonts_have_renderable_glyphs(self):
        face = font(61, True)
        runs = font_runs("CO₂의 질량", face)
        self.assertIn((math_font(61, True), "₂"), runs)
        self.assertIn((face, "의 질량"), runs)
        with self.assertRaisesRegex(ValueError, "지원하지 않는 글자"):
            font_runs(chr(0x10FFFF), face)

    def test_duplicate_question_version_across_assets_is_rejected(self):
        qid, _, first = self.asset()
        second = produce(qid, "feed", "paper")
        with transaction(True) as db:
            approve_asset(db, second, "approved")
            schedule(db, first, "demo-science", now())
            with self.assertRaisesRegex(ValueError, "같은 문제 버전"):
                schedule(db, second, "demo-science", future(hours=1))

    def test_partial_story_is_not_republished(self):
        _, _, aid = self.asset(fmt="story")
        with transaction(True) as db:
            jid = schedule(db, aid, "demo-science", now())

        def interruption(job):
            checkpoint(job, {"posted": ["part-1"], "container": "next-part"})
            raise PublishError("processing_failed", "테스트 미디어 처리 실패")

        self.assertEqual(tick(test_publish=interruption), 1)
        self.assertEqual(tick(test_publish=interruption), 0)
        with transaction() as db:
            self.assertEqual(current_job(db, jid)["state"], "uncertain")

    def test_live_adapter_keeps_an_unknown_publish_result_for_reconciliation(self):
        _, _, aid = self.asset("science")
        with transaction(True) as db:
            db.execute(
                "UPDATE accounts SET mode='live',account='1000123' WHERE channel='science'"
            )
            jid = schedule(db, aid, "1000123", now(), trial=True)
        calls = []

        class FakeMeta:
            def __init__(self, channel):
                self.channel = channel

            def call(self, path, params=None, post=False, publish=False):
                calls.append((self.channel, path, publish))
                if path == "me":
                    return {"user_id": "1000123"}
                if path == "1000123/media":
                    return {"id": "2000456"}
                if path == "2000456":
                    return {"status_code": "FINISHED"}
                if path == "1000123/media_publish":
                    raise PublishError("uncertain", "응답 유실")
                raise AssertionError(path)

        with (
            patch("automator.publish.Meta", FakeMeta),
            patch(
                "automator.publish.public_file",
                return_value="https://media.example.org/test",
            ),
        ):
            # A ready container isolates the final publish call from carousel preparation.
            with transaction(True) as db:
                job = current_job(db, jid)
                files = json.loads(job["files"])
                db.execute(
                    "UPDATE jobs SET progress=? WHERE id=?",
                    (json.dumps({"container": "2000456"}), jid),
                )
                self.assertTrue(any(name.endswith(".jpg") for name in files))
            self.assertEqual(tick(), 1)
            self.assertEqual(tick(), 0)
        self.assertEqual(sum(publish for _, _, publish in calls), 1)
        with transaction() as db:
            stored = current_job(db, jid)
            self.assertEqual(stored["state"], "uncertain")
            self.assertTrue(json.loads(stored["progress"])["publishing"])
