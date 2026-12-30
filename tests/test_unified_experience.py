import json
import time
import unittest

from tests import test_experience_exchange as fixture

x = fixture.x


class Union(unittest.TestCase):
    def setUp(self):
        self.f = fixture.Exchange()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.t = self.f.t
        self.now = int(time.time() * 1000)

    def test_consolidate_withdraw_and_rebuild(self):
        t, q = self.t, self.f.q
        a = t.save("self/a", "就定 CSV 导入表头用 NFC 并保留大小写差异", stamp=self.now)
        b = t.save(
            "leap/a", "就定 CSV 导入表头先去掉首尾空白再用 NFC", stamp=self.now + 1
        )
        self.assertIn("空白", t.read("self/b", q))
        self.assertIn("大小写", t.read("leap/b", q))
        self.assertFalse(t.read("unlisted/c", q))

        def cards():
            with x.database(self.f.base, "unified") as db:
                return x.cards(*x.snapshot(db))

        before = cards()
        cid = next(k for k, v in before.items() if v["action"] == "nfc")
        self.assertEqual(len(before[cid]["evidence"]), 2)
        self.assertEqual(before[cid]["areas"], ["company", "personal"])
        t.save("self/a", "撤回之前的决定", a, stamp=self.now + 2)
        self.assertFalse(t.read("self/a", q))
        self.assertNotIn("大小写", t.read("leap/c", q))
        self.assertIn("NFC", t.read("self/c", q))
        self.assertEqual(cards()[cid]["evidence"], [b["id"]])
        self.f.sync(self.f.base)
        other = self.t.root / "fresh"
        self.f.sync(other)
        self.assertIn("NFC", self.f.query(other, q))
        self.assertNotIn("大小写", self.f.query(other, q))
        t.save("leap/a", "撤回之前的决定", b, stamp=self.now + 3)
        self.f.sync(self.f.base)
        self.f.sync(other)
        self.assertFalse(self.f.query(other, q))
        self.assertNotIn(cid, cards())

    def test_migration_and_conflict(self):
        r = self.t.save("self/a", "就定 CSV 导入表头用 NFC", stamp=self.now)
        with x.database(self.f.base, "unified") as db:
            events, _ = x.snapshot(db)
        for item in events.values():
            item.pop("area")
        v1 = {
            "schema": 1,
            "area": "personal",
            "events": events,
            "decisions": {r["id"]: ["use", ["nfc"]]},
        }
        with x.database(self.t.root / "fresh", "unified") as db:
            x.import_v1(db, "personal", json.dumps(v1))
            one = x.pack(db, "unified")
            x.import_v1(db, "personal", json.dumps(v1))
            self.assertEqual(x.pack(db, "unified"), one)
            v1["area"] = "company"
            with self.assertRaises(ValueError):
                x.import_v1(db, "company", json.dumps(v1))
            self.assertEqual(x.pack(db, "unified"), one)

    def test_same_project_identity(self):
        for place, url in [
            ("self/a", "https://example.org/a/repo.git"),
            ("self/b", "git@example.org:a/repo.git"),
        ]:
            (self.t.root / place / ".git/config").write_text(
                '[remote "origin"]\nurl = ' + url + "\n"
            )
        self.t.save("self/a", "就定 CSV 导入表头用 NFC", stamp=self.now)
        self.t.save("self/b", "撤回之前的 CSV 导入表头决定", stamp=self.now + 1)
        self.assertFalse(self.t.read("leap/b", self.f.q))
        with x.database(self.f.base, "unified") as db:
            ev, _ = x.snapshot(db)
            self.assertEqual(len({r["origin"] for r in ev.values()}), 1)
            self.assertNotIn("example.org", str(ev))

    def test_stale_target_and_variants(self):
        t = self.t
        a = t.save("self/a", "就定 CSV 导入表头用 NFC", stamp=self.now)
        b = t.save("self/a", "就定 CSV 导入表头保留大小写", stamp=self.now + 1)
        t.save("self/a", "撤回之前的决定", a, stamp=self.now + 2)
        self.assertIn("大小写", t.read("leap/b", self.f.q))
        with x.database(self.f.base, "unified") as db:
            events, dec = x.snapshot(db)
        self.assertEqual(
            next(iter(x.cards(events, dec).values()))["evidence"], [b["id"]]
        )
        for index, r in enumerate(events.values()):
            r.update(
                topic="other",
                checks=["failure"],
                facets=[["ui", "flow"], ["data", "service"], ["ui", "flow"]][index],
                subject=str(index),
                op="accepted",
                parent=None,
            )
        groups = x.cards(events, dec)
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(next(iter(groups.values()))["variants"]), 2)

    def test_scope_and_dispute(self):
        self.t.save("leap/a", "就定 CSV 导入表头用 NFC，仅限本项目")
        self.assertFalse(self.t.read("self/b", self.f.q))
        self.t.save("leap/a", "就定 CSV 导入表头保留大小写")
        self.t.save("self/a", "不对，CSV 导入表头不应该保留大小写")
        self.assertIn("相反反馈", self.t.read("leap/b", self.f.q))

    def test_recipe_without_extra_keywords(self):
        a = self.t.save(
            "leap/a",
            "不对，报表的日期范围应该默认最近七天，重置后也需要恢复这个时间范围。只讨论，用一句话复述，不写代码。",
        )
        self.assertEqual(a["status"], "feedback")
        self.assertFalse(self.t.read("self/b", "报表日期范围"))
        b = self.t.save("leap/a", "可以，就按这个方案定下来。只回复收到。", a)
        self.assertEqual(b["parent"], a["id"])
        self.assertIn("最近七天", self.t.read("self/b", "报表日期范围"))
        self.assertFalse(self.t.read("self/b", "最近七天的天气如何"))

    def test_recipe_vs_local_setup(self):
        self.t.save(
            "self/b", "仅在当前本地工程运行初始化命令，需要检查目录和用户工作，不提交。"
        )
        self.t.save("leap/a", "就定报表日期范围为最近七天")
        advice = self.t.read(
            "self/b", "在当前本地工程运行报表日期范围模块，用户工作不提交。"
        )
        self.assertIn("七天", advice)
        self.assertNotIn("初始化", advice)

    def test_review_cannot_silently_drop_independent_choice(self):
        a = self.t.save("self/a", "就定 CSV 导入表头用 NFC", stamp=self.now)
        with x.database(self.f.base, x.POOL) as db:
            x.refine(db, True, lambda rows: ([[0, "skip", []]], {}))
            events, dec = x.snapshot(db)
            self.assertEqual(dec[a["id"]], ["skip", []])
            card = next(iter(x.cards(events, dec).values()))
            self.assertEqual(next(iter(card["variants"].values()))["state"], "review")
        answer = self.t.read("leap/b", self.f.q)
        self.assertIn("NFC", answer)
        self.assertIn("先确认", answer)
        self.t.save("self/a", "撤回之前的决定", a, stamp=self.now + 1)
        self.assertFalse(self.t.read("leap/b", self.f.q))
