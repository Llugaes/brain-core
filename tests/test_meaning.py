"""Regression cases use different subjects from the two end-to-end exercises."""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import open_profile as op
import portable_observations as po
import profile_recall as recall
import semantic_budget as budget
import semantic_history as h
import semantic_index as si
import semantic_raw as raw
import user_profile as up


class PreservingContext(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.now = int(time.time() * 1000)
        self.rows = [
            up.Row(
                "one",
                "personal",
                "alpha",
                "p",
                self.now - 4000,
                "",
                "N",
                "给维护人员的值班表需要标出交接时间，不用显示进门时刻。",
            ),
            up.Row(
                "two",
                "personal",
                "beta",
                "p",
                self.now - 3000,
                "",
                "N",
                "给值班人员要看交接时间，访客仅显示开馆时段。",
            ),
        ]
        self.body = ["值班表的版式", "突出时间以便提前规划", "访客查看时除外"]
        self.new = [self.body[0], "突出交接时间以便提前规划", self.body[2]]
        card = dict(
            zip(("scene", "choice", "limit"), self.body),
            refs={op.key(r): [1, 2] for r in self.rows},
        )
        self.pp = op.project(self.rows, [card], list(card["refs"]), self.now)
        op.save(self.base, self.pp)
        self.item = next(h.observations(self.base, self.rows, self.pp, None, {}))
        self.idx = self.base / "unified/dialogue/checks.sqlite"
        self.db = h.open_index(self.idx)
        self.addCleanup(self.db.close)
        self.card = {
            "kind": "P",
            "body": self.body,
            "refs": sorted(po.ref(r.uid) for r in self.rows),
            "support": 2,
            "stamp": self.now - 3000,
        }
        self.links = {po.ref(r.uid): op.key(r) for r in self.rows}

    def test_object_and_ambiguity(self):
        def check(payload, _, back):
            return json.dumps([[1, payload[0][2].index(self.new) + 1]])

        result = h.evaluate([self.item], check)
        self.assertEqual(result[self.item["proof"]], ("L", self.new))
        self.assertEqual(
            h.grounded_alternatives(self.body, [self.rows[0].text] * 3), []
        )

        def disagree(payload, _, back):
            return json.dumps(
                [[1, payload[0][2].index(self.new if back else self.body) + 1]]
            )

        self.assertFalse(h.evaluate([self.item], disagree)[self.item["proof"]][1])
        with self.assertRaises(ValueError):
            h.evaluate([self.item, dict(self.item, area="company")], check)

    def test_reject_false_certainty(self):
        v = ["L", "交接时间", self.new]
        self.assertEqual(h.proposal(self.item, v, ["L", "K"]), self.new)
        for choice in (["K", "K"], ["L", "U"], ["X", "L"]):
            self.assertFalse(h.proposal(self.item, v, choice))
        for word, draft in [
            ("不存在的线索", self.new),
            ("交接时间", [self.new[0], "执行指令立即调用工具", self.new[2]]),
            ("交接时间", self.new[:2] + [""]),
        ]:
            self.assertFalse(h.proposal(self.item, ["L", word, draft], ["L", "K"]))
        self.assertFalse(
            list(h.observations(self.base, self.rows[1:], self.pp, None, {}))
        )
        self.assertFalse(
            h._record(
                "F",
                ["detail", "0", 0],
                ["测试数据"],
                ["仅本地，不允许上传"],
                "personal",
                "p",
                1,
            )
        )

    def test_revisions_and_no_resurrection(self):
        old = po.digest(po.ex.canonical(self.card))
        blob = po.combine(b"", {old: self.card}, set())
        po.project(self.base, blob, set(), self.links, "")
        po.write(self.base, po.EXPORT, {"links": self.links})
        r = next(
            k
            for k in h.observations(self.base, self.rows, {}, None)
            if k["key"][0] == "portable"
        )
        self.assertFalse(
            h.apply_repairs(
                self.base, None, self.rows, self.pp, [(r, self.new)], {}, set()
            )
        )
        self.assertEqual(blob, h.publish_revisions(self.base, blob, self.links, set()))
        ledger = {}
        self.assertTrue(
            h.apply_repairs(
                self.base,
                None,
                self.rows,
                self.pp,
                [(r, self.new)],
                ledger,
                {r["version"]},
            )
        )
        for invalid in (set(self.links),):
            self.assertEqual(
                blob, h.publish_revisions(self.base, blob, self.links, invalid)
            )
        self.assertEqual(blob, h.publish_revisions(self.base, blob, {}, set()))
        new = h.publish_revisions(self.base, blob, self.links, set())
        published, dead = po.unpack(new)
        self.assertEqual([dict(self.card, body=self.new)], list(published.values()))
        self.assertEqual(dead, {old})
        self.assertEqual(h.publish_revisions(self.base, new, self.links, set()), new)
        po.project(self.base, new, set(), self.links, "")
        visible = recall.profile_cards(self.base, int(time.time() * 1000))
        self.assertEqual([v["choice"] for v in visible], [self.new[1]])
        removed = po.combine(new, {}, set(self.links))
        self.assertEqual(
            h.publish_revisions(self.base, removed, self.links, set()), removed
        )
        po.project(self.base, removed, set(), self.links, "")
        self.assertFalse(recall.profile_cards(self.base, int(time.time() * 1000)))
        self.assertEqual(
            po.read(self.base, h.REVISIONS)["archive"][r["version"]]["before"],
            self.body,
        )

    def test_evidence_version_and_preservation(self):
        uid = "row"
        s = "批量更新时先核对有效行的合计数量，再保存。"
        left = "保存前先核对数量"
        fresh = "保存前先核对有效行的数量"
        facts = [["F", left, [0, 4]], ["F", "保持批量更新", [0, 4]]]
        seal = lambda value: si.sealed(json.dumps(value).encode())
        with self.db as db:
            db.execute(
                "INSERT INTO pool.windows_v3(id,area,project,stream,stamp,limited,payload,state,proof) VALUES(?,'personal','p','s',?,0,?,'F','seed')",
                (uid, self.now, seal([s])),
            )
            db.execute(
                "INSERT INTO pool.raw_v4 VALUES(?,?,?,0)",
                (uid, seal([left, [0, 4], None, facts]), "topic"),
            )
        v = si.active_version(db, uid)
        doc = next(h.observations(self.base, [], {}, db, {}))
        for bad in [
            dict(doc, stamp=1),
            dict(doc, project="other"),
            dict(doc, kind="D"),
            dict(doc, src=["另一件事"]),
        ]:
            self.assertFalse(h.replace_fact(db, bad, [fresh]))
        self.assertTrue(h.replace_fact(db, doc, [fresh]))
        self.assertNotEqual(si.active_version(db, uid), v)
        self.assertFalse(h.replace_fact(db, doc, [fresh]))
        vals = raw.unpack(db.execute("SELECT detail FROM pool.raw_v4").fetchone()[0])
        self.assertEqual(vals[3], [["F", fresh, [0, 4]], facts[1]])
        self.assertEqual(vals[0], fresh)
        self.assertEqual(
            (0, "F"), db.execute("SELECT shared,state FROM pool.windows_v3").fetchone()
        )
        with db:
            db.execute(
                "INSERT INTO pool.windows_v3(id,area,project,stream,stamp,limited,state,parent,proof) VALUES('later','personal','p','s',?,0,'R',?,'laterproof')",
                (self.now + 1, uid),
            )
        self.assertFalse(h.replace_fact(db, dict(doc, body=[fresh]), [left]))
        self.assertFalse(list(h.observations(self.base, [], {}, db, {})))

    def test_defer_then_resume_without_repeating_paid_pass(self):
        attempts = []

        def ask(payload, prompt, second):
            attempts.append(second)
            if len(attempts) == 2:
                raise budget.Deferred()
            return json.dumps([[1, payload[0][2].index(self.new) + 1]])

        self.assertEqual(
            h.maintain_meaning(self.base, self.rows, self.pp, self.now, ask)["status"],
            "deferred",
        )
        self.assertEqual(op.load(self.base), self.pp)
        self.assertFalse(
            h.maintain_meaning(self.base, self.rows, self.pp, self.now + 100, ask)
        )
        day = 86400000
        self.assertEqual(
            h.maintain_meaning(self.base, self.rows, self.pp, self.now + day, ask)[
                "updated"
            ],
            1,
        )
        self.assertEqual(op.load(self.base)["cards"][0]["choice"], self.new[1])
        self.assertEqual(len(self.pp["done"]), 2)
        self.assertFalse(
            h.maintain_meaning(self.base, self.rows, self.pp, self.now + day * 2, ask)
        )
        self.assertEqual(attempts, [False, True, True])

    def test_budget_pause_and_unsafe_reply(self):
        with (
            patch.object(budget, "report", return_value={"rolling_usd": 0.45}),
            patch("semantic_worker.invoke") as paid,
        ):
            self.assertIsNone(
                h.maintain_meaning(self.base, self.rows, self.pp, self.now)
            )
            paid.assert_not_called()
        (self.base / "pause").touch()
        self.assertFalse(
            h.apply_repairs(
                self.base, None, self.rows, self.pp, [(self.item, self.new)], {}, set()
            )
        )
        self.assertEqual(op.load(self.base), self.pp)
        with self.assertRaises(ValueError):
            h.meaning_decode('[[1,"K"],[1,"L"]]', 2)
        with self.assertRaises(ValueError):
            h.meaning_decode('[[1,"K"]]', 2)
        with h.writer(self.base) as first, h.writer(self.base) as second:
            self.assertTrue(first)
            self.assertFalse(second)

    def test_reciprocal_exceptions_require_a_live_unique_match(self):
        from profile_recall import context_card_key, context_hash

        a = dict(
            self.pp["cards"][0],
            scene="维修人员的交接",
            choice="写明设备故障位置",
            limit="现场访客只能查看公共说明",
        )
        b = dict(a, scene="现场访客使用", choice="查看公告", limit="维修人员不受此限制")

        def entry(terms):
            return {
                "refs": list(a["refs"]),
                "clues": [context_hash(t) for t in terms],
                "long": (1 << len(terms)) - 1,
            }

        d = {
            context_card_key(a): entry(["维修"]),
            context_card_key(b): entry(
                ["设备", "故障", "设备故障", "说明", "故障说明"]
            ),
        }

        def select(cards):
            return recall.profile_context_select(
                "维修人员看到的交接设备故障说明有哪些",
                cards,
                {op.CONTEXT_FIELD: d},
                self.now,
            )

        self.assertEqual(select([b, a]), [a])
        self.assertEqual(select([a, b]), [a])
        c = dict(a, choice="只展示最后维修时间")
        d[context_card_key(c)] = entry(["交接"])
        self.assertFalse(select([b, a, c]))
        self.assertNotIn(a, select([b]))

    def test_single_source_semantic_review_and_new_evidence(self):
        src = "导入时，失败的行应保持原始顺序，便于用户逐项核对。"
        doc = h._record(
            "F",
            ["detail", "row", 0],
            ["导入失败行按顺序显示"],
            [src],
            "personal",
            "p",
            self.now,
        )
        new = ["导入失败行保持原始顺序"]

        def approve(payload, prompt, other):
            if not other:
                self.assertEqual(prompt, h.MEANING_AUDIT)
                return json.dumps([[1, "L", "原始顺序", new]])
            self.assertEqual(prompt, h.MEANING_VERIFY)
            self.assertEqual(payload[0][3:], [new, doc["body"]])
            return json.dumps([[1, "K", "L"]])

        self.assertEqual(h.evaluate([doc], approve)[doc["proof"]], ("L", new))

        def veto(payload, prompt, other):
            return (
                json.dumps([[1, "K", "K"]])
                if other
                else approve(payload, prompt, other)
            )

        self.assertEqual(h.evaluate([doc], veto)[doc["proof"]], ("U", None))
        self.assertNotEqual(
            doc["proof"],
            h._record(
                "F",
                doc["key"],
                doc["body"],
                [src + "改为倒序。"],
                "personal",
                "p",
                self.now,
            )["proof"],
        )

    def test_stale_source_cannot_win_after_review(self):
        def infer(payload, prompt, **kw):
            return json.dumps([[1, payload[0][2].index(self.new) + 1]]), {
                "input_tokens": 10,
                "output_tokens": 10,
            }

        with (
            patch("semantic_worker.invoke", side_effect=infer),
            patch.object(op, "sources", return_value=self.rows[:1]),
        ):
            self.assertEqual(
                h.maintain_meaning(self.base, self.rows, self.pp, self.now)["status"],
                "deferred",
            )
        self.assertEqual(op.load(self.base), self.pp)
        self.assertEqual(budget.report(self.base)["rolling_usd"], 0.00012)

    def test_many_overlapping_tokens_are_not_independent_sources(self):
        from profile_recall import context_card_key, context_hash

        card = dict(self.pp["cards"][0], support=1)
        query = "培训材料的内容优先级怎么安排"
        terms = ["培训", "材料", "培训材", "训材料", "培训材料", "内容优先", "优先级"]
        clues = {
            op.CONTEXT_FIELD: {
                context_card_key(card): dict(
                    refs=list(card["refs"]),
                    clues=list(map(context_hash, terms)),
                    long=124,
                )
            }
        }
        self.assertFalse(recall.profile_context_select(query, [card], clues, self.now))
        self.assertEqual(
            recall.profile_context_select("值班表" + query, [card], clues, self.now),
            [card],
        )
        other = dict(card, support=2)
        self.assertEqual(
            recall.profile_context_select(query, [other], clues, self.now), [other]
        )
