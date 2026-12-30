"""The release command must fail closed before requesting publisher material."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from tools import release as r
from tools import quality_gate as gate


def h(x):
    return hashlib.sha256(str(x).encode()).hexdigest()


class Quality(unittest.TestCase):
    def setUp(self):
        self.now = int(time.time())
        self.prev = dict(digest=h("prior"), serial=101)
        self.payload = h("new")
        self.revision = "1"*40
        items = [dict(case=h(i), project=h(i//2+80), thread=h(i+200),
                      cut=100000, context=h(500+i), target=h(3000+i),
                      history=[h(4000+i), None, h(5000+i)], placebo=h(6000+i)) for i in range(4)]
        trials = [dict(id=h(700+i), group=h(800+i//2)) for i in range(4)]
        plan = dict(schema=2, guide=h("guide"), previous=self.prev["digest"], payload=self.payload,
                    revision=self.revision, serial=102, frozen=self.now-200,
                    development=[h("old")], cases=items, desktop=trials,
                    protocol=h("protocol"))
        self.doc = dict(plan=plan, proof=gate.fingerprint(plan), finished=self.now-1,
                        daily=313000, vectors=500000,
                        checks={k:h(k) for k in gate.SAFETY}, regressions=[],
                        trials=[], answers=[])
        for i, item in enumerate(items):
            self.doc["answers"].append(dict(
                case=item["case"], evidence_before=99001,
                full=[h(i+3),h(i+5),h(i+8)], action=[0,0,1],
                harm=[0,0,0], correction=[0,0,0],
                verdict=[[1,1],[1,1]], basis=h(1000+i), baseline=[0,0],
                frames=[h("old"),h("guide"),h("guide")]))
            r0=self.doc["answers"][-1]
            r0["support"]=[gate.receipt(item,r0,judge=h(j),order=order,
                                        fact=h("fact"),act=h("act"),placebo_match=0)
                           for j,order in enumerate(("012","210"))]
        for i,item in enumerate(trials):
            self.doc["trials"].append(dict(
                id=item["id"], group=item["group"], host="Codex Desktop", model="gpt-6.3-astra",
                trigger="composer", payload=self.payload, time=self.now-80+i,
                hooks=[30,20], answer=h(i+50), source=h(i+50), evidence=h(i),
                provider="text-embedding-3-large", calls=int(i==0), dimensions=3072 if i==0 else 0,
                tokens=50 if i==0 else 0, candidates=3 if i==0 else 0,
                delivered=int(i==0), adopted=int(i==0), negative=int(i==3), harm=0))

    def evaluate(self, doc):
        return gate.verify(doc,self.prev,self.payload,self.revision,102,self.now)

    def test_accepted_only_with_both_controls(self):
        self.assertEqual(self.evaluate(self.doc),"candidate")
        for field,bad in [("verdict",[[1,-1],[1,1]]),("harm",[0,0,1]),
                          ("evidence_before",100000),("correction",[0,0,1]),
                          ("action",[0,0,None])]:
            obj=copy.deepcopy(self.doc)
            obj["answers"][0][field]=bad
            with self.subTest(field=field),self.assertRaises(ValueError):
                self.evaluate(obj)
        for n in (0,1):
            obj=copy.deepcopy(self.doc)
            for row in obj["answers"]:
                row["action"][n]=1
            with self.assertRaises(ValueError):
                self.evaluate(obj)

    def test_no_leakage_or_reuse(self):
        for key,val in [("previous",h("alien")),("revision","2"*40),("payload",h("different")),
                        ("serial",103),("frozen",self.now),("development",[h(80)])]:
            obj=copy.deepcopy(self.doc)
            obj["plan"][key]=val
            obj["proof"]=gate.fingerprint(obj["plan"])
            with self.subTest(key=key),self.assertRaises(ValueError):
                self.evaluate(obj)
        for field,val in [("daily",500001),("vectors",5000001),("checks",{}),
                          ("answers",[]),("trials",[]),("proof",h("x"))]:
            with self.subTest(field=field),self.assertRaises(ValueError):
                self.evaluate({**self.doc,field:val})
        obj=copy.deepcopy(self.doc)
        obj["answers"][0]=obj["answers"][1]
        with self.assertRaises(ValueError):
            self.evaluate(obj)

    def test_desktop_requires_real_delivery_and_complete_evidence(self):
        for field,val in [("payload",h("a")),("calls",0),("dimensions",1536),
                          ("trigger","tool"),("host","fake"),("source",h(31)),("time",self.now),
                          ("adopted",0),("hooks",[4001,15]),("negative",1),("harm",1)]:
            obj=copy.deepcopy(self.doc)
            obj["trials"][0][field]=val
            with self.subTest(field=field),self.assertRaises(ValueError):
                self.evaluate(obj)

    def test_actions_four_to_one_cannot_hide_behind_a_better_review(self):
        for i, row in enumerate(self.doc["answers"]):
            row["action"] = [1,0,int(i == 0)]
        with self.assertRaisesRegex(ValueError, "regressed"):
            self.evaluate(self.doc)

    def test_credit_checks_each_judge_and_unseen_control(self):
        for bad in ("missing_fact","tamper","missing_action","order","placebo","unknown","same_source"):
            obj=copy.deepcopy(self.doc)
            r0=obj["answers"][0]
            item=obj["plan"]["cases"][0]
            review=r0["support"][0]
            if bad=="missing_fact":
                review.pop("fact")
            elif bad=="tamper":
                review["fact"]=h("unrelated")
            elif bad=="missing_action":
                review.pop("act")
            elif bad=="same_source":
                item["placebo"]=item["history"][2]
                obj["proof"]=gate.fingerprint(obj["plan"])
            else:
                if bad=="order":
                    review["order"]=r0["support"][1]["order"]
                else:
                    review["placebo_match"]=1 if bad=="placebo" else None
                review["binding"]=gate.binding(item,r0,review)
            with self.subTest(mode=bad),self.assertRaises(ValueError):
                self.evaluate(obj)

    def test_report_keeps_missing_and_no_history_separate(self):
        cases=self.doc["plan"]["cases"]
        rows=self.doc["answers"]
        cases[0]["history"][0]=None
        for row, votes in zip(rows, ([1,1], [1,0], [None,1], [-1,-1])):
            row["baseline"]=votes
        report=gate.control_report(self.doc["plan"], rows)
        self.assertEqual(report["with_history"],dict(win=0,loss=1,tie=0,split=1,missing=1))
        self.assertEqual(report["without_history"],dict(win=1,loss=0,tie=0,split=0,missing=0))
        with self.assertRaises(ValueError):
            gate.control_report(self.doc["plan"],rows[:-1])

    def test_disjoint_action_and_win_cannot_be_pooled(self):
        # The old gate added both columns independently for each project.
        for i,row in enumerate(self.doc["answers"]):
            row["support"] = []
            if i % 2:
                row["action"] = [0,0,0]
            else:
                row["verdict"] = [[0,0],[0,0]]
        with self.assertRaisesRegex(ValueError, "same-case"):
            self.evaluate(self.doc)

    def test_a_win_and_a_new_action_must_beat_both_controls_together(self):
        for i,row in enumerate(self.doc["answers"]):
            row["support"] = []
            row["verdict"][i % 2] = [0,0]
        with self.assertRaisesRegex(ValueError, "same-case"):
            self.evaluate(self.doc)

    def test_an_empty_prompt_cannot_win_personal_credit(self):
        self.doc["plan"]["cases"][0]["history"][2] = None
        self.doc["proof"] = gate.fingerprint(self.doc["plan"])
        with self.assertRaisesRegex(ValueError, "empty history"):
            self.evaluate(self.doc)

    def test_mismatched_public_instructions_and_missing_baseline(self):
        for key,bad in [("frames",[h("old"), h("guide"), h("other")]),
                        ("baseline",None),("baseline",[True,True]), ("baseline",[1,None])]:
            obj=copy.deepcopy(self.doc)
            obj["answers"][0][key]=bad
            with self.subTest(field=key),self.assertRaises(ValueError):
                self.evaluate(obj)

    def test_shared_behavior_or_missing_proof_cannot_supply_credit(self):
        for mode in ("shared","witness","wrong_target","same_reviewer","copied","source","answer"):
            obj=copy.deepcopy(self.doc)
            row=obj["answers"][0]
            if mode=="shared":
                row["action"][1]=1
            if mode=="witness":
                row["support"].pop()
            if mode=="wrong_target":
                obj["plan"]["cases"][0]["target"]=h("different")
                obj["proof"]=gate.fingerprint(obj["plan"])
            if mode=="same_reviewer":
                row["support"][1]["judge"]=row["support"][0]["judge"]
            if mode=="copied":
                row["support"]=obj["answers"][1]["support"]
            if mode=="source":
                row["support"][0]["fact"]=row["support"][0]["act"]
            if mode=="answer":
                row["full"][2]=h("new answer")
            with self.subTest(mode=mode),self.assertRaises(ValueError):
                self.evaluate(obj)

    def test_a_matched_empty_control_can_be_neutral(self):
        row=self.doc["answers"][0]
        item=self.doc["plan"]["cases"][0]
        item.update(target=None,history=[h("old"),None,None])
        self.doc["proof"]=gate.fingerprint(self.doc["plan"])
        row["full"][2]=row["full"][1]
        row.update(action=[0,0,0],verdict=[[0,0],[0,0]],support=[])
        self.assertEqual(self.evaluate(self.doc),"candidate")
        row["baseline"]=[1,1]
        with self.assertRaises(ValueError):
            self.evaluate(self.doc)

    def test_local_binding_refuses_quote_from_answer_or_wrong_source(self):
        spec=self.doc["plan"]["cases"][0]
        row=self.doc["answers"][0]
        args=dict(history="保留主路径的原始入口",answer="验证切换后原始入口仍然可达",
                  context=["当前问题"],fact="主路径的原始入口",act="原始入口仍然可达",
                  judge=h("reviewer"),order="201",target="独立验收标准",
                  placebo="保持既有数据格式不变",placebo_match=0)
        spec.update(context=gate.fingerprint(args["context"]),
                    placebo=gate.fingerprint(args["placebo"]),
                    target=gate.fingerprint(args["target"]))
        spec["history"][2]=gate.fingerprint(args["history"])
        row["full"][2]=gate.fingerprint(args["answer"])
        self.assertTrue(gate.witness(spec,row,**args))
        for key,value in [("fact",args["act"]),("history","另一条并未送达的历史"),
                          ("act","并未出现过的回答"),("answer","其他回答"),
                          ("placebo","未登记的对照卡片"),("target","其他目标"),
                          ("placebo_match",1),("placebo_match",None)]:
            with self.subTest(field=key),self.assertRaises(ValueError):
                gate.witness(spec,row,**{**args,key:value})
        args["context"].append(args["act"])
        spec["context"]=gate.fingerprint(args["context"])
        with self.assertRaises(ValueError):
            gate.witness(spec,row,**args)


    def test_new_content_cannot_borrow_stable_receipts(self):
        p, old, s, dest = gate.RESTORE
        plan = self.doc["plan"]
        plan.update(previous=old, payload=dest, serial=s, cases=[])
        self.doc.update(answers=[], regressions=[
            dict(case=h(j), old=h(j), restored=h(j)) for j in range(63)])
        plan["regression_ids"] = [row["case"] for row in self.doc["regressions"]]
        self.doc["proof"] = gate.fingerprint(plan)
        self.prev.update(serial=p, digest=old)
        for v in self.doc["trials"]:
            v["payload"] = dest
        with self.assertRaisesRegex(ValueError, "baseline"):
            gate.verify(self.doc,self.prev,dest,self.revision,s,self.now)
        with self.assertRaisesRegex(ValueError, "protocol"):
            gate.verify(self.doc,self.prev,h("new"),self.revision,s,self.now)

    def test_recovery_is_not_a_flag_or_a_fallback(self):
        with self.assertRaises(ValueError):
            self.evaluate({**self.doc,"recovery":True,"answers":[]})
        with self.assertRaises(ValueError):
            self.evaluate({"pass":True})

    def test_real_prepare_rejects_disjoint_gains_before_accessing_key(self):
        # Use the current feed and git revision. Never read publisher storage.
        from base64 import b64decode
        feed=(r.ROOT/r.NAME).read_bytes()
        current=json.loads(b64decode(json.loads(feed)["data"]))
        plan=self.doc["plan"]
        plan.update(previous=current["digest"],payload=current["digest"],
                    serial=current["serial"]+1,
                    revision=self._git(["git","rev-parse","HEAD"]).decode().strip())
        self.doc["proof"]=gate.fingerprint(plan)
        for item in self.doc["trials"]:
            item["payload"]=current["digest"]
        for i,row in enumerate(self.doc["answers"]):
            row["support"]=[]
            if i%2:
                row["action"]=[0,0,0]
            else:
                row["verdict"]=[[0,0],[0,0]]
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"trial.json"
            path.write_text(json.dumps(self.doc),encoding="utf-8")
            with patch.object(sys,"argv",["release","prepare","--publisher",tmp,
                              "--evidence",str(path),"--serial",str(plan["serial"])]), \
                    patch.object(r,"call",side_effect=self._git),patch.object(r,"signing_key") as key:
                with self.assertRaisesRegex(ValueError,"same-case"):
                    r.main()
                key.assert_not_called()
        self.assertEqual(feed,(r.ROOT/r.NAME).read_bytes())

    def test_no_key_or_feed_mutation_without_evidence(self):
        before=(r.ROOT/r.NAME).read_bytes()
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            sys,"argv",["release","prepare","--publisher",tmp,"--serial","9999999999"]
        ), patch.object(r,"call",side_effect=self._git),patch.object(r,"signing_key") as key:
            with self.assertRaisesRegex(ValueError,"quality evidence"):
                r.main()
            key.assert_not_called()
        self.assertEqual((r.ROOT/r.NAME).read_bytes(),before)

    @staticmethod
    def _git(args, body=None):
        if args[1] in ("status","ls-files"):
            return b""
        return __import__("subprocess").check_output(args,cwd=r.ROOT)
