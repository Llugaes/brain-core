"""Recovery scheduling: no user prompt waits for inference or publishes a private fact."""
import json
import sys
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import codex_dialogue as d
import desktop_experience as desktop
import semantic_index as si
import semantic_raw as raw
import semantic_worker as sw
from tests import test_user_learning as fixture


class Priority(unittest.TestCase):
    phrase = "我们做批量导入，最终决定，批量导入先预览每一行错误，再让人选择继续还是取消导入。用一句话确认。"
    local = "批量导入先逐行预览错误，再由用户选择继续或取消整个导入。"
    public = "批量导入逐项展示校验不通过的行，在实际写入之前允许操作人继续或取消。"
    question = "批量导入有的行数据出错，交互怎么设计能避免直接写入，保证用户能核对出错行？"

    def setUp(self):
        f = fixture.UserService()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.enable()
        self.base = f.base
        (self.base / "local-learning.enabled").write_bytes(b"1")
        self.now = f.now
        self.t = self.now // 1000 + 40
        self.src, self.dst = f.loc(f.git), f.loc(f.folder)
        self.db = d.connect(self.src)
        self.addCleanup(self.db.close)

    def add(self, uid="target", ready=True):
        with self.db as db:
            si.capture_v3(db, self.src[0].stem, uid, uid, self.now, self.phrase, "")
            if ready:
                raw.apply_batch(db, [([self.phrase], [(uid, None, uid)])],
                                {1: [["D", "最终决定", self.local, "", 0]]}, live=True)

    def ask(self, turn="q"):
        with closing(d.connect(self.dst)) as db, db:
            return si.semantic_offer(db, self.dst[0].stem, self.question, turn,
                                     self.now + 30000, "other", offline=True) or ""

    def spent(self, n):
        with self.db as db:
            for i in range(n):
                db.execute("insert into pool.usage_v4 values(?,?,0,0,0,0,0,0,'ok')", (str(i), self.t-15))
                db.execute("insert into pool.runs_v5 values(?,?,?,?)", (str(i), *sw.TERRA, "choice"))

    def test_actual_demand_wins_over_unrelated_work(self):
        self.add()
        self.assertFalse(self.ask())
        self.spent(1)
        self.assertFalse(sw.budget(self.db, self.t))
        self.assertEqual(sw.requested_check(self.db, self.t), "target")
        with self.db as db:
            db.execute("insert into pool.rollup_clock_v5 values(1,?)", (sw.day_boundary(self.t),))
        plans = []
        def model(data, prompt, **kw):
            plans.append(data)
            return json.dumps([[1, self.public]]), {"input_tokens": 10, "output_tokens": 1}
        with patch.object(sw, "invoke", side_effect=model), patch("time.time", return_value=self.t):
            sw.tick(self.base)
        self.assertEqual(plans, [[[1, self.local]]])
        self.assertIn("实际写入之前", self.ask("q2"))
        self.assertFalse(sw.requested_check(self.db, self.t+90))
        self.assertEqual(self.db.execute("select shared,card from pool.windows_v3").fetchone(), (0, None))

    def test_fresh_lookup_jumps_queue_but_never_exceeds_cap(self):
        self.add(ready=False)
        self.assertFalse(self.ask())
        self.spent(1)
        self.assertEqual(sw.schedule(self.db, self.t)[1][-1], "lookup")
        with self.db as db:
            db.execute("update pool.windows_v3 set next_try=?", (self.t+10,))
        self.assertIsNone(sw.schedule(self.db, self.t))
        with self.db as db:
            db.execute("delete from pool.usage_v4")
            db.execute("delete from pool.runs_v5")
        self.spent(8)
        self.assertIsNone(sw.schedule(self.db, self.t+100))

    def test_generalization_keeps_an_independently_confirmed_action_anchor(self):
        self.local = "批量导入先展示每行错误，再由用户选择继续或取消导入。"
        self.public = "批量操作先提供逐项校验结果，再让用户在执行前明确选择继续或终止，并验证选择生效。"
        self.add()
        self.assertFalse(self.ask())
        raw.repair_bounds(self.db, lambda *_: (json.dumps([[1,self.public]]),{}), preferred="target")
        self.assertTrue(self.db.execute("select 1 from pool.account_checks_v1").fetchone())
        answer = self.ask("another")
        self.assertIn(self.public.rstrip("。"), answer)
        self.assertNotIn(self.local.rstrip("。"), answer)
        self.assertNotIn("最终决定", answer)
        for n,question in enumerate(("批量导入的按钮配什么颜色合适？", "批量导入时同名行如何校验？")):
            self.question = question
            self.assertFalse(self.ask("unrelated"+str(n)))

    def test_previous_open_question_does_not_displace_confirmed_projection(self):
        self.add()
        self.assertFalse(self.ask())
        raw.repair_bounds(self.db, lambda *_: (json.dumps([[1,self.public]]),{}), preferred="target")
        with closing(d.connect(self.dst)) as db, db:
            si.capture_v3(db, self.dst[0].stem, "prior", "first", self.now+22000,
                          self.question+"给一份简短的设计。", "")
        question = self.question
        self.question += "列出验收步骤，限七十字。"
        reply = self.ask("revisit")
        self.assertIn("本人其他讨论提炼的通用检查", reply)
        self.assertIn(self.public.rstrip("。"), reply)
        self.assertNotIn(question, reply)
        self.question = "只看本仓，" + self.question
        self.assertNotIn(self.public.rstrip("。"), self.ask("local"))

    def test_two_old_questions_cannot_fill_both_slots_for_a_rephrased_task(self):
        self.add()
        self.assertFalse(self.ask())
        raw.repair_bounds(self.db, lambda *_: (json.dumps([[1,self.public]]),{}), preferred="target")
        with closing(d.connect(self.dst)) as db, db:
            for n, tail in enumerate(("给一份简短的设计。","列出验收步骤，限七十字。")):
                si.capture_v3(db, self.dst[0].stem, "old"+str(n), "q"+str(n),
                              self.now+22000+n, self.question+tail, "")
        self.question = "批量导入的数据有几行出错，用户想在写入前核对。请写出这一步里界面应该展示什么、用户有哪些操作，各有什么结果。"
        answer = self.ask("rephrased")
        self.assertIn(self.public.rstrip("。"), answer)
        self.assertNotIn("原话片段", answer)

    def test_recent_request_across_daily_boundary_precedes_unrelated_work(self):
        self.add(ready=False)
        self.assertFalse(self.ask())
        previous = sw.day_boundary(self.t) * 1000 - 1
        with self.db as db:
            db.execute("update pool.windows_v3 set stamp=? where id='target'", (previous,))
            si.capture_v3(db, self.dst[0].stem, "other", "other", self.now, self.phrase, "")
            db.execute("update pool.windows_v3 set stamp=? where id='other'", (previous-5000,))
        selected, route = sw.schedule(self.db, self.t)
        self.assertEqual(selected, {"target"})
        self.assertEqual(route[-1], "daily")

    def test_limit_and_irrelevant_queries_do_not_create_a_rush_job(self):
        self.add(ready=False)
        for n, question in enumerate((
            "批量导入的按钮配什么颜色合适？", "只看本仓，" + self.question,
        )):
            self.question = question
            self.assertFalse(self.ask(str(n)))
        self.assertFalse(self.db.execute("select 1 from pool.demand_v5").fetchone())

    def test_incomplete_answer_is_not_a_decision_to_reject(self):
        self.add()
        self.assertFalse(self.ask())
        with self.assertRaises(ValueError):
            raw.repair_bounds(self.db, lambda *_: ("[]", {}), preferred="target")
        self.assertEqual(sw.requested_check(self.db, self.t), "target")
        self.assertFalse(self.db.execute("select * from pool.account_checks_v1").fetchall())
        raw.repair_bounds(self.db, lambda *_: (json.dumps([[1,self.public]]),{}), preferred="target")
        self.assertIn("实际写入之前", self.ask("after"))

    def test_budget_deferral_keeps_check_available_after_restart(self):
        self.add()
        self.assertFalse(self.ask())
        from semantic_budget import Deferred
        with self.assertRaises(Deferred):
            raw.repair_bounds(self.db, lambda *_: (_ for _ in ()).throw(Deferred()),
                              preferred="target")
        with closing(d.connect(self.dst)) as fresh:
            self.assertEqual(sw.requested_check(fresh, self.t), "target")
            raw.repair_bounds(fresh, lambda *_: (json.dumps([[1,""]]),{}), preferred="target")
            self.assertIsNone(sw.requested_check(fresh, self.t))
            self.assertFalse(fresh.execute("select * from pool.account_checks_v1").fetchall())
            self.assertEqual(fresh.execute("select review from pool.raw_v4").fetchone(),(-2,))

    def test_limit_retraction_and_spend_block_priority(self):
        self.add()
        self.assertFalse(self.ask())
        with self.db as db:
            db.execute("update pool.windows_v3 set limited=1")
            self.assertIsNone(sw.requested_check(db,self.t))
            db.execute("update pool.windows_v3 set limited=0, state='R'")
            self.assertIsNone(sw.requested_check(db,self.t))
            db.execute("update pool.windows_v3 set state='D'")
        self.spent(8)
        self.assertIsNone(sw.requested_check(self.db,self.t+100))

    def test_due_profile_after_restart_and_hourly_timer(self):
        with patch("open_profile.status", return_value={"status":"retry","retry_at":(self.t+61)*1000+1}):
            self.assertEqual(desktop.profile_wakeup(self.base,self.t,self.t+3600),self.t+62)
            self.assertEqual(desktop.profile_wakeup(self.base,self.t+90,self.t+3600),self.t+90)
        with patch("open_profile.status", return_value={"status":"ready","retry_at":0}):
            self.assertEqual(desktop.profile_wakeup(self.base,self.t,self.t+3600), self.t+3600)
