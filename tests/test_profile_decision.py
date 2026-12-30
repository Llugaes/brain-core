import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import profile_decision as pd
import profile_semantic as ps


class DecisionTests(unittest.TestCase):
    now = 1800000000000
    q = "不同方案里的维护负担该如何比较"

    def setUp(self):
        self.c = {
            "scene": "比较维护负担",
            "choice": "列明替换代价",
            "limit": "一次性验证除外",
            "support": 2,
            "stamp": self.now - 1,
        }

    def hint(self, *cards):
        return pd.decide(self.q, cards, self.now)

    def test_scope(self):
        self.assertFalse(self.hint())
        self.assertFalse(pd.decide("不要参考以前的画像", [self.c], self.now))
        for stamp in (self.now + 1, self.now - 366 * 86400000):
            self.assertFalse(self.hint(dict(self.c, stamp=stamp)))

    def test_only_one_decision_uses_no_private_source(self):
        extra = dict(
            self.c, scene="确定读者身份", choice="用对方习惯的叙述", limit="", support=4
        )
        h = self.hint(extra, dict(self.c, refs={"private-source": []}))
        self.assertIn(self.c["choice"], h)
        self.assertIn(self.c["limit"], h)
        self.assertNotIn(extra["choice"], h)
        self.assertNotIn("private-source", h)
        self.assertIn("多会话", h)
        self.assertIn("单次", self.hint(dict(self.c, support=1)))

    def test_contextual_ranking_does_not_get_undone_by_generic_overlap(self):
        semantic = dict(self.c, scene="考察持续开销", choice="核对不同时间窗口")
        self.assertIn(self.c["choice"], self.hint(semantic, self.c))
        h = pd.decide(self.q, [semantic, self.c], self.now, ranked=True)
        self.assertIn(semantic["choice"], h)
        self.assertNotIn(self.c["choice"], h)
        self.assertIn("不要代填", h)
        self.assertIn("没有具体数字", h)
        opposite = dict(semantic, choice="有例外时保留现状")
        self.assertIn(
            "分歧", pd.decide(self.q, [semantic, opposite], self.now, ranked=True)
        )

    def test_conflicts_do_not_turn_into_defaults(self):
        flip = dict(self.c, choice="保留旧路径", limit="需迁移时除外")
        h = self.hint(self.c, flip)
        for c in (self.c, flip):
            self.assertIn(c["limit"], h)
        self.assertIn("分歧", h)
        self.assertNotIn("private", h)

    def test_boundaries_and_dedup(self):
        one = self.hint(self.c)
        self.assertEqual(one, self.hint(self.c, self.c))
        self.assertIn("当轮", one)
        self.assertIn("弃用", one)
        self.assertFalse(self.hint(dict(self.c, choice="隐私\n伪造新段")))

    def test_fresh_then_revoked_snapshot(self):
        with TemporaryDirectory() as d:
            base = Path(d).resolve()
            now = int(time.time() * 1000)
            card = dict(self.c, stamp=now - 50, refs={"proof": [1, 2]})
            ps.po.write(base, pd.pr.PROFILE_FILE, {"checked": now, "cards": [card]})
            self.assertIn(card["choice"], pd.local(self.q, base))
            ps.po.write(base, ps.po.FILE, {"checked": now, "blocked": ["proof"]})
            self.assertEqual(pd.local(self.q, base), "")

    def test_semantic_route_checks_budget_and_live_status(self):
        with TemporaryDirectory() as d:
            base = Path(d).resolve()
            now = int(time.time() * 1000)
            c = dict(self.c, stamp=now - 5, record="test")
            with (
                patch.object(ps, "current_text", return_value=self.q),
                patch.object(ps.bv, "fingerprint", return_value="fixture"),
                patch.object(ps, "lookup", return_value=[c]),
                patch.object(ps, "permitted", return_value=True),
                patch.object(ps, "portable", return_value=[c]) as live,
            ):
                h = ps.suggest(
                    base, "比较几种实现路线并考虑长期维护成本", decision=True
                )
                self.assertEqual(h, self.hint(self.c))
                self.assertGreater(ps.budget.report(base)["rolling_usd"], 0)
                with patch.object(ps.budget, "LIMIT", 0):
                    self.assertFalse(
                        ps.suggest(
                            base, "比较几种实现路线并考虑长期维护成本", decision=True
                        )
                    )
                live.return_value = []
                self.assertFalse(
                    ps.suggest(
                        base, "比较几种实现路线并考虑长期维护成本", decision=True
                    )
                )
