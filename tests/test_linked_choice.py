"""A follow-up can settle a question before background extraction completes."""
import sqlite3
import sys
import time
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import semantic_index as index
import semantic_raw as raw
import semantic_worker as worker


class LinkedChoice(unittest.TestCase):
    first = "这个项目打算加订单批量导出，默认每个文件最多装多少行合适？出个简短方案，只讨论不改文件。"
    choice = "修正一下，考虑下游导入工具的限制，就这么定了。订单导出每个文件最多 730 条业务记录，表头另算，每个分片都保留表头。只回复一句话确认，不改文件。"
    query = "这个项目一次批量导出 1500 条订单时，按我们的方案会生成几个文件？每个文件各有多少行？限 100 字。不要改文件。"

    def setUp(self):
        db = self.db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript(
            "ATTACH ':memory:' AS pool;" + index.SEMANTIC_SQL
            + "CREATE TABLE offers(id PRIMARY KEY,topic,flags,source,stamp);"
        )
        db.create_function("source_project", 1, lambda x: x)
        db.create_function("source_area", 0, lambda: "personal")
        self.now = (worker.day_boundary(int(time.time())) + 7200) * 1000

    def add(self, uid, msg, answer=""):
        index.capture_v3(self.db, "one", "old", uid, self.now, msg, answer)
        self.now += 1000

    def pair(self, choice=None):
        self.add("ask", self.first, "我建议默认每份五万行。")
        self.add("set", choice or self.choice)

    def recall(self, turn, repo="one"):
        return index.semantic_offer(self.db, repo, self.query, turn, self.now, "new", offline=True) or ""

    def test_pending_same_project_then_withdrawal(self):
        self.pair()
        msg = self.recall("q0")
        self.assertIn("730", msg)
        self.assertIn("表头", msg)
        self.assertIn("未核实", msg)
        self.assertNotIn("已有约定", msg)
        self.assertNotIn("730", self.recall("q1", "other"))
        self.add("undo", "撤回刚才的订单导出每个文件最多 730 条的做法。")
        self.assertNotIn("730", self.recall("q2"))

    def test_queue_and_evidence(self):
        self.pair()
        plan = worker.schedule(self.db, self.now // 1000 + 30)
        self.assertTrue(plan)
        self.assertIn("set", plan[0])
        self.assertEqual(plan[1][-1], "choice")
        record = ["D", "就这么定了", "订单每个文件导出730条业务记录，表头另算并保留", "", 1]
        self.assertEqual(raw.assess([self.choice], record)[0], "D")
        raw.apply_batch(self.db, [([self.first], [("ask", None, "old")]),
            ([self.choice, [self.first, "我建议默认每份五万行。"]], [("set", "ask", "old")])],
            {2: [record]}, live=True)
        self.assertIn("已有约定", self.recall("q3"))
        self.assertIn("730", self.recall("q4"))
        self.assertNotIn("730", self.recall("q5", "other"))

    def test_rationale_is_not_a_condition_or_pending_approval(self):
        for phrase in ["就这么定了", "就这样定了"]:
            self.assertTrue(raw.assent("考虑到设备限制，" + phrase + "。", phrase))
            for sentence in [
                "如果" + phrase + "，会怎样？", "先别说" + phrase, "我没说" + phrase,
                "考虑是否" + phrase, "建议" + phrase, "还没确认，" + phrase,
                phrase + "吗？", phrase + "，等我确认", "不能" + phrase,
                "这里的样例写着“" + phrase + "”。", "如果对方确认，" + phrase,
            ]:
                self.assertFalse(raw.assent(sentence, phrase), sentence)

    def test_no_assent_from_suggestion_or_absent_evidence(self):
        for phrase in ("就这样定下来", "就这么决定了"):
            self.assertTrue(raw.assent("考虑到批处理的限制，" + phrase + "。", phrase))
            self.assertFalse(raw.assent("下周如果可行，" + phrase + "。", phrase))
        self.assertFalse(raw.assent("他提议订单导出拆成多个文件。", "就这么定了"))
        self.assertNotEqual(raw.assess(["就这样定了。"],
            ["D", "就这样定了", "分片命名使用日期后缀", "", 0])[0], "D")

    def test_undecided_never_replaces_the_question(self):
        self.pair("考虑是否就这么定了？订单导出每个文件最多 730 条业务记录，表头另算。")
        self.assertFalse(worker.schedule(self.db, self.now // 1000 + 30))
        self.assertNotIn("730", self.recall("no"))
