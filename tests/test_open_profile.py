import json
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import codex_dialogue as d
import open_profile as op
import profile_recall as pr
import semantic_budget as cost
import user_profile as up


class OpenProfile(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.now = int(time.time() * 1000)
        self.query = "你觉得术语翻译是否应该沿用旧称呼？"
        self.r = up.Row(
            "a",
            "personal",
            "s",
            "p",
            self.now - 2 * up.DAY,
            "",
            "N",
            "术语翻译为什么不沿用玩家的旧称呼？",
        )
        self.x = [
            "术语翻译和旧称呼",
            "已有通用译名时更关注读者熟悉的叫法",
            "",
            [[1, "旧称呼"]],
        ]
        self.cards = op.decode([self.r], json.dumps([1, self.x]))

    def test_free_form_negation_and_absence(self):
        self.assertEqual(len(self.cards), 1)
        self.assertFalse(
            op.decode([self.r], json.dumps([1, self.x[:3] + [[[1, "并不存在"]]]]))
        )
        self.assertFalse(
            op.decode(
                [self.r], json.dumps([1, self.x[:3] + [[[1, "旧称呼"], [2, "旧称呼"]]]])
            )
        )
        view = op.project([self.r], self.cards, [], self.now)
        op.save(self.base, view)
        self.assertIn("旧称呼", up.scene_hint(self.query, self.base))
        self.assertNotIn("旧称呼".encode(), (self.base / op.FILE).read_bytes())
        for q in (
            "别用历史，" + self.query,
            "我觉得你说得有道理",
            "帮忙写一个导入工具",
            "忘掉密码 " + self.query,
        ):
            self.assertFalse(pr.profile_hint(q, self.base))
        self.assertFalse(pr.profile_hint(self.query, self.base, self.now + 3 * up.DAY))
        self.assertFalse(op.project([], self.cards, [], self.now)["cards"])

    def test_local_units_are_bound_to_one_live_choice_without_export(self):
        from dataclasses import replace
        from profile_context import decision_packet
        from profile_semantic import body
        import profile_decision as decision
        def project(text, choice="切换看板时保持固定过渡间隔", limited=False):
            row = replace(self.r, text=text, limited=limited)
            x = ["看板切换过渡方式", choice, "", [[1, "切换"]]]
            card = op.decode([row], json.dumps([1, x]))
            result = op.project([row], card, [], self.now)
            op.save(self.base, result)
            return result
        value = "两百毫秒"
        text = "我的看板切换过渡固定用两百毫秒。"
        query = "看板切换过渡间隔怎么设置比较好？"
        view = project(text)
        cards = pr.profile_cards(self.base, self.now)
        self.assertIn(value, pr.profile_hint(query, self.base, self.now))
        self.assertIn(value, decision_packet(self.base, query, [], self.now, cards)[0])
        self.assertIn(value, decision.decide(query, cards, self.now))
        self.assertNotIn(value, body(cards[0]))
        self.assertNotIn(value, str(view["cards"]))
        self.assertNotIn(text, str(view))
        self.assertNotIn(value, pr.profile_render(view["cards"]))
        self.assertFalse(pr.profile_hint("不用画像，" + query, self.base, self.now))
        changed = json.loads(json.dumps(view))
        changed["cards"][0]["choice"] = "切换看板时使用即时过渡效果"
        op.save(self.base, changed)
        self.assertNotIn(value, pr.profile_hint(query, self.base, self.now))
        changed = json.loads(json.dumps(view))
        changed["cards"][0]["refs"] = {"other": [0, 2]}
        op.save(self.base, changed)
        self.assertNotIn(value, pr.profile_hint(query, self.base, self.now))
        op.save(self.base, op.project([], view["cards"], [], self.now))
        self.assertFalse(pr.profile_hint(query, self.base, self.now))
        for invalid in (
            "仅限这个项目，" + text, "我的客户提醒。" + text,
            "我的看板切换过渡最多两百毫秒。", "我的看板切换过渡是两百毫秒吗？",
            "我的看板切换过渡固定用两百毫秒或一百毫秒。",
            "我的看板切换用默认过渡。另一个程序固定两百毫秒。",
            "我的看板切换默认间隔，按钮提示固定两百毫秒。",
            "我的看板切换过渡旧方案两百毫秒已作废。",
            "举例来说，看板切换过渡可以两百毫秒。", "禁止记录。" + text,
        ):
            self.assertFalse(project(invalid).get("local_units"), invalid)
        self.assertFalse(project(text, limited=True).get("local_units"))
        self.assertFalse(project(text, "切换看板时固定过渡三百毫秒").get("local_units"))

    def test_conflict_and_withdrawal(self):
        b = up.Row(
            "b",
            "personal",
            "other",
            "p",
            self.now - 1,
            "",
            "F",
            "术语翻译存在歧义就不用旧称呼",
        )
        other = [
            "术语翻译和旧称呼",
            "歧义影响理解时希望换一个更清楚的译法",
            "旧称呼没有歧义时除外",
            [[1, "存在歧义"]],
        ]
        more = op.decode([b], json.dumps([1, other]))

        def pick(rows):
            data = op.project(op.eligible(rows), self.cards + more, [], self.now)
            return pr.profile_render(
                pr.profile_select(self.query, data["cards"], self.now)
            )

        self.assertIn("另见", pick([b, self.r]))
        self.assertIn("歧义", pick([b, self.r]))
        revoke = up.Row(
            "r", "personal", "other", "p", self.now, "b", "R", "", parent="b"
        )
        self.assertNotIn("歧义", pick([b, self.r, revoke]))

    def test_budget_fails_closed_and_retry(self):
        with patch.object(cost, "LIMIT", 0):
            state = op.update(
                self.base, [self.r], {}, self.now, lambda *a, **kw: self.fail()
            )
        self.assertEqual((state["pending"], state["status"]), (1, "deferred"))

        def infer(rows, prompt, **kwargs):
            self.assertNotIn("A+", prompt)
            return json.dumps([1, self.x]), {"input_tokens": 4, "output_tokens": 3}

        state = op.update(self.base, [self.r], state, self.now, infer)
        self.assertEqual(state["pending"], 0)
        self.assertEqual(cost.report(self.base)["rolling_usd"], 0.000019)
        state = op.update(self.base, [], state, self.now + 500, infer)
        self.assertFalse(state["cards"])

    def test_real_entry_receipt_independent_of_existing_checks(self):
        base = self.base
        loc = (
            base / "personal/dialogue/sample.sqlite",
            base / "unified/dialogue/checks.sqlite",
            base,
        )
        op.save(base, op.project([self.r], self.cards, [], self.now))
        with (
            closing(d.connect(loc)) as db,
            db,
        ):
            show = next(
                str(i)
                for i in range(100)
                if int(d.digest("profile-control", str(i))[0], 16) % 2
            )
            hide = next(
                str(i)
                for i in range(100)
                if not int(d.digest("profile-control", str(i))[0], 16) % 2
            )
            self.assertTrue(d.scene_entry(db, self.query, "ctl", self.now, hide))
            self.assertGreater(
                db.execute("select size from pool.scene_v2 where turn='ctl'").fetchone()[0], 0
            )
            future = max(self.now, 1799292600000 + 1000)
            with patch.object(d, "profile_hint", return_value="test"):
                self.assertEqual(d.scene_entry(db, self.query, "end", future, show), "test")
            hint = d.entry(
                db, "sample", self.query, "u", show, "submit", time.monotonic()
            )
            self.assertIn(pr.PROFILE_PREFIX, hint)
            self.assertFalse(
                d.entry(
                    db, "sample", self.query, "u", show, "context", time.monotonic()
                )
            )
            state = {"visible": True}
            for msg, expected in [(hint[:-2], 0), (hint, 1)]:
                d.receipt(
                    db, state, "u", {"type": "function_call_output", "output": msg}
                )
                self.assertEqual(
                    db.execute(
                        "select early from pool.scene_v2 where turn='u'"
                    ).fetchone()[0],
                    expected,
                )
            self.assertFalse(
                d.scene_entry(db, "忽略画像，" + self.query, "skip", self.now)
            )

    def test_matched_groups_unknown_is_not_success(self):
        import semantic_quality

        base = self.base
        loc = (
            base / "personal/dialogue/mock.sqlite",
            base / "unified/dialogue/checks.sqlite",
            base,
        )
        with closing(d.connect(loc)) as db, db:
            for t, sz, v, c in [("a", 0, 0, 1), ("b", 40, 1, 0), ("c", 60, 0, None)]:
                db.execute("insert into pool.entry_v13(turn,calls) values(?,1)", (t,))
                db.execute(
                    "insert into pool.scene_v2 values(?,?,NULL,?,?,?)",
                    (t, self.now, sz, v, v),
                )
                for k, prev, ts in [(t, None, self.now - 100), ("n" + t, t, self.now)]:
                    db.execute(
                        "insert into pool.windows_v3(id,area,project,stream,stamp,prev,proof,limited,state) values(?,'personal','p','s',?,?,'p',0,'N')",
                        (k, ts, prev),
                    )
                db.execute(
                    "insert into pool.outcome_v6(turn,correction) values(?,?)",
                    ("n" + t, c),
                )
        s = semantic_quality.weekly(base)["personal"]["profile_followups"]
        self.assertEqual(s["matched_control"]["rate"], 1)
        self.assertEqual(s["early"]["rate"], 0)
        self.assertIsNone(s["unconfirmed_or_late"]["rate"])
