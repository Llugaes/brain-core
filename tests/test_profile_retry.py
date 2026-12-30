import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import open_profile as op
import semantic_budget as cost
import user_profile as up


class ProfileRetry(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.now = int(time.time() * 1000)

    def rows(self, count=2):
        return [
            up.Row(
                str(i),
                "personal",
                "p",
                "s",
                self.now - 2 * up.DAY - i,
                "",
                "N",
                "用户证据记录" + str(i),
            )
            for i in range(count)
        ]

    def test_failure_keeps_batch_and_backoff_until_success(self):
        rows = self.rows()
        calls = []

        def fail(items, prompt, **options):
            calls.append(items)
            raise RuntimeError("temporary")

        state = op.update(self.base, rows, {}, self.now, fail)
        self.assertEqual(state["status"], "retry")
        self.assertEqual(state["failures"], 1)
        self.assertEqual(state["failure_since"], self.now)
        self.assertGreaterEqual(state["retry_at"], self.now + 60_000)
        self.assertEqual(len(state["batch_keys"]), len(calls[0]))

        blocked = op.update(self.base, rows, state, state["retry_at"] - 1, fail)
        self.assertEqual(blocked["retry_at"], state["retry_at"])
        self.assertEqual(len(calls), 1)

        def succeed(items, prompt, **options):
            calls.append(items)
            return json.dumps([len(items)]), {"input_tokens": 1, "output_tokens": 1}

        done = op.update(self.base, rows, blocked, blocked["retry_at"], succeed)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1], calls[0])
        self.assertEqual(done["status"], "ready")
        self.assertEqual(done["failures"], 0)
        self.assertEqual(done["retry_at"], 0)
        self.assertEqual(done["failure_since"], 0)
        status = op.status(self.base)
        self.assertTrue(
            {"attempt", "failures", "retry_at", "failure_since"} <= set(status)
        )

    def test_scoped_evidence_cannot_poison_or_escape_the_queue(self):
        rows = self.rows(1)
        rows[0].text = "这个项目我喜欢清单按年级顺序排列。"
        def answer(items, prompt, **options):
            raw = [1, ["整理教学清单", "偏好以年级次序排列", "", [[1, "按年级"]]]]
            return json.dumps(raw), {"input_tokens": 60, "output_tokens": 20}

        state = op.update(self.base, rows, {}, self.now, answer, drain=True)
        self.assertEqual((state["status"], state["scoped"], state["cards"]), ("ready", 1, []))
        self.assertEqual(state["done"], [op.key(rows[0])])
        rows[0].text = "这个项目我喜欢清单按学期排列。"
        state = op.update(self.base, rows, {}, self.now, answer, drain=True)
        self.assertEqual(state["status"], "retry")
        self.assertEqual(state["done"], [])

    def test_started_state_exposes_recovery_wakeup(self):
        rows = self.rows()
        keys = [op.key(row) for row in rows]
        previous = {
            "cards": [],
            "done": [],
            "status": "started",
            "attempt": self.now,
            "batch_keys": keys,
        }
        early = op.update(self.base, rows, previous, self.now + 1)
        self.assertEqual(early["status"], "started")
        self.assertEqual(early["retry_at"], self.now + 60_000)
        self.assertEqual(op.status(self.base)["retry_at"], self.now + 60_000)

        late = op.update(self.base, rows, early, self.now + 60_000)
        self.assertEqual(late["status"], "retry")
        self.assertEqual(late["failures"], 1)

    def test_retry_does_not_switch_to_newly_inserted_batch(self):
        original = self.rows(121)
        selected = []

        def fail(items, prompt, **options):
            selected.append(items)
            raise ValueError("temporary")

        state = op.update(self.base, original, {}, self.now, fail)
        self.assertEqual(len(state["batch_keys"]), 120)
        inserted = self.rows(1)[0]
        inserted = up.Row(
            "new", inserted.area, inserted.project, inserted.stream,
            inserted.stamp, inserted.prev, inserted.state, inserted.text,
        )
        current = [inserted, *original]

        def succeed(items, prompt, **options):
            selected.append(items)
            return json.dumps([len(items)]), {"input_tokens": 1, "output_tokens": 1}

        result = op.update(self.base, current, state, state["retry_at"], succeed)
        self.assertEqual(selected[1], selected[0])
        self.assertEqual(result["pending"], 2)

    def test_deferred_is_not_a_failure_or_a_busy_retry(self):
        rows = self.rows()
        with patch.object(cost, "LIMIT", 0):
            state = op.update(
                self.base, rows, {}, self.now, lambda *args, **kwargs: self.fail()
            )
        self.assertEqual(state["status"], "deferred")
        self.assertEqual(state["failures"], 0)
        self.assertGreaterEqual(state["retry_at"], self.now + 15 * 60 * 1000)

        called = []

        def invoke(items, prompt, **options):
            called.append(1)
            return json.dumps([len(items)]), {"input_tokens": 1, "output_tokens": 1}

        with patch.object(cost, "LIMIT", 0):
            later = op.update(self.base, rows, state, self.now + 1, invoke)
        self.assertEqual(called, [])
        self.assertEqual(later["status"], "deferred")
        self.assertEqual(later["retry_at"], state["retry_at"])
        # The ledger, rather than equality with any particular timestamp,
        # determines whether a separately triggered wake is affordable.
        op.update(self.base, rows, later, self.now + 17_000, invoke)
        self.assertEqual(called, [1])

    def test_withdrawn_sources_are_not_replayed(self):
        rows = self.rows(3)
        def fail(*a, **kw):
            raise RuntimeError("offline")
        state = op.update(self.base, rows, {}, self.now, fail)
        def recover(items, prompt, **options):
            self.assertEqual(len(items), 2)
            self.assertNotIn(rows[1].text, str(items))
            return "[2]", {"input_tokens": 3, "output_tokens": 1}
        state = op.update(self.base, [rows[0],rows[2]], state, state["retry_at"], recover)
        self.assertEqual(state["status"],"ready")
        self.assertEqual(set(state["done"]),{op.key(rows[0]), op.key(rows[2])})

    def test_retry_intervals_and_failure_count_survive_reload(self):
        rows = self.rows()
        now = self.now
        def fail(*args, **kw):
            raise RuntimeError("offline")
        for failures, delay in enumerate((60, 120, 300, 900), 1):
            state = op.update(self.base, rows, op.load(self.base), now, fail)
            self.assertEqual(state["failures"], failures)
            self.assertEqual(state["retry_at"] - state["attempt"], delay * 1000)
            now = state["retry_at"]

    def test_deferred_rechecks_budget_without_spending_or_counting_failure(self):
        rows = self.rows()
        called = []

        def invoke(items, prompt, **options):
            called.append(items)
            return json.dumps([len(items)]), {"input_tokens": 1, "output_tokens": 1}

        with patch.object(cost, "LIMIT", 0):
            state = op.update(self.base, rows, {}, self.now, invoke)
            still_blocked = op.update(self.base, rows, state, self.now, invoke)
        self.assertEqual(called, [])
        self.assertEqual(still_blocked["status"], "deferred")
        self.assertEqual(still_blocked["failures"], 0)
        self.assertEqual(still_blocked["retry_at"], state["retry_at"])

        recovered = op.update(
            self.base, rows, still_blocked, still_blocked["retry_at"], invoke
        )
        self.assertEqual(len(called), 1)
        self.assertEqual(recovered["status"], "ready")

    def test_legacy_retry_without_batch_keys_resumes_current_batch(self):
        rows = self.rows()
        called = []

        def invoke(items, prompt, **options):
            called.append(items)
            return json.dumps([len(items)]), {"input_tokens": 1, "output_tokens": 1}

        previous = {
            "cards": [],
            "done": [],
            "status": "retry",
            "attempt": self.now - 120_000,
            "failures": 1,
            "failure_since": self.now - 180_000,
            "retry_at": self.now - 1,
        }
        result = op.update(self.base, rows, previous, self.now, invoke)
        self.assertEqual(len(called), 1)
        self.assertEqual(len(called[0]), len(rows))
        self.assertEqual(result["status"], "ready")


if __name__ == "__main__":
    unittest.main()
