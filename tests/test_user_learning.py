"""User-level learning via the normal resolver, without a workspace registration."""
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
import codex_experience as e
import desktop_experience as desktop
import semantic_index as si
import semantic_raw as raw
import semantic_worker as worker


class UserService(unittest.TestCase):
    decision = "这个后台页面的订单批量导出功能就这么定了。每个文件最多装七百三十条业务记录，表头另算，各个分片都保留表头。只需一句确认，不改文件。"
    question = "后台页面订单批量导出，按之前定的方案，一千五百条记录会生成几个文件，算上表头各有多少行？"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.user = Path(tmp.name).resolve()
        home = patch.object(Path, "home", return_value=self.user)
        home.start()
        self.addCleanup(home.stop)
        self.brain = self.user / "external-brain"
        self.brain.mkdir()
        self.home = self.user / ".codex"
        self.base = self.home / "engineering-experience"
        self.base.mkdir(parents=True)
        self.git = self.user / "fresh"
        dot = self.git / ".git"
        (dot / "objects").mkdir(parents=True)
        (dot / "HEAD").touch()
        self.folder = self.user / "new folder"
        self.folder.mkdir()
        self.scratch = self.user / "Documents/Codex/2026-06-06/new-chat"
        self.scratch.mkdir(parents=True)
        (self.brain / "projects.conf").write_text("", "utf8")
        self.now = int(time.time() * 1000)

    def loc(self, p, sid="a"):
        return d.bind_scratch(d.location(p, self.brain, self.home, vars(e)), sid)

    def enable(self):
        desktop.enable_user(self.base)
        self.now = int(time.time() * 1000) + 1500

    def test_opt_in_git_plain_and_boundaries(self):
        self.assertIsNone(self.loc(self.folder))
        self.assertEqual(self.loc(self.git)[1].parents[1].name, "isolated")
        self.enable()
        for path in (self.folder, self.git, self.scratch):
            self.assertEqual(self.loc(path)[1], self.base / "unified/dialogue/checks.sqlite")
        self.assertNotEqual(self.loc(self.git)[0], self.loc(self.folder)[0])
        self.assertNotEqual(self.loc(self.scratch)[0], self.loc(self.scratch, "b")[0])
        for p in (self.user, self.user/"private", self.brain, self.user/".ssh",
                  self.home, self.git/".git", self.user/"Documents"):
            p.mkdir(exist_ok=True)
            self.assertIsNone(self.loc(p), p.name)
        desktop.exclude_folder(self.base, self.git)
        self.assertIsNone(self.loc(self.git))
        self.assertEqual(self.loc(self.folder)[1].parents[1].name, "unified")
        (self.base / "pause").touch()
        self.assertIsNone(self.loc(self.folder))

    def test_no_identity_from_copied_origin_and_no_history_before_consent(self):
        first = desktop.enable_user(self.base, first_install=True)
        self.assertEqual(first["since"], first["profile_since"])
        self.assertEqual(desktop.enable_user(self.base), first)
        ids = set()
        for root in (self.git, self.folder):
            (root / ".git/objects").mkdir(parents=True, exist_ok=True)
            (root / ".git/HEAD").touch()
            (root / ".git/config").write_text('[remote "origin"]\nurl=https://example.invalid/o/r.git\n')
            loc = self.loc(root)
            with closing(d.connect(loc)) as db:
                ids.add(db.execute("SELECT source_project(?)", (loc[0].stem,)).fetchone()[0])
        self.assertEqual(len(ids), 2)
        with closing(d.connect(self.loc(self.scratch))) as db:
            self.assertTrue(d.scratch_relevant(db, "最终决定，书展读者交流按圆桌分组，结束前留一刻钟提问。"))
            self.assertFalse(d.scratch_relevant(db, "最终决定，我的病历和体检如何处理。"))

    def test_continue_only_strong_same_topic_not_other_projects(self):
        self.enable()
        loc = self.loc(self.scratch)
        db = d.connect(loc)
        self.addCleanup(db.close)
        si.capture_v3(db,loc[0].stem,"a","one",self.now,self.decision,"")
        db.commit()
        def recall(q, uid, folder=None):
            loc2 = self.loc(folder or self.scratch, "b")
            with closing(d.connect(loc2)) as other, other:
                return si.semantic_offer(other, loc2[0].stem, q, uid, self.now+1500, "b", offline=True) or ""
        self.assertIn("七百三十",recall(self.question,"one-q"))
        self.assertNotIn("七百三十",recall(self.question,"new-app",self.git))
        self.assertNotIn("七百三十",recall("新问题，后台页面的订单批量导出怎么写？","other"))
        self.assertNotIn("七百三十",recall("按之前的方案，后台页面的配色怎么选？","generic"))
        self.assertNotIn("七百三十",recall("别用历史。"+self.question,"skip"))
        si.capture_v3(db,loc[0].stem,"a","undo",self.now+500,"撤回刚才的订单批量导出决定。","")
        db.commit()
        self.assertNotIn("七百三十",recall(self.question,"later"))

    def test_private_and_conditional(self):
        self.enable()
        for i, prefix in enumerate(("只限本项目，", "如果", "有人说", "不要记录，")):
            loc = self.loc(self.scratch,str(i))
            with closing(d.connect(loc)) as db, db:
                si.capture_v3(db,loc[0].stem,str(i),str(i),self.now,prefix+self.decision,"")
        other=self.loc(self.scratch,"other")
        with closing(d.connect(other)) as db, db:
            self.assertNotIn("七百三十",si.semantic_offer(db,other[0].stem,self.question,"t",self.now+1200,"other",offline=True) or "")

    def test_natural_confirmation_without_inventing_column_base(self):
        text = "这个项目的 CSV 导入表头校验就这样定了。表头区分大小写，去掉首尾空白后再判重。重复时同时给出两列的列号。简单确认，不改文件。"
        self.assertTrue(raw.assent(text, "就这样定了"))
        self.assertTrue(raw.assent(self.decision, "就这么定了"))
        self.assertEqual(d.extract(text)["status"],"accepted")
        for pre in ("要是","请问","他们觉得","别人说","有人说","假设","如果","先别","据说","客户说","他认为"):
            self.assertFalse(raw.assent(pre+text, "就这样定了"),pre)
        self.enable()
        loc=self.loc(self.git)
        with closing(d.connect(loc)) as db, db:
            d.remember(db, loc[0].stem,"abc","tid",self.now,text,None,"")
            answer = d.advise(db,loc[0].stem,"这个项目的 CSV 导入表头冲突校验之前是怎么定的？","new",self.now+1)
            for s in ("大小写","空白","列号"):
                self.assertIn(s,answer)
            self.assertNotIn("从 1 开始",answer)


    def test_project_local_rules_do_not_escape_through_the_legacy_channel(self):
        self.enable()
        source = self.loc(self.folder)
        text = "这个项目的 CSV 导入表头校验就这样定了。表头区分大小写，去掉首尾空白后再判重。重复时同时给出两列的列号。简单确认，不改文件。"
        with closing(d.connect(source)) as db, db:
            row = d.remember(db,source[0].stem,"s","u",self.now,text,None,"")
            self.assertTrue(row["limited"])
            self.assertEqual(db.execute("select count(*) from pool.journal").fetchone()[0],0)
        other = self.loc(self.git)
        with closing(d.connect(other)) as db, db:
            self.assertFalse(d.advise(db,other[0].stem,"这个工程的 CSV 导入表头冲突校验之前定的规则是什么？","x",self.now+50))

    def test_cross_project_with_independently_worded_projection(self):
        self.enable()
        (self.base / "local-learning.enabled").write_bytes(b"1")
        phrase = "我们做批量导入，最终决定，批量导入先预览每一行错误，再让人选择继续还是取消导入。用一句话确认。"
        local = "批量导入先逐行预览错误，再由操作者选择继续或取消，避免直接提交不可见失败。"
        generic = "高风险批处理应先展示可定位的逐项校验结果，再提供继续与放弃选项；以错误可见性和选择结果验证流程。"
        loc = self.loc(self.git)
        with closing(d.connect(loc)) as db, db:
            si.capture_v3(db, loc[0].stem, "a", "one", self.now, phrase, "")
            raw.apply_batch(db, [([phrase],[("one",None,"a")])],
                            {1:[["D","最终决定",local,generic,0]]}, live=True)
        other = self.loc(self.folder)
        with closing(d.connect(other)) as db, db:
            def outcome(q, t):
                return si.semantic_offer(db, other[0].stem, q, t, self.now+31, "b", offline=True) or ""
            a = outcome("批量导入有的行数据出错，交互怎么设计能避免直接写入，保证用户能核对出错行？", "query")
            self.assertIn("可定位的逐项校验结果", a)
            self.assertNotIn("最终决定", a)
            self.assertNotIn("不可见失败", a)
            self.assertFalse(outcome("批量导入的按钮配什么颜色合适？", "other"))
            self.assertFalse(outcome("这个项目之前怎么定的批量导入流程，如何避免直接写入？","history"))

    def test_repaired_projection_recovers_without_private_leak_or_early_approval(self):
        self.enable()
        (self.base / "local-learning.enabled").write_bytes(b"1")
        phrase = "我们做批量导入，最终决定，批量导入先预览每一行错误，再让人选择继续还是取消导入。用一句话确认。"
        local = "批量导入先逐行预览错误，再由用户选择继续或取消整个导入。"
        pub = "批量导入逐项展示校验不通过的行，在实际写入之前允许操作人继续或取消。"
        one = ["D","最终决定",local,[phrase,pub],0]
        self.assertEqual(raw.assess([phrase],one)[3],pub)
        self.assertIsNone(raw.assess([phrase],one[:3]+[[phrase,""],0])[3])
        loc = self.loc(self.git)
        with closing(d.connect(loc)) as db, db:
            si.capture_v3(db,loc[0].stem,"a","old",self.now,phrase,"")
            raw.apply_batch(db,[([phrase],[("old",None,"a")])],{1:[one[:3]+["",0]]},live=True)
            self.assertEqual(db.execute("select count(*) from pool.account_checks_v1").fetchone()[0],0)
            db.execute("insert into pool.demand_v5 values(?,?)",("old",self.now//1000))
            raw.repair_bounds(db,lambda data,prompt:(json.dumps([[1,pub]]),{}))
            self.assertEqual(db.execute("select shared,card from pool.windows_v3").fetchone(),(0,None))
            self.assertEqual(db.execute("select count(*) from pool.account_checks_v1").fetchone()[0],1)
        other = self.loc(self.folder)
        with closing(d.connect(other)) as db, db:
            q="批量导入有的行数据出错，交互怎么设计能避免直接写入，保证用户能核对出错行？"
            hint = si.semantic_offer(db,other[0].stem,q,"new",self.now+25,"b",offline=True) or ""
            self.assertIn("实际写入之前",hint)
            self.assertNotIn("整个导入",hint)
            self.assertFalse(si.semantic_offer(db,other[0].stem,"批量导入的按钮配什么颜色？","miss",self.now+40,"b",offline=True))

    def test_no_raw_cross_project_no_sync_revocation(self):
        self.enable()
        (self.base / "local-learning.enabled").write_bytes(b"1")
        example = "批量导入采用预览。最终决定，批量导入先预览每一行错误，再让人选择是否继续导入。"
        example = example.replace("是否继续", "继续还是取消")
        public = "批量导入时先预览逐行错误清单，确认继续或放弃后再写入"
        rec = ["D", "最终决定", "批量导入先预览逐行错误，再选择继续或取消",public,0]
        self.assertEqual(raw.assess([example],rec)[3], public)
        loc=self.loc(self.git)
        with closing(d.connect(loc)) as db, db:
            si.capture_v3(db,loc[0].stem,"a","src",self.now,example,"")
            raw.apply_batch(db,[([example],[("src",None,"a")])],{1:[rec]},live=True)
            self.assertEqual(db.execute("select state,shared,card from pool.windows_v3").fetchone(),("D",0,None))
            self.assertEqual(db.execute("select count(*) from pool.account_checks_v1").fetchone()[0],1)
            self.assertNotIn(public.encode(),db.execute("select detail from pool.account_checks_v1").fetchone()[0])
        other=self.loc(self.folder)
        def read(uid):
            with closing(d.connect(other)) as db, db:
                return si.semantic_offer(db,other[0].stem,"批量导入出错要先预览逐行错误清单吗，如何避免直接写入？",uid,self.now+2000,"b",offline=True) or ""
        self.assertIn(public,read("q"))
        self.assertNotIn("最终决定",read("peek"))
        with closing(d.connect(loc)) as db, db:
            si.capture_v3(db,loc[0].stem,"a","rev",self.now+500,"撤回之前批量导入的决定。","")
        self.assertNotIn(public,read("end"))
