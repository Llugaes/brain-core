import json
import subprocess
import sys
import time
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import codex_dialogue as d
import experience_exchange as x

from tests import test_codex_dialogue as fixture


class Exchange(unittest.TestCase):
    def setUp(self):
        self.t = fixture.TestDecisions()
        self.t.setUp()
        self.addCleanup(self.t.doCleanups)
        self.base = self.t.home / "engineering-experience"
        self.remote = self.t.root / "origin.git"
        subprocess.run(["git", "init", "--bare", "-q", str(self.remote)], check=True)
        self.q = "CSV 导入表头查重"

    def sync(self, base):
        with x.database(base, "unified") as db:
            x.replica(base, "unified", db, test_remote=self.remote)
            return x.pack(db, "unified")

    def query(self, base, q):
        f = base / "unified/dialogue"
        with (
            closing(d.connect((f / "target.sqlite", f / "checks.sqlite", None))) as db,
            db,
        ):
            return d.advise(
                db, "target", q, str(time.time_ns()), int(time.time() * 1000)
            )

    def test_sync_revoke_and_offline(self):
        now = int(time.time() * 1000)
        row = self.t.save(
            "self/a",
            "你给我记一下，CSV 导入表头比较去掉首尾空白并用 NFC，项目代号黑熊。",
            stamp=now,
        )
        self.assertEqual(row["status"], "accepted")
        first = self.sync(self.base)
        self.assertNotIn("黑熊", str(json.loads(first)))
        b = self.t.root / "b"
        self.assertEqual(first, self.sync(b))
        self.assertIn("NFC", self.query(b, self.q))
        self.assertIn("NFC", self.t.read("leap/b", self.q))
        f = b / "unified/dialogue"
        with (
            closing(
                d.connect(
                    (b / "company/dialogue/second.sqlite", f / "checks.sqlite", None)
                )
            ) as db,
            db,
        ):
            d.remember(
                db,
                "second",
                "sid2",
                "turn1",
                now + 1,
                "就定连续保存时行内提示不抢焦点",
                None,
                "",
            )
        self.t.save("self/a", "撤回之前的决定", row, stamp=now + 2)
        self.sync(self.base)
        last = self.sync(b)
        self.assertFalse(self.query(b, self.q))
        self.assertEqual(last, self.sync(self.base))
        new = self.t.root / "new"
        self.assertEqual(last, self.sync(new))
        self.assertFalse(self.query(new, self.q))
        self.assertIn("焦点", self.query(new, "连续保存后焦点被提示抢走"))

    def test_schema(self):
        self.t.save("self/a", "就定连续保存后行内提示不抢焦点")
        with x.database(self.base, "unified") as db:
            obj = json.loads(x.pack(db, "unified"))
            with self.assertRaises(ValueError):
                x.merge(db, "company", json.dumps(obj))
            next(iter(obj["events"].values()))["signals"] = ["secret"]
            with self.assertRaises(ValueError):
                x.merge(db, "unified", json.dumps(obj))
            with self.assertRaises(ValueError):
                x.refine(db, True, lambda rows: ([[0, "use", ["unexpected"]]], {}))
            self.assertEqual(x.status(db)["queue"], 1)
            self.assertEqual(
                x.refine(db, True, lambda rows: ([[0, "use", ["focus"]]], {})), 1
            )
            self.assertEqual(x.refine(db, True), 0)
            self.assertEqual(x.status(db)["verdict"], 1)

    def test_live_and_cancel(self):
        loc = self.t.loc("self/a")
        with closing(d.connect(loc)) as db, db:
            text = "你给我记一下，验收前先用窄屏连续处理第二条记录"
            row = d.extract(text)
            self.assertEqual(row["status"], "accepted")
            d.live_event(db, loc[0].stem, "x", 400, text, row, None, True)
            self.assertIsNone(d.advise(db, "target", "窄屏交互验收", "x", 500))
            self.assertIn("第二条", d.advise(db, "target", "窄屏交互验收", "y", 500))
            self.assertEqual(
                db.execute("select count(*) from pool.journal").fetchone()[0], 0
            )
            db.execute("update pool.tail set expires=1")
            self.assertFalse(d.advise(db, "target", "窄屏交互验收", "z", 500))
        self.assertFalse(d.extract("假设我说你给我记一下，CSV 导入用 NFC，会如何？"))
        self.assertFalse(d.extract("不要记住，CSV 导入表头改用 NFC"))

    def test_quick_pin_scope(self):
        self.t.save("self/a", "你给我记一下，以后后台分析页默认展示最近七天")
        self.assertIn("七天", self.t.read("self/b", "报表时间筛选"))
        self.assertIn("七天", self.t.read("leap/b", "报表时间筛选"))
        self.t.save("self/a", "记住，连续保存成功时保持焦点，仅限本项目。")
        self.assertFalse(self.t.read("self/b", "保存提示焦点"))

    def test_cross_device_revoke_only_unique_and_local_block(self):
        t = self.t
        first = t.save("self/a", "就定 CSV 导入表头先用 NFC 归一化")
        self.assertIn("NFC", t.read("self/b", self.q))
        t.save("self/b", "撤回跨设备同步过来的 CSV 导入表头查重决定")
        self.assertFalse(t.read("self/a", self.q))
        self.assertFalse(t.read("self/c", self.q))
        with x.database(self.base, "unified") as db:
            ev, _ = x.snapshot(db)
            self.assertEqual(
                [r["parent"] for r in ev.values() if r["op"] == "withdrawn"],
                [first["id"]],
            )
        t.save("self/a", "就定 CSV 导入表头去掉首尾空白")
        self.assertIn("空白", t.read("self/c", self.q))
        t.save("self/b", "就定 CSV 导入表头区分大小写")
        t.save("self/c", "撤回跨设备同步过来的 CSV 导入表头决定")
        with x.database(self.base, "unified") as db:
            ev, _ = x.snapshot(db)
            last = max(ev.values(), key=lambda v: v["stamp"])
            self.assertIsNone(last["parent"])

    def test_novel_combination_requires_review(self):
        self.t.save("self/a", "我希望设计一个界面模块")
        self.assertFalse(self.t.read("self/b", "界面模块设计"))
        with x.database(self.base, "unified") as db:
            self.assertEqual(
                x.refine(db, True, lambda rows: ([[0, "feedback", ["clarity"]]], {})), 1
            )
        self.assertIn("关键差异", self.t.read("self/b", "界面模块设计"))

    def test_correction_followed_by_question(self):
        r = d.extract("不对，CSV 导入表头必须按 NFC 规范化。还有哪些风险？")
        self.assertEqual(r["status"], "feedback")
        self.assertEqual(r["flags"], ["nfc"])
        self.assertEqual(d.extract("是不是就按 NFC 处理 CSV 表头？")["status"], "open")
