"""Choice, rejection, delivery and attribution are different events."""
import json
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import codex_dialogue as cd
import profile_context as ctx
import profile_evaluation as pe
import profile_review as rr
import profile_semantic as ps


class Decisions(unittest.TestCase):
    question = "在目录和清单中选择适合核对的设计，哪个方案更好？"
    summary = "选择便于逐项检查的列表设计和操作方式"

    def test_local_first_keeps_refusals_and_does_not_query_over_a_match(self):
        card = dict(scene="目录设计", choice="按层级对比", limit="", stamp=99, support=2)
        with (TemporaryDirectory() as name,
              patch.object(ctx, "can_query", return_value=True),
              patch.object(ctx, "contextual_cards", return_value=[card]) as local,
              patch.object(ctx, "wake_review") as wake):
            p = Path(name)
            for disabled in ("不要参考", "不需要建议", "直接执行", "只答数字", "已经决定"):
                self.assertEqual(ctx.decision_packet(p, disabled+self.question, [], 500, []), ("", False))
            local.assert_not_called()
            self.assertEqual(ctx.decision_packet(p, self.question, [], 500, []),
                             (ctx.profile_render([card]), False))
            local.return_value = []
            self.assertEqual(ctx.decision_packet(p, self.question, [], 500, []),
                             (ctx.DECISION_QUERY, True))
            wake.assert_called_once_with(p)
            (p / "pause").touch()
            self.assertEqual(ctx.decision_packet(p, self.question, [], 500, []), ("", False))

    def test_delegation_only_matches_reviewed_live_records(self):
        card = dict(scene="目录设计", choice="按层级对比", limit="", stamp=99, support=2)
        other = dict(card, choice="保留上次筛选", record="r")
        with patch.object(ps.pr, "profile_cards", return_value=[card]), \
             patch.object(ps.pr, "profile_candidates", side_effect=lambda a,b,c,items: items):
            self.assertEqual(ps.local_options(Path("."), self.question, 100, [other], True), [other])
            self.assertIn(card, ps.local_options(Path("."), self.question, 100, [other], False))

    def test_same_id_with_replaced_text_cannot_be_issued(self):
        card = dict(scene="目录设计", choice="按层级对比", limit="", stamp=99, support=2, record="x")
        with (patch.object(ps, "current_text", return_value=self.question),
              patch.object(ps, "lookup", return_value=[card]),
              patch.object(ps, "portable", return_value=[dict(card, choice="替换")]),
              patch.object(ps, "permitted", return_value=True),
              patch.object(ps.bv, "fingerprint", return_value="active"),
              patch("profile_decision.local", side_effect=self.fail)):
            self.assertEqual(ps.suggest(Path("."), self.summary, decision=True), "")

    def test_refusal_or_late_revocation_cannot_fall_through(self):
        def search(base, text, summary, identity, info):
            info["lookup_status"] = status
            if status == "applicability":
                raise TimeoutError
            if status == "selected":
                return [dict(record="deleted")]
            return []
        with patch.object(ps, "current_text", return_value=self.question), \
             patch.object(ps, "lookup", side_effect=search), \
             patch.object(ps, "portable", return_value=[]), \
             patch.object(ps, "permitted", return_value=True), \
             patch.object(ps.bv, "fingerprint", return_value="active"), \
             patch("profile_decision.local", side_effect=self.fail):
            for status in ("abstain", "policy", "selected", "applicability", "budget", "review"):
                self.assertFalse(ps.suggest(Path("."), self.summary, decision=True))

    def test_real_lookup_path_one_review_instance_and_no_raw_export(self):
        now = int(time.time()*1000)
        c = dict(scene="目录设计", choice="按层级对比", record="a", limit="", support=2, stamp=now)
        other = dict(c, choice="逐行对照", record="b")
        owner = self
        calls = []
        class Search:
            stats = {"calls": 1, "tokens": 18}
            def __init__(self, base, identity, texts):
                owner.assertEqual(texts, {owner.summary})
            def documents(self, values, deadline, query=False, read_only=False):
                owner.assertNotIn(owner.question, values)
                if query:
                    owner.assertEqual(values, [owner.summary])
                    return {values[0]: [1.0, 0.]}
                owner.assertTrue(read_only)
                return {values[0]: [1., 0.], values[1]: [0.05, 0.95]}
        def model(req):
            self.assertNotIn(self.question, req[0])
            calls.append(req[1])
            if "结果" in req[1]:
                return {"结果": "Y" if "逐行对照" in req[0] else "N"}, {}
            return {"A": "Y"}, {}
        from contextlib import nullcontext
        with (TemporaryDirectory() as tmp,
              patch.object(ps, "permitted", return_value=True),
              patch.object(ps.po, "read", return_value={}),
              patch.object(ps.po, "write"),
              patch.object(ps, "current_text", return_value=self.question),
              patch.object(ps, "portable", return_value=[c, other]),
              patch.object(ps, "local_options", return_value=[]),
              patch.object(ps.privacy, "server", return_value=nullcontext(model)) as server,
              patch.object(ps, "ApprovedSearch", Search)):
            trace = {"decision": True}
            self.assertEqual(ps.lookup(Path(tmp), self.question, self.summary, "a", trace), [c, other])
            self.assertEqual(trace["vector_calls"], 1)
            self.assertEqual(calls, [{"A": "YN"}])
            server.assert_called_once()


class FullAnswer(unittest.TestCase):
    def test_verified_source_binding(self):
        sid = "thread"
        uid = cd.digest(cd.digest(sid), "turn")
        reply = "先做试用。最终仍选保留旧版。"
        def encode(text=reply, end="task_complete", source="user"):
            return [dict(type="session_meta",payload=dict(id=sid,originator="Codex Desktop",
                    thread_source=source,source="vscode")),
                    dict(type="event_msg",payload=dict(type="item_completed",thread_id=sid,
                    turn_id="turn",item=dict(type="AgentMessage",phase="final_answer",
                    content=[dict(type="Text",text=text)]))),
                    dict(type="event_msg",payload=dict(type=end,turn_id="turn"))]
        with TemporaryDirectory() as root:
            f=Path(root)/"synthetic.jsonl"
            for n,rows in enumerate([encode(),encode("另一个答案"),encode(end="turn_aborted"),
                                      encode(source="agent_created_thread"),encode()[:-1]]):
                f.write_text("".join(json.dumps(r)+"\n"for r in rows), encoding="utf8")
                self.assertEqual(pe.answer_selection(f,sid,{uid:cd.digest(reply)}),
                                 {uid:reply} if not n else {})

    def test_whole_answer_cannot_promote_overlap_or_lose_the_reversal(self):
        row = [1, "怎么办", "先检查再写入", "必须先检查。〔片段已省略〕",""]
        answer = "必须先检查。\n但目前改为直接写入。"
        trace = {"spans":[None, [2,3], None]}
        def verifier(req):
            self.assertIn(answer.splitlines()[-1], req[0])
            return {"核对":"N"}, {}
        self.assertEqual(pe.whole_vote(verifier, answer, row, trace), "veto")
        self.assertEqual(pe.whole_vote(self.fail, "没有该证据", row, trace), "unverified")
        self.assertEqual(pe.whole_vote(lambda _:({"核对":"U"}, {}), answer, row, trace),"unverified")


    def test_affirmative_model_cannot_override_an_explicit_reversal(self):
        row = [1, "怎么设计", "参考", "预览后确认。〔片段已省略〕", ""]
        trace = {"spans": [None, [0,5],None]}
        yes = lambda _: ({"核对": "Y"}, {})
        self.assertEqual(pe.whole_vote(yes,"预览后确认。这是最终选择。",row,trace),"confirmed")
        self.assertEqual(pe.whole_vote(yes,"预览后确认。上述是需要避免的流程。",row,trace),"veto")
        self.assertEqual(pe.whole_vote(yes,"预览后确认。",row,{}),"no_anchor")

    def test_protected_lines_never_leave_by_the_fragment_route(self):
        from profile_capture import safe_fragment
        suffix = "\n\n建议先评估需求再决定是否迁移。"
        for text in ("不要记录", "密码就是某个值", "Cookie: abcdef", "用户名与私钥",
                     "token=secret", "禁止外发", "家庭情况", "个人记录", "账号为其他人"):
            self.assertFalse(safe_fragment(text + suffix))
        value = safe_fragment("讨论 token 数量如何计算。" + suffix)
        self.assertIn("建议先评估",value)
        self.assertNotIn("token",value)

    def test_only_matching_isolated_desktop_project_can_read_its_own_answer(self):
        import sqlite3
        import codex_experience as eng
        from contextlib import closing
        with TemporaryDirectory() as tmp, closing(sqlite3.connect(":memory:")) as db:
            base = Path(tmp).resolve() / "engineering-experience"
            project = "b"*64
            root = base/"portrait-tests"/project/"desktop"
            target = root/"unified/dialogue/checks.sqlite"
            target.parent.mkdir(parents=True)
            db.execute("ATTACH DATABASE ? AS pool", (str(target),))
            db.executescript("""
                CREATE TABLE pool.windows_v3(id,stream,state,limited,parent);
                CREATE TABLE pool.portrait_case(turn,state,detail,complete,answer);
                CREATE TABLE pool.leads_v6(id,checked);
            """)
            db.execute("INSERT INTO pool.windows_v3 VALUES(?,?,?,0,NULL)",
                       ("k",cd.digest("s"),"U"))
            db.execute("INSERT INTO pool.portrait_case VALUES('k','received',1,0,'hash')")
            def host(_):
                con = sqlite3.connect(":memory:")
                con.execute("CREATE TABLE threads(id,cwd,rollout_path,originator,thread_source,source,updated_at)")
                con.execute("INSERT INTO threads VALUES('s','folder','log','Codex Desktop','user','vscode',?)",
                            (int(time.time()),))
                return con
            with (patch.object(cd,"host",side_effect=host),
                  patch.object(eng,"scope") as scope,
                  patch.object(cd,"transcript",return_value=Path("log")) as tr,
                  patch.object(pe,"answer_selection",return_value={"k":"ok"})):
                for area,stem in (("personal",project),("isolated","a"*64)):
                    scope.return_value=(base/area/(stem+".sqlite"),)
                    self.assertEqual(pe.originals(db,base,["k"]),{})
                tr.assert_not_called()
                scope.return_value=(base/"isolated"/(project+".sqlite"),)
                self.assertEqual(pe.originals(db,base,["k"]),{"k":"ok"})
                db.execute("UPDATE pool.windows_v3 SET state='R'")
                self.assertEqual(pe.originals(db,base,["k"]),{})
