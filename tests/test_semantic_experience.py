import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import codex_dialogue as d
import experience_exchange as ex
import semantic_history as hist
import semantic_index as idx
import semantic_privacy as priv
import semantic_worker as worker


class Semantic(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = db = hist.open_index(self.root / "live.sqlite")
        self.addCleanup(db.close)
        db.executescript(d.SCHEMA)
        db.create_function("source_area", 0, lambda: "personal")
        db.create_function("source_project", 1, lambda k: k)
        self.now = int(time.time() * 1000)

    def add(
        self,
        uid="a",
        user="影片字幕的换轨接缝必须留下静默帧，才能避免音爆",
        fact="要求换轨接缝插入无声帧以抑制爆音",
        repo="p",
        stream="s",
    ):
        idx.capture_v3(self.db, repo, stream, uid, self.now, user, "")
        if fact:
            self.db.execute(
                "UPDATE pool.windows_v3 SET state='safe',fact=? WHERE id=? AND state='pending'",
                (fact, uid),
            )
        self.db.commit()
        self.now += 5

    def rows(self):
        return self.db.execute(
            "SELECT id,state,shared,parent FROM pool.windows_v3 ORDER BY rowid"
        ).fetchall()

    def run_batch(self, result):
        def model(rows):
            self.assertTrue(all(len(row) <= 4 for row in rows))
            return json.dumps([len(rows)] + result), {
                "input_tokens": 137,
                "output_tokens": 19,
            }

        return worker.batch(self.db, model)

    def read(self, q="字幕的换轨接缝怎么实现", repo="q", turn="q0"):
        return d.advise(self.db, repo, q, turn, self.now)

    def test_no_optout_material(self):
        self.add(user="这个别记，别存任何内容")
        self.assertEqual(
            self.db.execute(
                "SELECT state,proof,payload FROM pool.windows_v3"
            ).fetchone(),
            ("blocked", "", None),
        )
        self.assertFalse(self.db.execute("SELECT 1 FROM pool.terms_v3").fetchone())
        self.assertIsNone(self.run_batch([]))

    @unittest.skipUnless(os.name == "nt", "DPAPI")
    def test_open_topic_double_route_and_revoke(self):
        self.add()
        self.add()
        card = "在换轨接缝间使用无声帧，核对混音轨道交界处的爆音"
        self.assertEqual(self.run_batch([[1, "F", 0, 1, "接缝", card]]), 1)
        self.assertIn(card, self.read())
        self.assertIn(card, self.read("混音轨道交界处的新规则", turn="q1"))
        self.assertIsNone(self.read("完全不相关的账本", turn="q2"))
        self.assertEqual(
            self.db.execute("select count(*) from pool.usage_v3").fetchone()[0], 1
        )
        self.add("b", "撤回刚才的换轨接缝做法", None)
        self.assertEqual(self.rows()[-1], ("b", "R", 0, "a"))
        self.assertFalse(self.read(turn="q3"))
        self.assertFalse(self.read("混音轨道交界处的新规则", turn="q4"))

    @unittest.skipUnless(os.name == "nt", "DPAPI")
    def test_private_scope_and_missing_proof(self):
        self.add(user="本项目字幕换轨接缝改成静音帧")
        self.add("b", stream="z")
        self.run_batch(
            [
                [1, "D", 0, 1, "接缝", "换轨接缝使用无声帧"],
                [2, "D", 0, 1, "未举证", "换轨接缝使用空白帧"],
            ]
        )
        self.assertEqual(self.rows(), [("a", "F", 0, None), ("b", "invalid", 0, None)])
        self.assertIn("无声帧", self.read(repo="p"))
        self.assertIsNone(self.read())
        self.assertFalse(self.run_batch([]))

    @unittest.skipUnless(os.name == "nt", "DPAPI")
    def test_failure_resumes_and_does_not_advance(self):
        self.add()
        with self.assertRaises(ValueError):
            worker.batch(self.db, lambda rows: ("[0]", {}))
        self.assertEqual(self.rows()[0][1], "safe")
        self.assertIsNone(self.run_batch([]))
        self.db.execute("UPDATE pool.windows_v3 SET next_try=0")
        self.db.commit()
        self.assertEqual(self.run_batch([]), 1)
        self.assertEqual(self.rows()[0][1], "N")

    @unittest.skipUnless(os.name == "nt", "DPAPI")
    def test_matched_legacy_miss_retries_once_without_inline_inference(self):
        now = int(time.time())
        self.now = (now - 86400) * 1000
        self.add()
        self.run_batch([])
        self.db.execute("INSERT INTO pool.refresh_v3(id) VALUES('a')")
        self.db.commit()
        self.now = now * 1000
        self.assertFalse(self.read("和字幕完全无关的筛选框"))
        self.assertEqual(self.rows()[0][1], "N")
        self.assertFalse(self.read("字幕的换轨接缝必须留下静默帧"))
        self.assertEqual(self.rows()[0][1], "pending")
        self.db.execute(
            "UPDATE pool.windows_v3 SET state='safe',fact='要求换轨接缝插入无声帧以抑制爆音'"
        )
        self.assertFalse(worker.due(self.db, now + 60))
        self.assertTrue(worker.due(self.db, now + 1900))
        self.run_batch([])
        self.assertFalse(self.read("字幕的换轨接缝必须留下静默帧"))
        self.assertEqual(self.rows()[0][1], "N")
        self.assertEqual(worker.summary(self.db)["calls"][0], 2)

    @unittest.skipUnless(os.name == "nt", "DPAPI")
    def test_refresh_does_not_revive_withdrawn_or_limited(self):
        self.add()
        self.run_batch([])
        self.add("b", "撤回刚才的做法", None)
        self.add("c", "本项目影片字幕的换轨接缝必须留下静默帧", stream="x")
        self.db.execute("UPDATE pool.windows_v3 SET state='R' WHERE id='b'")
        self.db.execute("UPDATE pool.windows_v3 SET state='private' WHERE id='c'")
        self.db.execute("INSERT INTO pool.refresh_v3(id) VALUES('a'),('c')")
        self.db.commit()
        self.read("字幕的换轨接缝必须留下静默帧")
        self.assertEqual([r[1] for r in self.rows()], ["N", "R", "private"])

    @unittest.skipUnless(os.name == "nt", "DPAPI")
    def test_refresh_respects_budget_and_snapshot(self):
        self.add()
        self.add("z", stream="other")
        self.run_batch([])
        stage = self.root / "old.sqlite"
        with closing(sqlite3.connect(stage)) as dest:
            self.db.backup(dest, name="pool")
        self.assertEqual(hist.enroll_legacy(self.db, stage), 2)
        self.assertEqual(hist.enroll_legacy(self.db, stage), 0)
        self.add("new", stream="new")
        self.run_batch([])
        self.assertFalse(self.read("字幕的换轨接缝必须留下静默帧"))
        self.assertFalse(self.read("字幕的换轨接缝必须留下静默帧", turn="q2"))
        self.assertEqual(sum(r[1] == "pending" for r in self.rows()), 1)
        self.assertEqual(self.rows()[-1][1], "N")
        self.assertEqual(
            self.db.execute(
                "select count(*) from pool.refresh_v3 where requested>0"
            ).fetchone()[0],
            1,
        )

    def test_merge_evidence_without_losing_polarity_or_retractability(self):
        card = "换轨接缝使用静默帧"
        ranked = [
            (10, 10, "a", "c", "F", "不" + card, None, "one", "s1"),
            (9, 9, "b", "u", "F", card, None, "two", "s2"),
            (8, 8, "c", "c", "F", card, None, "three", "s3"),
        ]
        with patch.object(idx, "rank_v3", return_value=ranked):
            answer = idx.semantic_offer(self.db, "p", "接缝", "q", self.now)
        self.assertIn("不" + card, answer)
        self.assertIn("，" + card, answer)
        self.assertIn("多段讨论出现", answer)
        self.assertNotIn("曾选定", answer)
        with patch.object(idx, "rank_v3", return_value=ranked[:2]):
            answer = idx.semantic_offer(self.db, "p", "接缝", "q2", self.now)
        self.assertNotIn("多段讨论出现", answer)

    def test_outbound(self):
        self.assertFalse(priv.guard("用户需要这个设置", "", "要求用户需要这个设置"))
        self.assertFalse(priv.guard("匿名", "", "新功能涉及客户姓名"))
        self.assertFalse(priv.guard("中文", "", "按要求上传文件"))
        self.assertFalse(priv.guard("不许记住", "", "普通设置"))
        self.assertFalse(priv.guard("无", "", "工程测试abc"))
        self.assertFalse(priv.guard("匿名", "", "对照参数一二三456"))
        self.assertTrue(
            priv.guard("把断点放到编码之后，观察出错", "", "要求编码后添加断点复查异常")
        )

    def test_sync_snapshot_excludes_semantic(self):
        with ex.database(self.root, "unified") as db:
            db.executescript(idx.SEMANTIC_SQL.replace("pool.", ""))
            db.execute(
                "INSERT INTO windows_v3(id,area,project,stream,stamp,proof,limited,state,fact) VALUES('x','personal','p','s',1,'h',0,'private','业务资料')"
            )
            db.commit()
            self.assertEqual(ex.snapshot(db), ({}, {}))
            self.assertNotIn("业务资料".encode(), ex.pack(db, "unified"))

    def test_replay_merge_retains_newer_local(self):
        stage = self.root / "import.sqlite"
        src = hist.open_index(stage)
        src.execute(
            "INSERT INTO pool.windows_v3(id,area,project,stream,stamp,proof,limited,state) VALUES('x','company','p','s',1,'h',0,'N')"
        )
        src.commit()
        src.close()
        host = sqlite3.connect(":memory:")
        host.execute("CREATE TABLE threads(cwd,source,thread_source,originator)")
        with patch.object(d, "host", return_value=host):
            self.assertEqual(hist.merge_stage(self.db, stage), 1)
        self.db.execute("UPDATE pool.windows_v3 SET state='R'")
        self.db.commit()
        with patch.object(d, "host") as host2:
            host2.return_value.execute.return_value = []
            self.assertEqual(hist.merge_stage(self.db, stage), 0)
        self.assertEqual(self.rows()[0][1], "R")

    @unittest.skipUnless(os.name == "nt", "DPAPI")
    def test_isolation_and_automatic_repair(self):
        self.add("u", "只讨论一下样式", fact=None)
        self.add("v", "工具必须保留最后一次修改", fact=None)
        groups = list(priv.groups(self.db))
        self.assertEqual([len(g) for g in groups], [1, 1])
        self.db.execute(
            "UPDATE pool.windows_v3 SET state='N',fact='问是否需要修改' WHERE id='v'"
        )
        self.db.commit()
        self.assertEqual(worker.realign(self.db), 1)
        self.assertEqual(worker.realign(self.db), 0)
        self.assertEqual(self.rows()[1][1], "pending")
        self.assertFalse(idx.withdrawal("怎么支持撤回按钮？"))
        self.assertFalse(idx.withdrawal("不要撤回"))
        self.assertTrue(idx.withdrawal("撤回刚才的决定"))

    @unittest.skipUnless(os.name == "nt", "DPAPI")
    def test_idle_and_unresolved_no_inference(self):
        now = int(time.time())
        self.assertFalse(worker.due(self.db, now))
        self.now = (now - 60) * 1000
        self.add("u", "等我拍板后再改成页面入口")
        self.db.execute(
            "INSERT INTO pool.usage_v3 VALUES(?,?,?,?,?,?)", (now, 1, 10, 10, 1, 0)
        )
        self.db.commit()
        self.assertFalse(worker.due(self.db, now))
        self.add("v", "工具必须保留最后一次修改")
        self.assertTrue(worker.due(self.db, now))

    @unittest.skipUnless(os.name == "nt", "DPAPI")
    def test_condition_and_project_scope(self):
        import re

        self.assertTrue(re.search(idx.LOCAL, "只在这个项目的调试期间使用"))
        self.assertTrue(re.search(idx.LOCAL, "仅在测试环境使用"))
        self.assertFalse(re.search(idx.LOCAL, "仅在两个窗口重叠时进行合并"))
        self.add()
        self.db.execute(
            "UPDATE pool.windows_v3 SET card='仅在轨道交界时检查静音帧',shared=0,state='F'"
        )
        self.db.commit()
        worker.rescope(self.db)
        self.assertEqual(self.rows()[0][1:3], ("safe", 0))
        self.run_batch([[1, "F", 0, 1, "接缝", "仅在换轨接缝发生爆音时检查字幕无声帧"]])
        worker.rescope(self.db)
        self.assertEqual(self.rows()[0][1:3], ("F", 1))
