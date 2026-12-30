import runpy
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import experience_health as health


class LearningHealth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self.tmp.name).resolve()
        self.now = int(time.time())
        db_path = self.base / "unified/dialogue/checks.sqlite"
        db_path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("CREATE TABLE control(k TEXT PRIMARY KEY,v TEXT)")
            db.executemany(
                "INSERT INTO control VALUES(?,?)",
                [(key, str(self.now)) for key in ("sync_at", "portable_at", "refine_at")]
                + [("portable_status", "{}")],
            )
            db.execute("CREATE TABLE service_v3(singleton INTEGER PRIMARY KEY,status TEXT,retry INTEGER)")
            db.execute("INSERT INTO service_v3 VALUES(1,'ok',0)")
            db.execute(
                "CREATE TABLE usage_v4(k TEXT PRIMARY KEY,stamp INTEGER,seconds REAL,input INTEGER,output INTEGER,cached INTEGER,n INTEGER,streams INTEGER,status TEXT)"
            )
        (self.base / "desktop.json").write_text(
            '{"checked":%d,"failed":0}' % self.now
        )

    def tearDown(self):
        self.tmp.cleanup()

    def profile(self, **values):
        result = {
            "status": "ready",
            "attempt": self.now,
            "failures": 0,
            "retry_at": 0,
            "failure_since": 0,
            "checked": self.now * 1000,
            "processed": 0,
            "pending": 0,
            "cards": 0,
        }
        result.update(values)
        return result

    def observe(self, profile):
        with patch("open_profile.status", return_value=profile):
            return health.observe(self.base, self.now)

    def test_fresh_upgrade_can_write_receipt_before_loading_new_extractor(self):
        # setup has already imported the previous semantic_index in this process.
        # The first signed upgrade must be reportable without any extractor imports.
        with patch.dict(sys.modules, {"open_profile": None}):
            updated = runpy.run_path(health.__file__)
            self.assertEqual(updated["advance"]({},self.now,{},{},self.fail)["state"],"ok")
            self.assertEqual(updated["_profile_status"](self.base)["status"],"unreadable")

    def test_first_profile_failure_is_silent(self):
        status, problems = self.observe(
            self.profile(status="retry", failures=1, failure_since=self.now * 1000)
        )
        self.assertEqual(status["profile"], "retry")
        self.assertNotIn("profile", problems)

    def test_three_persistent_profile_failures_are_detected_after_healthy_exit(self):
        status, problems = self.observe(
            self.profile(status="retry", failures=3, failure_since=(self.now - 600) * 1000)
        )
        self.assertEqual(status["profile"], "failed")
        self.assertEqual(problems["profile"], ("worker", 3600))

    def test_profile_stall_and_recovery(self):
        status, problems = self.observe(
            self.profile(
                status="pending",
                attempt=(self.now - 13 * 3600) * 1000,
                checked=(self.now - 13 * 3600) * 1000,
                pending=8,
            )
        )
        self.assertEqual(status["profile"], "stalled")
        self.assertIn("profile", problems)
        recovered, remaining = self.observe(self.profile(status="ready"))
        self.assertEqual(recovered["profile"], "ok")
        self.assertNotIn("profile", remaining)

    def test_expected_empty_budget_and_unprovisioned_states_are_normal(self):
        for profile in (
            self.profile(status="deferred"),
            self.profile(status="unprovisioned"),
            self.profile(status="ready", pending=0, cards=0),
        ):
            status, problems = self.observe(profile)
            self.assertNotIn("profile", problems)

    def test_repeated_semantic_failures_override_healthy_process(self):
        path = self.base / "unified/dialogue/checks.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            db.executemany(
                "INSERT INTO usage_v4 VALUES(?,?,?,?,?,?,?,?,?)",
                [
                    (str(i), self.now - i, 0, 0, 0, 0, 0, 0, "failed")
                    for i in range(1, 4)
                ],
            )
        status, problems = self.observe(self.profile())
        self.assertEqual(status["semantic"], "failed")
        self.assertEqual(problems["semantic"], ("worker", 3600))

    def test_budget_and_empty_semantic_queue_are_normal(self):
        status, problems = self.observe(self.profile())
        self.assertEqual(status["semantic"], "ok")
        self.assertNotIn("semantic", problems)
        path = self.base / "unified/dialogue/checks.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE service_v3 SET status='budget' WHERE singleton=1")
        status, problems = self.observe(self.profile())
        self.assertEqual(status["semantic"], "budget")
        self.assertNotIn("semantic", problems)

    def test_advance_alerts_once_after_two_observations_and_recovers(self):
        sent = []
        first = health.advance(
            {}, self.now, {}, {"semantic": ("worker", 3600)}, sent.append
        )
        self.assertEqual(sent, [])
        second = first
        for offset in (900, 1800, 2700):
            second = health.advance(
                second,
                self.now + offset,
                {},
                {"semantic": ("worker", 3600)},
                sent.append,
            )
            self.assertEqual(sent, [])
        second = health.advance(
            second,
            self.now + 3600,
            {},
            {"semantic": ("worker", 3600)},
            sent.append,
        )
        self.assertEqual(sent, [{"worker"}])
        still_failed = health.advance(
            second,
            self.now + 4500,
            {},
            {"semantic": ("worker", 3600)},
            sent.append,
        )
        self.assertEqual(sent, [{"worker"}])
        recovered = health.advance(still_failed, self.now + 5400, {}, {}, sent.append)
        self.assertEqual(recovered["state"], "ok")
        self.assertEqual(recovered["incidents"], {})
        self.assertEqual(sent, [{"worker"}])


if __name__ == "__main__":
    unittest.main()
