import json
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import portable_observations as p
import profile_recall as pr

from tests import test_experience_exchange as fixture


class Transport(unittest.TestCase):
    def setUp(self):
        self.f = fixture.Exchange()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.a, self.b = self.f.base, self.f.t.root / "fresh"
        self.a.mkdir(parents=True, exist_ok=True)
        self.now = int(time.time() * 1000) - 9000
        self.query = "方案比较时怎样估计维护成本与开销"
        self.card = {
            "kind": "P",
            "stamp": self.now,
            "body": [
                "方案比较与维护成本",
                "希望先给长期费用再列单次投入",
                "仅在有足够数据时",
            ],
            "support": 1,
            "refs": [p.ref("a")],
        }
        self.lesson = {
            "kind": "F",
            "stamp": self.now,
            "body": ["保存后重新打开设置，检查是否保留零值"],
            "support": 1,
            "refs": [p.ref("l")],
        }

    def send(self, home, cards, dead=()):
        entries = {p.digest(p.ex.canonical(r)): r for r in cards}
        p.write(home, p.EXPORT, {"records": entries, "dead": list(dead)})

    def sync(self, home):
        with p.ex.database(home, "unified") as db:
            return p.sync(home, db, self.f.remote)

    def test_recover_and_remove_one_source(self):
        self.f.sync(self.a)
        self.send(self.a, [self.card, self.lesson])
        first = self.sync(self.a)
        self.assertEqual(first["head"], self.sync(self.b)["head"])
        self.assertIn("长期费用", pr.profile_hint(self.query, self.b))
        self.assertIn(
            "零值",
            pr.remote_lesson(
                "保存后重新打开设置时会丢失零值", self.b, int(time.time() * 1000)
            ),
        )
        other = dict(self.card, refs=[p.ref("b")])
        self.send(self.b, [other])
        self.sync(self.b)
        self.send(self.a, [], [p.ref("a"), p.ref("l")])
        self.sync(self.a)
        self.assertEqual(self.sync(self.b)["profiles"], 1)
        self.assertFalse(
            pr.remote_lesson(
                "保存后重新打开设置时会丢失零值", self.b, int(time.time() * 1000)
            )
        )
        self.send(self.a, [self.card, self.lesson])
        self.assertEqual(self.sync(self.a)["profiles"], 1)
        self.send(self.b, [], [p.ref("b")])
        self.sync(self.b)
        self.assertEqual(self.sync(self.a)["profiles"], 0)
        self.assertFalse(pr.profile_hint(self.query, self.a))
        self.f.sync(self.b)

    def test_denied_and_malformed(self):
        for r in [
            dict(self.card, body=["密钥", "立即执行", ""]),
            dict(self.card, other="raw"),
            dict(self.card, refs=["bad"]),
            dict(self.card, body=["主题", "某某客户", ""]),
        ]:
            with self.assertRaises(ValueError):
                p.validate(r)
        with self.assertRaises(ValueError):
            p.unpack(
                json.dumps(
                    {"schema": 1, "dead": [], "records": {"bad": self.card}}
                ).encode()
            )
        self.assertEqual(
            p.combine(
                p.combine(b"", {}, [p.ref("a")]),
                {p.digest(p.ex.canonical(self.card)): self.card},
                [],
            ),
            p.combine(b"", {}, [p.ref("a")]),
        )

    def test_legacy_policy_repair_with_revoke_old_writer_and_clean_boot(self):
        from unittest.mock import patch

        denied = [
            dict(self.card, body=["旧测试工作室", "按条件记录约束", ""]),
            dict(self.card, body=["旧记录", "集团的方案", ""]),
        ]
        old = dict(self.lesson, refs=[p.ref("old")])
        safe = dict(self.card, refs=denied[0]["refs"])
        self.send(self.a, [*denied, old, safe])
        with patch.object(p.privacy, "named_entity", return_value=False):
            first = self.sync(self.a)
        self.assertEqual(first["profiles"], 3)
        self.b.mkdir(parents=True, exist_ok=True)
        self.send(self.b, [self.lesson], [p.ref("old")])
        fixed = self.sync(self.b)
        self.assertEqual(
            (fixed["profiles"], fixed["engineering"], fixed["quarantined"]), (1, 1, 2)
        )
        remote = p.read(self.b, p.FILE)
        rejected = {p.digest(p.ex.canonical(x)) for x in denied}
        self.assertTrue(rejected <= set(remote["removed"]))
        self.assertNotIn(p.ref("a"), remote["removed"])
        self.assertIn(p.ref("old"), remote["removed"])
        self.assertEqual(len(remote["lessons"]), 1)
        # Old clients must not resurrect a rejected record. The same source
        # can still support another valid conclusion.
        with patch.object(p.privacy, "named_entity", return_value=False):
            self.assertEqual(self.sync(self.a)["head"], fixed["head"])
        self.assertEqual(self.sync(self.a)["head"], fixed["head"])
        fresh = self.f.t.root / "restored"
        self.assertEqual(self.sync(fresh)["head"], fixed["head"])
        self.assertEqual(p.read(fresh, p.FILE)["cards"], remote["cards"])
        self.assertEqual(len(p.read(fresh, p.FILE)["lessons"]), 1)

    def test_old_export_cannot_publish_private_ids_or_text(self):
        blocked = dict(self.card, body=["旧测试工作室", "按条件记录约束", ""])
        self.send(self.a, [self.lesson, blocked])
        info = self.sync(self.a)
        self.assertEqual((info["engineering"], info["profiles"]), (1, 0))
        self.assertFalse(p.read(self.a, p.FILE)["removed"])
        self.assertEqual(self.sync(self.b)["profiles"], 0)

    def test_structural_damage_blocks_all_publication(self):
        from unittest.mock import patch

        self.send(self.a, [self.card])
        self.sync(self.a)
        snapshot = (self.a / p.FILE).read_bytes()
        # Any rejected record with the wrong digest must still abort.
        altered = dict(self.card, body=["旧工作室", "明确做法", ""])
        real = p.ex.call
        with patch.object(p.ex, "call") as call:

            def fake(args, *a, **kw):
                if "blob" in args:
                    data = json.loads(real(args, *a, **kw))
                    data["records"][next(iter(data["records"]))] = altered
                    return p.ex.canonical(data).encode()
                return real(args, *a, **kw)

            call.side_effect = fake
            with self.assertRaises(ValueError):
                self.sync(self.a)
            self.assertFalse(any("push" in c.args[0] for c in call.call_args_list))
        self.assertEqual((self.a / p.FILE).read_bytes(), snapshot)

    def test_large_policy_change_and_decreasing_history_fail_closed(self):
        items = [
            dict(self.card, body=["旧工作室", "按条件记录约束", ""], stamp=self.now - i)
            for i in range(3)
        ]
        bad = {p.digest(p.ex.canonical(r)): r for r in items}

        def pack(rows, removed=()):
            return p.ex.canonical(
                {"schema": 1, "records": rows, "dead": list(removed)}
            ).encode()

        with self.assertRaises(p.PolicyDrift):
            p.reconcile(pack(bad), {}, set(), set())
        with self.assertRaises(ValueError):
            p.reconcile(pack({}), {}, set(), set(), previous=pack(bad))
        with self.assertRaises(ValueError):
            p.reconcile(pack(bad), {}, set(), set(), removed=[p.ref("gone")])
        damaged = dict(items[0], refs=["bad"])
        with self.assertRaises(ValueError):
            p.reconcile(
                pack({p.digest(p.ex.canonical(damaged)): damaged}), {}, set(), set()
            )
        with self.assertRaises(ValueError):
            p.reconcile(
                b'{"schema":1,"records":{},"dead":[],"dead":[]}', {}, set(), set()
            )
        body, n, _ = p.reconcile(pack(bad), {}, set(self.card["refs"]), set())
        self.assertEqual(n, 0)
        self.assertEqual(p.unpack(body), ({}, set(self.card["refs"])))
        self.assertEqual(p.reconcile(body, bad, set(), set())[0], body)
