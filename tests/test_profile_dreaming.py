"""Regression checks for personal profile revision and late replicas."""

import json
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import open_profile as op
import portable_observations as po
import profile_dreaming as dr
import profile_recall as pr
import semantic_history as sh
import user_profile as up


def accept(req):
    return dict.fromkeys(req[1], "Y"), 0


class Revisions(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.now = int(time.time() * 1000)
        self.a = up.Row(
            "one",
            "desktop",
            "dialogue",
            "p",
            self.now - 30000,
            "",
            "N",
            "我自己阅读时先给结论，每月安排一次回顾。",
        )
        self.b = up.Row(
            "two",
            "desktop",
            "dialogue",
            "p",
            self.now - 20000,
            "",
            "N",
            "我自己阅读时依然先给结论，以后不用每月回顾。",
        )
        self.rows = [self.a, self.b]
        self.first = {
            "scene": "自用阅读提纲编排",
            "choice": "先给出最后结论再解释理由",
            "limit": "每月安排一次回顾",
            "support": 1,
            "stamp": self.a.stamp,
            "refs": {op.key(self.a): "先给结论"},
        }
        self.other = dict(
            self.first,
            scene="公开推介书目",
            choice="先说明背景并保留结局悬念",
            limit="仅对外介绍时",
        )
        self.old = dr.key(self.first)
        self.revised = [self.first["scene"], self.first["choice"], ""]
        self.cause = op.key(self.b)
        self.proof = po.ref(self.a.uid)
        self.ev = dr.evidence_map(self.rows)
        self.data = op.project(self.rows, [self.first, self.other], self.ev, self.now)
        self.data.update(status="ready", attempt=self.now - 1000)
        op.save(self.root, self.data)
        self.state = dr.read_state(self.root)

    def publish_two(self):
        versions = [dr.record(c, [self.proof]) for c in (self.first, self.other)]
        self.records = {po.digest(po.ex.canonical(r)): r for r in versions}
        self.old_id, self.other_id = self.records
        self.links = {self.proof: op.key(self.a)}
        po.write(self.root, po.EXPORT, {"records": self.records, "links": self.links})
        self.blob = po.combine(b"", self.records, set())
        po.project(self.root, self.blob, set(), self.links, "")

    def amend(self, check=accept):
        return dr.commit_cycle(
            self.root,
            self.state,
            [self.first, self.other],
            self.rows,
            [self.old, dr.key(self.other)],
            self.ev,
            [],
            [],
            [[self.old, self.cause, self.revised]],
            self.now,
            check=check,
        )

    def test_exact_version_survives_old_replay_without_removing_sibling(self):
        self.publish_two()
        self.assertEqual(self.amend()["updated"], 1)
        self.assertEqual(len(op.load(self.root)["cards"]), 2)
        blob = dr.publish(self.root, self.blob, self.links, set())
        live, dead = po.unpack(blob)
        self.assertEqual(dead, {self.old_id})
        self.assertEqual(live[self.other_id], self.records[self.other_id])
        self.assertIn(self.revised, [v["body"] for v in live.values()])
        stale = po.reconcile(blob, self.records, set(), set())[0]
        self.assertEqual(stale, blob)
        self.assertEqual(dr.publish(self.root, blob, self.links, set()), blob)
        for home in (self.root, self.root / "offline", self.root / "fresh"):
            home.mkdir(exist_ok=True)
            if home.name == "offline":
                op.save(home, self.data)
            po.project(home, stale, set(), self.links, "")
            now = int(time.time() * 1000)
            cards = pr.profile_cards(home, now)
            self.assertEqual(
                {tuple(dr.pack(c)) for c in cards},
                {tuple(self.revised), tuple(dr.pack(self.other))},
            )
            self.assertNotIn(self.old, [dr.key(c) for c in cards])
            withdrawn = po.combine(blob, {}, set(live) - {self.other_id})
            po.project(home, withdrawn, set(), self.links, "")
            self.assertNotIn(
                self.old,
                [dr.key(c) for c in pr.profile_cards(home, int(time.time() * 1000))],
            )
        self.assertTrue(dr.read_state(self.root)["archive"])

    def test_prior_wording_needs_fresh_evidence_and_never_clears_tombstone(self):
        self.publish_two()
        earlier = dict(self.records[self.old_id], body=self.revised)
        expired = po.digest(po.ex.canonical(earlier))
        self.blob = po.combine(self.blob, {}, {expired})
        later = po.ref(self.b.uid)
        self.links[later] = self.cause
        approved = dr.record(dict(self.other, stamp=self.b.stamp), [later])
        records = {**self.records, po.digest(po.ex.canonical(approved)): approved}
        po.write(self.root, po.EXPORT, {"records": records, "links": self.links})
        po.project(self.root, self.blob, set(), self.links, "")
        self.assertEqual(self.amend()["updated"], 1)
        data = dr.publish(self.root, self.blob, self.links, set())
        live, dead = po.unpack(data)
        self.assertEqual(dead, {expired, self.old_id})
        new = next(x for x in live.values() if x["body"] == self.revised)
        self.assertEqual(new["refs"], sorted([later, self.proof]))
        self.assertEqual(new["stamp"], self.b.stamp)
        self.assertEqual(
            dr.publish(self.root, self.blob, self.links, {later}), self.blob
        )
        self.assertEqual(po.reconcile(data, self.records, set(), set())[0], data)

    def test_same_evidence_not_same_choice_and_no_revived_raw_audit(self):
        self.publish_two()
        self.amend()
        docs = list(sh.observations(self.root, self.rows, self.data, None))
        self.assertFalse(any(r["body"] == dr.pack(self.first) for r in docs))
        self.assertTrue(any(r["body"] == dr.pack(self.other) for r in docs))

    def test_deny_and_outdated_change(self):
        self.publish_two()

        def deny(req):
            return dict.fromkeys(req[1], "N"), 0

        self.assertEqual(self.amend(deny)["updated"], 0)
        self.assertEqual(dr.publish(self.root, self.blob, self.links, set()), self.blob)
        self.assertFalse(self.state["local"])
        self.assertEqual(
            dr.compile_edits(
                {self.old: self.first},
                [],
                [],
                [[self.old, op.key(self.a), []]],
                self.ev,
            )[0],
            {},
        )

    def test_unrelated_speaker_and_single_unverified_rewrite_blocked(self):
        self.b.stream = "another"
        self.cause = op.key(self.b)
        self.assertEqual(self.amend()["updated"], 0)
        with self.assertRaises(ValueError):
            dr.compile_edits(
                {self.old: self.first},
                [],
                [],
                [
                    [
                        self.old,
                        op.key(
                            up.Row(
                                "two",
                                "desktop",
                                "dialogue",
                                "p",
                                self.b.stamp,
                                "",
                                "N",
                                self.b.text,
                            )
                        ),
                        [self.first["scene"], "结论先给", ""],
                    ]
                ],
                self.ev,
            )

    def test_context_limit_and_transitivity_do_not_disappear(self):
        x = dict(
            self.first, choice="阅读梗概希望结局放在前面", stamp=self.a.stamp - 100
        )
        y = dict(
            self.first, choice="阅读时希望开头就说明结果", stamp=self.a.stamp - 200
        )
        z = dict(self.first, limit="为他人推荐时才适用")
        m = {dr.key(c): c for c in (self.first, x, y, z)}
        a, b, c, d = m
        edits, _ = dr.compile_edits(m, [(a, b), (b, c), (c, d)], [], [], {})
        self.assertEqual(len(edits), 1)
        self.assertIn(b, edits)
        self.assertFalse(dr.compile_edits(m, [(a, d)], [], [], {})[0])
        self.assertFalse(dr.compile_edits(m, [(a, b)], [(a, b)], [], {})[0])
        self.assertEqual(
            dr.compile_edits(
                m, [], [], [[a, self.cause, []], [a, self.cause, self.revised]], self.ev
            )[1],
            {a},
        )

    def test_same_quote_wrong_row_rejected_without_advancing(self):
        def bad(*a, **k):
            return [[1, 1, "从来没说过", "", ""]]

        with self.assertRaises(ValueError):
            list(
                dr.follow_batch(
                    self.root,
                    {self.old: self.first},
                    self.ev,
                    [(self.old, [self.cause])],
                    bad,
                )
            )

        def broken(*a, **k):
            raise ValueError("failed")

        with self.assertRaises(ValueError):
            dr.nightly(self.root, self.rows, self.data, self.now, call=broken)
        state = dr.read_state(self.root)
        self.assertEqual(
            (state["processed"], state["seen"], state["failures"]), ([], [], 1)
        )
        self.assertGreater(state["retry"], self.now)
        self.assertNotIn("night", state)

    def test_automatic_daily_cycle_without_change_keywords(self):
        self.publish_two()
        calls = []

        def run(base, purpose, prompt, items, **kw):
            calls.append(purpose)
            if purpose == "dream-chronology":
                index = next(x[0] for x in items[0][1] if x[2] == self.first["scene"])
                return [[index, 1, "不用每月回顾", 2, self.first["limit"]]]
            if purpose == "dream-update":
                return [[1, 1, 2, self.first["limit"]]]
            if purpose == "dream-transition":
                return [[1, "不用每月回顾", 2, self.first["limit"]]]
            if purpose == "dream-final":
                return [1]
            return []

        dr.nightly(self.root, self.rows, self.data, self.now, call=run, check=accept)
        self.assertIn("dream-final", calls)
        self.assertIn("dream-group", calls)
        self.assertEqual(dr.read_state(self.root)["last"]["updated"], 1)
        calls.clear()
        dr.nightly(self.root, self.rows, self.data, self.now, call=run, check=accept)
        self.assertFalse(calls)
        dr.nightly(
            self.root, self.rows, self.data, self.now + dr.DAY, call=run, check=accept
        )
        self.assertEqual(calls, ["dream-group"])
        self.assertFalse((self.root / dr.STATE).read_bytes().find("回顾".encode()) >= 0)

    def test_drain_multiple_areas_after_recent_success(self):
        other = up.Row(
            "z",
            "company",
            "third",
            "p",
            self.now - 1,
            "",
            "N",
            "给第三方提供的文档要保留原名。",
        )
        rowlist = self.rows + [other]
        calls = []

        def invoke(items, *a, **kw):
            calls.append(len(items))
            return json.dumps([len(items)]), {"input_tokens": 40, "output_tokens": 2}

        prev = {
            "attempt": self.now - 50,
            "done": [op.key(self.a)],
            "last_area": "desktop",
        }
        with patch("semantic_budget.charged", side_effect=lambda *a: a[-1]()[0:]):
            data = op.update(self.root, rowlist, prev, self.now, invoke, drain=True)
            self.assertEqual(data["last_area"], "company")
            data = op.update(self.root, rowlist, data, self.now + 1, invoke, drain=True)
        self.assertEqual((data["pending"], calls), (0, [1, 2]))

    def test_later_revisions_and_retraction_do_not_resurrect_old_local_version(self):
        self.publish_two()
        self.amend()
        first = dr.publish(self.root, self.blob, self.links, set())
        po.project(self.root, first, set(), self.links, "")
        live, _dead = po.unpack(first)
        other = set(live) - {self.other_id}
        self.assertEqual(len(other), 1)
        without = po.combine(first, {}, other)
        po.project(self.root, without, set(), self.links, "")
        cards = pr.profile_cards(self.root, int(time.time() * 1000))
        self.assertEqual([dr.key(c) for c in cards], [dr.key(self.other)])
        self.assertEqual(len(dr.read_state(self.root)["archive"]), 1)
        self.assertEqual(1, len(self.state["revisions"]))

    def test_two_decisions_do_not_rewrite_each_other(self):
        old = ["报表交付", "每周交付并保留异常明细", "固定一页，费用单列"]
        first = [old[0], "交付并保留异常明细", old[2]]
        second = [old[0], old[1], "费用单列"]
        self.assertEqual(
            dr.compose_versions(old, [("x", first), ("y", second)]),
            [old[0], first[1], second[2]],
        )
        self.assertIsNone(dr.compose_versions(old, [("x", first), ("y", [])]))

    def test_scoped_correction_cannot_retire_a_global_preference(self):
        self.publish_two()
        temp = up.Row("tmp", "desktop", self.a.stream, "p", self.now - 10,
                      "", "U", "仅限这个项目，不再按月回顾，删除这项安排。")
        rows = [self.a, temp]
        done = [op.key(r) for r in rows]
        calls = []

        def record(base, purpose, prompt, items, **kwargs):
            calls.append(purpose)
            self.assertNotIn(temp.text, str(items))
            return []

        dr.nightly(self.root, rows, {"done": done}, self.now, call=record, check=accept)
        state = dr.read_state(self.root)
        self.assertEqual(set(state["processed"]), set(done))
        self.assertFalse(state["revisions"])
        self.assertNotIn("dream-chronology", calls)
        calls.clear()
        dr.nightly(self.root, rows, {"done": done}, self.now + 1, call=record, check=accept)
        self.assertFalse(calls)

    def test_scoped_context_is_not_copied_to_later_preferences(self):
        temp = up.Row("tmp", "desktop", self.a.stream, "p", self.a.stamp + 2,
                      "", "U", "本次临时把背景放到结论前面。")
        self.assertEqual(dr.with_context([self.a, temp, self.b], [self.b]), self.rows)
        self.assertEqual(dr.with_context([self.a, temp], [temp])[-1], temp)

    def test_context_only_for_same_source_without_double_counting(self):
        other = up.Row(
            "other",
            "company",
            self.a.stream,
            "p",
            self.a.stamp + 1,
            "",
            "U",
            "另一来源的正文",
        )
        self.assertEqual(dr.with_context([self.a, other, self.b], [self.b]), self.rows)
        self.assertEqual(dr.with_context([self.a, other, self.b], [self.a]), [self.a])

    def test_private_pause_does_not_run_or_leak(self):
        (self.root / "pause").touch()
        self.assertFalse(dr.enabled(self.root))
        self.assertIsNone(
            dr.nightly(
                self.root,
                self.rows,
                self.data,
                self.now,
                call=lambda *a, **k: self.fail("called provider"),
            )
        )
        self.assertFalse((self.root / dr.STATE).exists())

    def test_real_change_pair_without_initial_revision_requires_evidence(self):
        later = dict(
            self.first,
            choice="现在只看结论并附阅读提示",
            refs={self.cause: "先给结论"},
            stamp=self.b.stamp,
        )
        m = {self.old: self.first, dr.key(later): later}
        flags = [list(m)]

        def call(*args, **kw):
            self.assertEqual(args[1], "dream-transition")
            return [[1, "不用每月回顾", 2, self.first["limit"]]]

        checks = list(dr.transitions(self.root, m, self.ev, [], flags, call))
        self.assertEqual(checks, [[self.old, self.cause, self.revised]])
        # One proposal cannot change a boundary without its independent check.
        self.assertEqual(list(dr.adjudicate(m, [], checks, flags)), [])
        primary = [[self.old, self.cause, self.revised]]
        self.assertEqual(list(dr.adjudicate(m, primary, checks, flags)), primary)
        proof = []

        def replace(base, purpose, prompt, items, **kw):
            self.assertEqual(purpose, "dream-replace")
            proof.extend(items)
            return [1]

        self.assertEqual(
            dr.replacements(self.root, m, self.ev, flags, replace),
            [[self.old, self.cause, []]],
        )
        self.assertEqual(proof[0][1], [self.a.text])
        self.assertEqual(proof[0][3], self.b.text)
        self.assertEqual(
            list(
                dr.transitions(
                    self.root,
                    m,
                    self.ev,
                    [],
                    flags,
                    lambda *a, **k: [[1, "未提供过的证据", 0, ""]],
                )
            ),
            [],
        )

    def test_full_vote_can_locate_successor_without_group_but_needs_review(self):
        later = dict(self.first, choice="改为依照主题先给阅读提示",
                     refs={self.cause: "先给结论"}, stamp=self.b.stamp)
        m = {self.old: self.first, dr.key(later): later}
        votes = [[self.old, self.cause, []]]
        pairs = dr.revision_pairs(self.root, m, self.ev, votes, set())
        self.assertEqual(len(pairs), 1)
        self.assertEqual(set(pairs[0]), set(m))
        self.assertFalse(dr.replacements(self.root, m, self.ev, pairs, lambda *a, **k: []))
        self.assertFalse(dr.revision_pairs(self.root, m, self.ev, votes, {dr.fingerprint(pairs[0])}))
        self.assertFalse(dr.revision_pairs(self.root, m, self.ev,
                                          [[self.old, self.cause, self.revised]], set()))
        self.b.stream = "another"
        self.assertFalse(dr.revision_pairs(self.root, m, dr.evidence_map(self.rows),
                                           votes, set()))

    def test_prime_does_not_change_next_request(self):
        import profile_review
        import profile_semantic

        seen = []
        def local(req, *, prime=False):
            seen.append((req[0], prime))
            return {"A": "Y"}, {}

        profile_review.prime_reviewer(profile_semantic, local)
        profile_semantic.review(local, {0: "用于整理工作内容的排版取舍"})
        self.assertEqual([x[1] for x in seen], [True, False])
        self.assertNotEqual(seen[0][0], seen[1][0])

    def test_scheduler_keeps_report_fresh_only_for_enabled_user(self):
        import brain_maintenance as maint

        with (patch.object(up, "refresh") as refresh, patch.object(op, "tick") as tick,
              patch.object(dr, "enabled", return_value=False) as allowed):
            maint.run("tick-profile", self.root)
            refresh.assert_not_called()
            allowed.return_value = True
            maint.run("tick-profile", self.root)
            refresh.assert_called_once_with(self.root)
            self.assertEqual(tick.call_count, 2)

    def test_same_words_different_sources_do_not_authorize_replacement(self):
        self.b.stream = "another"
        changed = dr.evidence_map(self.rows)
        proposals = [[self.old, op.key(self.b), []]]
        self.assertFalse(
            dr.transition_candidates(
                self.root, {self.old: self.first}, changed, proposals, []
            )
        )
        self.assertEqual(
            list(dr.adjudicate({self.old: self.first}, [], proposals, [])), []
        )

    def test_weekly_summary_reports_only_numbers_and_night(self):
        self.publish_two()
        self.amend()
        import desktop_experience as desk
        desk.enable_user(self.root)
        view = dr.weekly_summary(self.root, self.now)
        self.assertEqual(view["revisions"], 1)
        self.assertEqual(view["review_pending"], 0)
        self.assertTrue(view["enabled"])
        self.assertNotIn(self.first["choice"], json.dumps(view, ensure_ascii=False))
        self.assertEqual(
            dr.weekly_summary(self.root, self.now + 8 * dr.DAY)["revisions"], 0
        )

    def test_watch_retries_unmodified_file_and_respects_future_timer(self):
        import desktop_experience as desk

        now = self.now // 1000
        started = self.data.copy()
        started.update(retry_at=(now - 1) * 1000)
        op.save(self.root, started)
        self.assertEqual(desk.profile_retry_at(self.root, now, 1), now + 60)
        self.assertEqual(desk.profile_retry_at(self.root, now, 2), now + 120)
        started.update(retry_at=(now + 420) * 1000)
        op.save(self.root, started)
        self.assertEqual(desk.profile_retry_at(self.root, now, 1), now + 420)

    def test_background_only_waits_for_sqlite(self):
        import sqlite3

        import experience_exchange as ex

        for arg, expected in [
            ("tick-sync", 45000),
            ("tick-portable", 45000),
            ("status", 3000),
        ]:
            with (
                patch.object(sys, "argv", ["script", arg]),
                ex.database(self.root, ex.POOL) as db,
            ):
                self.assertEqual(
                    db.execute("pragma busy_timeout").fetchone()[0], expected
                )
        conn = sqlite3.connect
        for arg, seconds in [("tick-profile", 45), ("design", 2)]:
            with (
                patch.object(sys, "argv", ["script", arg]),
                patch.object(sqlite3, "connect", wraps=conn) as reader,
            ):
                up.history(self.root)
                self.assertEqual(reader.call_args.kwargs["timeout"], seconds)

    def test_partial_snapshot_preserves_negative_evidence_and_blocks_future_merge(self):
        outside = dict(self.other, limit=self.first["limit"])
        pair = sorted([self.old, dr.key(outside)])
        self.state.update(conflicts=[pair], held=[pair[0]])
        for view in ([self.first], [self.first, outside]):
            result = dr.commit_cycle(
                self.root,
                self.state,
                view,
                self.rows,
                [],
                [],
                [pair],
                [],
                [],
                self.now,
                check=accept,
            )
            self.assertEqual(result["merge"], 0)
            self.assertEqual(self.state["conflicts"], [pair])
            self.assertEqual(self.state["held"], [pair[0]])

    def test_background_uses_snapshot_read_time_after_concurrent_sync(self):
        self.publish_two()
        shared = po.read(self.root, po.FILE)
        shared["checked"] = self.now + 1000
        po.write(self.root, po.FILE, shared)
        self.assertFalse(pr._profile_read(self.root / po.FILE, self.now))
        with (
            patch.object(pr, "profile_cards", wraps=pr.profile_cards) as read_cards,
            patch.object(dr.time, "time", return_value=(self.now + 1001) / 1000),
        ):
            dr.nightly(
                self.root,
                self.rows,
                self.data,
                self.now,
                call=lambda *a, **k: [],
                refresh=lambda b: self.rows,
                check=accept,
            )
            self.assertGreaterEqual(
                read_cards.call_args_list[0].args[1], shared["checked"]
            )


    def test_enrolment_needs_user_policy_and_respects_pause_and_upgrade(self):
        import desktop_experience as desk
        flag = self.root / "local-learning.enabled"
        self.assertFalse(dr.enabled(self.root))
        dr.save(self.root, dr.read_state(self.root))
        self.assertFalse(dr.enabled(self.root))
        flag.write_bytes(b"1")
        self.assertFalse(dr.enabled(self.root))
        desk.enable_user(self.root, first_install=True)
        self.assertTrue(dr.enabled(self.root))
        flag.write_bytes(b"0")
        self.assertFalse(dr.enabled(self.root))
        flag.write_bytes(b"1")
        for name in ("pause", "core-updating"):
            (self.root / name).touch()
            self.assertFalse(dr.enabled(self.root))
            with patch.object(op,"sources",side_effect=AssertionError("read after pause")):
                self.assertIsNone(op.tick(self.root))
            (self.root / name).unlink()

    def test_missing_offline_filter_does_not_block_local_maintenance(self):
        import desktop_experience as desk
        desk.enable_user(self.root, first_install=True)
        (self.root/"local-learning.enabled").write_bytes(b"1")
        with patch.object(op, "sources",return_value=[]), patch.object(
             po, "prepare",side_effect=AssertionError("no export approval")), patch.object(
             dr,"nightly") as run:
            op.tick(self.root)
            run.assert_called_once()

    def test_deferred_is_not_failure_and_does_not_advance(self):
        import semantic_budget as sb
        stub = {"done": [op.key(self.a)]}
        with patch.object(pr, "profile_cards", return_value=[]), patch.object(
            dr,"episodes",side_effect=sb.Deferred()):
            dr.nightly(self.root,[self.a],stub,self.now)
        state = dr.read_state(self.root)
        self.assertEqual(state.get("failures",0),0)
        self.assertFalse(state["processed"])
        self.assertGreater(state["retry"],self.now)
        self.assertEqual(state["last"]["job"],"deferred")

    def test_interrupted_projection_is_repaired_from_canonical_state(self):
        stale=dr.read_state(self.root)
        dr.save(self.root,stale)
        updated=dr.read_state(self.root)
        updated["local"]["new-key"]={"prior":self.old,"body":None,"stamp":self.now}
        po.write(self.root,dr.STATE,updated)
        with patch.object(pr,"profile_cards",return_value=[]):
            dr.nightly(self.root,[],{"done":[]},self.now)
        self.assertIn("new-key",po.read(self.root,dr.VIEW)["local"])

    def test_governance_and_policy_do_not_cross_accounts(self):
        import desktop_experience as desk
        import semantic_budget as budget
        import brain_maintenance as maintenance
        import experience_health as health
        a,b = self.root / "a", self.root / "b"
        for root in (a,b):
            desk.enable_user(root, first_install=True)
            (root / "local-learning.enabled").write_bytes(b"1")
        (a / "cost-policy").write_bytes(b"observe")
        self.assertTrue(budget.tracking_only(a))
        self.assertFalse(budget.tracking_only(b))
        self.assertIsNone(budget.report(a)["limit_usd"])
        self.assertEqual(budget.report(b)["limit_usd"],budget.LIMIT/1e6)
        self.assertEqual(maintenance.run("sync", b)["sync"], "unbound")
        changed = dr.read_state(a)
        changed.update(failures=3)
        dr.save(a,changed)
        self.assertEqual(health.observe(a,self.now//1000)[0]["dreaming"],"failed")
        self.assertNotIn("dreaming",health.observe(b,self.now//1000)[0])
        self.assertEqual(maintenance.run("review",b)["failed"],0)
        self.assertEqual(maintenance.run("review",a)["failed"],3)
        (b/"pause").touch()
        for action in ("learn","dream","review","sync","consolidate","recover"):
            self.assertEqual(maintenance.run(action,b),{"enabled":False})

    def test_deferral_reuses_exact_approved_input_only(self):
        import desktop_experience as desk
        import semantic_budget as sb
        desk.enable_user(self.root)
        calls = []
        def run(base, purpose, prompt, payload, **kwargs):
            calls.append(payload)
            return [len(calls)]
        for text in ("a", "a", "b"):
            call = dr.checkpointed(self.root,run,self.now)
            self.assertEqual(call(self.root,"dream-group","g",[text]), [len(calls)])
        self.assertEqual(calls,[["a"],["b"]])
        self.assertEqual(dr.review_model(self.root,"dream-chronology",True),sb.TERRA)
        self.assertEqual(dr.review_model(self.root,"dream-replace",True),sb.ASTRA)
        (self.root/"pause").touch()
        with self.assertRaises(sb.Deferred):
            call(self.root,"dream-group","g",["a"])
        dr.clear_steps(self.root)
        self.assertFalse((self.root/dr.STEPS).exists())

if __name__ == "__main__":
    unittest.main()
