"""No personal data. Exercise the same read, write, cache and migration gates."""

import json
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing, nullcontext
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import observation_recovery as rec
import portable_observations as p
import profile_recall as pr
import profile_semantic as ps
import semantic_index as idx
import semantic_neighbors as sn
import user_profile as user

from tests import test_portable_observations as transport


class Boundary(unittest.TestCase):
    def test_desktop_requires_fresh_evidence_bound_to_rewrite(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d).resolve()
            text = "例子需要给出不完整的地方再交付。"
            row = user.Row("d", "desktop", "s", "p", 1, None, "F", text)
            ref = p.ref(row.uid)
            key = p.op.key(row)
            r = {
                "kind": "P",
                "refs": [ref],
                "support": 1,
                "stamp": 1,
                "body": ["汇总结果", "披露不足", ""],
            }
            draft = rec.safe_change(r)
            p.write(
                base, rec.FILE, {"items": {rec.code(r): {"state": "source", "old": r}}}
            )
            links = {ref: key}
            receipts = rec.desktop_proofs(base, {key: row}, links)
            export = {
                "links": links,
                "desktop_proofs": receipts,
                "verdicts": {rec.code(r): True},
            }
            self.assertTrue(rec.supported(r, draft, export, {}))
            self.assertFalse(rec.supported(r, dict(draft, stamp=2), export, {}))
            self.assertFalse(rec.supported(r, draft, dict(export, links={}), {}))
            self.assertFalse(rec.supported(r, draft, dict(export, verdicts={}), {}))
            with patch.object(rec.time, "time", return_value=time.time() + 4200):
                self.assertFalse(rec.supported(r, draft, export, {}))

    def test_generic_rewrite_keeps_scope(self):
        for kind in ("F", "D"):
            r = {
                "kind": kind,
                "refs": [p.ref("a")],
                "support": 1,
                "stamp": int(time.time() * 1000),
                "body": ["以云杉工作室为例，检查列表分页后是否保留选择"],
            }
            new = rec.safe_change(r)
            self.assertEqual(
                new, dict(r, body=["以某机构为例，检查列表分页后是否保留选择"])
            )
            self.assertIsNone(
                rec.safe_change(dict(r, body=["仅限云杉工作室的分页处理例外"]))
            )

    def test_recipient_and_cache_bypass(self):
        for t in (
            "仅向王大明说明生产记录",
            "向王大明展示生产记录",
            "只向王、大明解、释任务结果",
            "仅给欧阳小华同步结果",
            "明确向李明分享结果",
            "仅供李明查阅",
            "把结果发给张小明",
            "说明缺口给李明",
            "发给用户张三",
            "让王小明查看项目结果",
            "将结论展示给陈小华",
            "只给小赵看",
            "交由王小明查阅",
            "发、给王小明",
            "生产记录只对张三可见",
            "只让陈小明阅读",
            "仅向指定收件人提供内部账单和住址",
            "仅向指定人员公布资料",
        ):
            with self.subTest(t=t):
                self.assertFalse(p.allowed(t))
                self.assertFalse(p.privacy.safe_summary(t))
                self.assertFalse(ps.review(self.fail, {0: t}))
                self.assertFalse(idx.shareable_text(t))
        for t in (
            "向用户展示审核进度",
            "给新用户提供操作引导",
            "倾向使用中文说明",
            "面向普通用户开放",
            "区分信息不足和明确不满足",
            "向下游传递异常状态",
        ):
            self.assertTrue(p.allowed(t), t)

    def test_legacy_vector_and_local_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            now = int(time.time() * 1000)
            t = "仅向王大明说明生产记录"
            bad = {
                "scene": "处理记录",
                "choice": t,
                "limit": "",
                "stamp": now,
                "support": 1,
                "record": "old",
            }
            p.write(
                base,
                p.FILE,
                {
                    "checked": now,
                    "cards": [bad],
                    "lessons": [{"kind": "F", "text": t, "stamp": now - 1}],
                },
            )
            p.write(
                base,
                p.EXPORT,
                {
                    "records": {
                        "old": {"kind": "P", "body": ["处理记录", t, ""], "refs": []}
                    },
                    "verdicts": {"old": True},
                },
            )
            self.assertFalse(ps.portable(base, now))
            self.assertFalse(pr.profile_cards(base, now))
            self.assertFalse(pr.remote_lesson(t, base, now))
            with closing(sqlite3.connect(":memory:")) as db:
                db.execute("attach ':memory:' as pool")
                db.executescript(idx.SEMANTIC_SQL)
                db.execute(
                    """INSERT INTO pool.windows_v3(id,area,project,stream,stamp,proof,limited,state,card,shared)
                             VALUES ('a','personal','p','s',?,'y',0,'F',?,1)""",
                    (now - 5, t),
                )
                self.assertFalse(list(sn.eligible(db, "z", None, "k", now, True)))


def accept(base, pairs):
    return {rec.code(draft) for _, draft in pairs}


class Recovery(unittest.TestCase):
    def setUp(self):
        self.t = transport.Transport()
        self.t.setUp()
        self.addCleanup(self.t.doCleanups)
        self.a, self.b, self.sync = self.t.a, self.t.b, self.t.sync
        self.card = dict(
            self.t.card, body=["交付评审", "说明结论并披露不足", "仅限关键项符合时"]
        )
        self.old = rec.code(self.card)
        self.new = rec.code(rec.safe_change(self.card))
        text = "前置条件不满足时应该先保留结论。"
        row = user.Row("a", "personal", "sid", "pid", self.t.now, None, "F", text)
        self.meta = {
            "records": {self.old: self.card},
            "dead": [],
            "links": {p.ref("a"): p.op.key(row)},
            "verdicts": {self.old: True},
        }
        p.write(self.a, p.EXPORT, self.meta)
        with p.ex.database(self.a, "unified") as db, db:
            db.executescript(idx.SEMANTIC_SQL.replace("pool.", ""))
            db.execute(
                """INSERT INTO windows_v3(id,area,project,stream,stamp,proof,limited,state,payload)
            VALUES ('a','personal','pid','sid',?,'y',0,'F',?)""",
                (self.t.now, idx.sealed(json.dumps([text, ""]).encode())),
            )
        with patch.object(p.privacy, "named_entity", return_value=False):
            self.first = self.sync(self.a)
        self.assertEqual(self.first["profiles"], 1)
        self.assertEqual(self.first["quarantined"], 0)

    def test_device_without_sources_first_then_source_return(self):
        with patch.object(rec, "review", side_effect=self.fail):
            other = self.sync(self.b)
        self.assertEqual(other["recovery"]["states"], {"source": 1})
        self.assertIn(self.old, p.read(self.b, p.FILE)["removed"])
        with patch.object(rec, "review", side_effect=accept):
            result = self.sync(self.a)
        self.assertEqual(result["recovery"]["restored"], 1)
        self.assertEqual(self.sync(self.b)["head"], result["head"])
        self.assertEqual(p.read(self.b, p.FILE)["cards"][0]["record"], self.new)
        fresh = self.t.f.t.root / "third"
        self.assertEqual(self.sync(fresh)["head"], result["head"])
        self.assertEqual(
            p.read(fresh, rec.FILE)["items"][self.old]["state"], "restored"
        )
        self.assertEqual(
            p.read(fresh, p.FILE)["cards"][0]["choice"], "说明结论并说明不足"
        )
        with patch.object(p.privacy, "named_entity", return_value=False):
            self.assertEqual(self.sync(self.a)["head"], result["head"])
        self.t.send(self.b, [], [p.ref("a")])
        last = self.sync(self.b)
        for home in (fresh, self.a):
            state = self.sync(home)
            self.assertEqual(state["head"], last["head"])
            self.assertEqual(state["recovery"]["withdrawn"], 1)
            self.assertEqual(state["profiles"], 0)

    def test_reviewed_shared_lesson_without_export_is_recovered(self):
        old = dict(
            self.t.lesson, body=["更新前披露风险，核对写入前提"], refs=[p.ref("a")]
        )
        self.t.send(self.a, [old])
        with p.ex.database(self.a, "unified") as db, db:
            db.execute(
                "UPDATE windows_v3 SET shared=1,card=? WHERE id='a'", (p.text_of(old),)
            )
            db.execute("INSERT INTO raw_v4(id,review) VALUES('a',2)")
        with patch.object(p.privacy, "named_entity", return_value=False):
            self.sync(self.a)
        self.t.send(self.a, [])
        with patch.object(rec, "review", side_effect=accept):
            summary = self.sync(self.a)
        self.assertEqual(summary["engineering"], 1)
        for base in (self.a, self.b):
            self.sync(base)
            self.assertEqual(
                p.read(base, p.FILE)["lessons"][0]["text"],
                "更新前说明风险，核对写入前提",
            )
        self.t.send(self.b, [], old["refs"])
        self.sync(self.b)
        self.assertEqual(self.sync(self.a)["engineering"], 0)

    def test_atomic_review_and_rule_change(self):
        with patch.object(rec, "review", side_effect=accept):
            recovery = self.sync(self.a)
        self.assertEqual(recovery["profiles"], 1)
        audit = recovery["recovery"]["regression"]
        self.assertEqual(
            (audit["before"], audit["isolated"], audit["added"], audit["after"]),
            (1, 1, 1, 1),
        )
        with (
            patch.object(rec, "version", return_value="another-policy"),
            patch.object(rec, "review", side_effect=self.fail),
        ):
            check = self.sync(self.a)
        audit = check["recovery"]["regression"]
        self.assertEqual(audit["policy"], "another-poli")
        self.assertEqual(
            (audit["before"], audit["unchanged"], audit["after"]), (1, 1, 1)
        )
        self.assertEqual(check["head"], recovery["head"])

    def test_runtime_down_does_not_stop_another_record(self):
        self.meta["records"][rec.code(self.t.lesson)] = self.t.lesson
        p.write(self.a, p.EXPORT, self.meta)
        with patch.object(rec, "review", side_effect=OSError) as judge:
            first = self.sync(self.a)
            self.assertEqual(self.sync(self.a)["head"], first["head"])
            self.assertEqual(judge.call_count, 1)
        self.assertEqual(first["engineering"], 1)
        self.assertEqual(first["recovery"]["states"], {"retry": 1})
        with (
            patch.object(rec, "version", return_value="fixed"),
            patch.object(rec, "review", side_effect=accept),
        ):
            self.assertEqual(self.sync(self.a)["recovery"]["restored"], 1)

    def test_revoke_while_auditing(self):
        def revoked(base, pairs):
            p.write(base, p.EXPORT, dict(self.meta, dead=self.card["refs"]))
            return accept(base, pairs)

        with patch.object(rec, "review", side_effect=revoked):
            repaired = self.sync(self.a)
        self.assertEqual(repaired["profiles"], 0)
        self.assertEqual(self.sync(self.a)["recovery"]["withdrawn"], 1)
        self.assertFalse(p.read(self.a, p.FILE)["cards"])

    def test_replacement_id_cannot_revive(self):
        with patch.object(rec, "review", side_effect=accept):
            self.sync(self.a)
        self.b.mkdir(parents=True, exist_ok=True)
        self.t.send(self.b, [], [self.new])
        self.sync(self.b)
        with patch.object(rec, "review", side_effect=self.fail):
            self.assertEqual(self.sync(self.a)["profiles"], 0)
        self.assertEqual(
            p.read(self.a, rec.FILE)["items"][self.old]["state"], "withdrawn"
        )

    def test_unknown_retirement_is_never_an_invitation(self):
        p.write(self.a, p.EXPORT, dict(self.meta, dead=[self.old]))
        with patch.object(rec, "review", side_effect=self.fail):
            result = self.sync(self.a)
            self.assertEqual(result["quarantined"], 0)
            self.assertFalse(p.read(self.a, rec.FILE)["items"])
            self.assertFalse(self.sync(self.b)["profiles"])
            self.assertFalse(p.read(self.b, rec.FILE)["items"])

    def test_unreviewed_inactive_or_stale_source_never_trust_a_yes(self):
        for text in (
            "仅向李明披露不足",
            "交给张小明披露缺口",
            "请向收件人披露风险",
            "披露内部缺口",
            "披露缺口给李明",
            "让张小明查看披露风险",
            "披露银行的风险",
            "披露缺口，交给赵明",
        ):
            self.assertIsNone(
                rec.safe_change(dict(self.card, body=["报告缺项", text, ""])), text
            )
        pairs = [(self.card, rec.safe_change(self.card))]
        with patch.object(
            p.privacy,
            "server",
            return_value=nullcontext(lambda args: (dict.fromkeys(args[1], "Y"), {})),
        ):
            self.assertFalse(rec.review(self.a, pairs))
        p.write(self.a, p.EXPORT, dict(self.meta, links={}))
        with patch.object(rec, "review", side_effect=self.fail):
            self.assertEqual(self.sync(self.a)["recovery"]["states"], {"source": 1})

    def test_same_count_wrong_id_is_detected(self):
        bad = rec.safe_change(self.card)
        with (
            patch.object(
                p, "combine", return_value=p.combine(b"", {self.new: bad}, {self.old})
            ),
            self.assertRaises(ValueError),
        ):
            self.sync(self.a)
        self.assertEqual(p.read(self.a, p.FILE)["head"], self.first["head"])
