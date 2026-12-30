import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import open_profile as op
import profile_recall as pr
import user_profile as up


class ProfileUserService(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.now = int(time.time() * 1000)
        self.rows = [
            up.Row(
                "a",
                "personal",
                "book-1",
                "p",
                self.now - 1000,
                "",
                "N",
                "我想给自己看一篇小说书评，先知道故事结局再决定是否继续。",
            ),
            up.Row(
                "b",
                "personal",
                "book-2",
                "p",
                self.now - 2000,
                "",
                "N",
                "读书会选书时，面向本人可以直接说明最后发生了什么，给别人则要保留悬念。",
            ),
        ]
        self.card = {
            "scene": "讨论阅读材料时区分受众",
            "choice": "给本人推荐时先讲结局，面向他人则避免剧透",
            "limit": "仅适用于读物推荐",
            "refs": {op.key(row): [0, 1] for row in self.rows},
            "stamp": self.now - 1000,
            "support": 2,
        }

    def save_cards(self, rows=None):
        data = op.project(
            self.rows if rows is None else rows, [self.card], [], self.now
        )
        op.save(self.base, data)
        return data

    def test_local_reflexive_reader_and_destination_are_distinct(self):
        from observation_policy import named_entity
        data = self.save_cards()
        for prefix in ("给本人看的", "给我自己阅读的", "给自己查阅的"):
            card = dict(self.card, scene=prefix + "室内家具清单", choice="先写尺寸再写颜色", limit="")
            forbidden = [
                dict(card, scene="给张三看的室内家具清单"),
                dict(card, scene="给自己和李四看的室内家具清单"),
                dict(card, scene=prefix + "室内家具清单。给张三查看"),
                dict(card, scene=prefix + "天海商贸有限公司"),
                dict(card, choice="给王小明查看"),
                dict(card, limit="仅供指定人员阅读"),
            ]
            data["cards"] = [card] + forbidden
            op.save(self.base, data)
            self.assertEqual(pr.profile_cards(self.base, self.now), [card])
            self.assertIn("尺寸", pr.profile_hint("给自己看的室内家具清单，怎么安排顺序？",
                                                self.base, self.now))
            self.assertFalse(pr.profile_hint("给来访客人看的室内家具清单，怎么安排顺序？",
                                             self.base, self.now))
            self.assertTrue(named_entity(card["scene"]))
            self.assertFalse(pr.shareable_text(card["scene"]))
            # A historic portable projection lacking record IDs still fails closed.
            remote = self.base / "observations-v1.bin"
            old = dict(checked=self.now, cards=[dict(card, choice="加上可收起的尺寸栏")])
            remote.write_bytes(pr.sealed(json.dumps(old).encode()))
            self.assertEqual(pr.profile_cards(self.base, self.now), [card])
            remote.unlink()

    def test_explicit_limit_covers_nominal_readers_but_not_an_exception(self):
        own = dict(self.card, scene="旅程纪要", limit="仅适用于本人回顾")
        guest = dict(self.card, scene="团员阅读旅程纪要", limit="仅适用于团员纪要")
        general = dict(self.card, scene="旅行相册", limit="本人回看时例外")
        author = dict(self.card, scene="本人撰写的旅行说明", limit="仅适用于印刷版")
        rows = [own, guest, general, author]
        self.assertEqual(pr.reader_compatible("给我自己看的纪要", rows), [own, general, author])
        self.assertEqual(pr.reader_compatible("给团员阅读的纪要", rows), [guest, general, author])
        self.assertEqual(pr.reader_compatible("我来写一份旅行纪要", rows), rows)

    def test_single_reader_has_no_implied_counterpart(self):
        from profile_context import contextual_cards
        from profile_decision import decide
        from profile_semantic import rank, body
        data = self.save_cards()
        own = dict(self.card, scene="本人查看旅行路线清单",
                   choice="先显示里程再标出步行时间", limit="")
        other = dict(self.card, scene="给访客的旅行路线清单",
                     choice="先解释方向再给集合地点", limit="本人自用时先看里程")
        own_query = "给自己复盘看的旅行路线清单，正文开头怎么写？"
        guest_query = "准备一份给外地访客看的旅行路线清单，正文开头怎么写？"
        for banned, ok, q in [(own, other, guest_query), (other, own, own_query)]:
            self.assertFalse(pr.profile_select(q, [banned], self.now))
            self.assertFalse(pr.profile_select("旅行路线清单。\n" + q, [banned], self.now))
            self.assertEqual([ok], pr.profile_select(q, [banned, ok], self.now))
            self.assertFalse(decide(q, [banned], self.now, ranked=True))
            self.assertFalse(contextual_cards(q, [own_query], self.base, self.now, [banned]))
            docs = {body(banned): [1.0], body(ok): [0.8]}
            self.assertEqual(rank([banned, ok], docs, [1.0], self.now, text=q), [ok])
        # A shared topic, first-person author or a comparison is not a recipient conflict.
        for q in ("我来拟旅行路线清单。正文如何写？", "旅行路线清单给出具体的格式。",
                  "能提供更完整的旅行路线清单吗？",
                  "旅行路线清单怎样分别给自己看和给外地访客看？"):
            self.assertEqual(pr.profile_select(q, [own], self.now), [own])
        self.assertEqual(pr.profile_select("我自己准备一份给外地访客看的旅行路线清单", [own], self.now), [])

        # Indirect private cues cannot bring the excluded preference back.
        own = dict(self.card, scene="自用阅读计划清单", choice="先呈现故事结局", limit="")
        evidence = next(iter(data[op.CONTEXT_FIELD].values()))
        data[op.CONTEXT_FIELD] = {pr.context_card_key(own): evidence}
        data["cards"] = [own]
        op.save(self.base, data)
        q = "读书会选书的时候，给其他读者看的小说书评，几个部分怎么安排比较合适？"
        self.assertFalse(pr.profile_context_select(q, [own], data, self.now))
        self.assertFalse(pr.profile_hint(q, self.base, self.now))

    def test_zero_literal_overlap_uses_private_evidence_clues(self):
        data = self.save_cards()
        query = "读书会选书的时候，我想看一篇给自己用的小说书评，几个部分怎么安排比较合适？"

        self.assertFalse(pr.profile_terms(query) & pr.profile_terms(self.card["scene"]))
        self.assertEqual(len(data[op.CONTEXT_FIELD]), 1)
        opaque = json.dumps(data[op.CONTEXT_FIELD], ensure_ascii=False)
        self.assertNotIn("小说", opaque)
        self.assertNotIn("读书会", opaque)
        self.assertTrue(
            all(
                len(token) == 64
                for entry in data[op.CONTEXT_FIELD].values()
                for token in entry["clues"]
            )
        )
        self.assertIn("先讲结局", pr.profile_hint(query, self.base, self.now))

    def test_exact_match_and_weak_match_rules_are_preserved(self):
        data = self.save_cards()
        query = "读书会选书的时候，我想看一篇给自己用的小说书评，几个部分怎么安排比较合适？"
        exact_query = "讨论阅读材料时，面向不同受众如何处理剧透？"

        self.assertEqual(pr.profile_candidates(query, self.base, self.now)[0], data["cards"][0])
        self.assertEqual(pr.profile_candidates(exact_query, self.base, self.now)[0], data["cards"][0])
        self.assertFalse(
            pr.profile_context_select(
                "随便聊聊天气和午饭", data["cards"], data, self.now
            )
        )
        self.assertFalse(
            pr.profile_context_select(
                "帮我看看之前的方案如何安排", data["cards"], data, self.now
            )
        )

    def test_first_batch_does_not_consume_the_day_on_one_project_turn(self):
        from dataclasses import replace
        import desktop_experience as desktop
        desktop.enable_user(self.base, first_install=True)
        (self.base / "local-learning.enabled").write_bytes(b"1")
        now = self.now + 2000
        rows = [self.rows[0]] + [
            replace(self.rows[1],uid=str(i),stream=str(i%3),area="desktop",stamp=self.now+i)
            for i in range(7)
        ]
        groups = []
        def infer(items, prompt, **options):
            groups.append(len(items))
            return json.dumps([len(items)]), {"input_tokens": 8,"output_tokens": 3}
        result = op.update(self.base, rows, {}, now, infer)
        self.assertEqual(groups,[7])
        self.assertEqual(result["pending"],1)
        old = {"done":[op.key(rows[0])],"attempt":now-180000,"status":"pending"}
        self.assertEqual(op.update(self.base,rows,old,now,infer)["pending"],0)
        self.assertEqual(groups,[7,7])
        op.update(self.base,rows,dict(old,status="retry"),now,infer)
        self.assertEqual(groups,[7,7])

    def test_context_contrast_requires_both_audience_and_specific_subject(self):
        text = ["读书会给我自己的书评，应该先讲故事结局。",
                "给我自己选书时我想先知道结局，再看推荐理由，给其他读者避免剧透。"]
        import dataclasses
        rows = [dataclasses.replace(row, text=value) for row, value in zip(self.rows, text)]
        card = dict(self.card, scene="本人挑选或评价读物时",choice="先呈现故事结局，再补充推荐理由和价值判断",
                    limit="面向其他读者时应避免剧透",refs={op.key(row):[0,1] for row in rows})
        op.save(self.base, op.project(rows, [card], [], self.now))
        self.assertIn("结局", pr.profile_hint("现在写两篇读物推荐，一篇给我自己选书，一篇给普通读者。怎么安排？",self.base,self.now))
        self.assertFalse(pr.profile_hint("我想给自己做一份下周的会议议程，几个部分怎么安排比较合适？只说一句话。",self.base,self.now))

    def test_mirrored_audiences_select_the_explicit_role_after_a_topic_match(self):
        # The two audience cards have opposing defaults. Only the second one
        # has strong source clues for the subject, but the user named the first.
        data = self.save_cards()
        general = dict(data["cards"][0], scene="面向普通读者介绍故事时",
                       choice="保留悬念并避免直接揭示结尾", limit="本人自用时反而偏好先看结局")
        own = dict(self.card, scene="替自己筛选故事内容时",
                   choice="先看结局再看推荐理由与优缺点", limit="面对普通读者时需保留悬念")
        entry = next(iter(data[op.CONTEXT_FIELD].values()))
        weak = dict(entry, clues=[pr.context_hash(t) for t in ("读书会","选书","小说")], long=1)
        data[op.CONTEXT_FIELD] = {pr.context_card_key(general):entry, pr.context_card_key(own):weak}
        data["cards"] = [general,own]
        op.save(self.base,data)
        query = "读书会选书的时候，我想看一篇给自己用的小说书评，几个部分怎么安排比较合适？"
        chosen = pr.profile_candidates(query,self.base,self.now)
        self.assertEqual(chosen[0]["choice"],own["choice"])
        self.assertFalse(pr.profile_hint("给自己做下周的会议议程，怎么安排？",self.base,self.now))
        self.assertFalse(pr.profile_hint("不用画像。" + query,self.base,self.now))

    def test_matched_scenes_distinguish_an_explicit_shared_exception(self):
        data = self.save_cards()
        first = dict(data["cards"][0],scene="面向普通读者撰写时",
                     choice="保留悬念不直接揭示结尾",limit="本人自用挑选时例外")
        own = dict(first,scene="替自己做阅读选择时",
                   choice="先呈现故事结局再补充推荐理由和优缺点",limit="仅限本人自用选择")
        evidence = next(iter(data[op.CONTEXT_FIELD].values()))
        data[op.CONTEXT_FIELD] = {pr.context_card_key(card):evidence for card in (first,own)}
        data["cards"] = [first,own]
        op.save(self.base,data)
        q = "读书会选书的时候，我想看一篇给自己用的小说书评，几个部分怎么安排比较合适？"
        self.assertEqual(pr.profile_candidates(q,self.base,self.now)[0]["choice"],own["choice"])
        other = "读书会选书的时候，要写一份面向普通读者的小说书评，如何安排？"
        self.assertEqual(pr.profile_candidates(other,self.base,self.now)[0]["choice"],first["choice"])

    def test_recovered_profile_with_disjoint_short_subject_clues(self):
        data = self.save_cards()
        card = dict(self.card, scene="为自己筛选内容时",
                    choice="先呈现结局，再补推荐理由或优缺点",
                    limit="仅限本人选读或自用材料")
        # Bounded evidence can retain several topic words but just one long
        # phrase. Adjacent bigrams from one phrase are not independent clues.
        terms = ["读书会", "读书", "书会", "小说", "书评", "选书"]
        data["cards"] = [card]
        data[pr.CONTEXT_FIELD] = {
            pr.context_card_key(card): {
                "refs": list(card["refs"]),
                "clues": [pr.context_hash(term) for term in terms],
                "long": 1,
            }
        }
        op.save(self.base, data)
        for q in ("读书会选书的时候，我想看一篇给自己用的小说书评，几个部分怎么安排比较合适？",
                  "我在给自己挑读书会要读的小说，做一张自用的书评卡。正文第一段放什么？"):
            self.assertIn("先呈现结局", pr.profile_hint(q, self.base, self.now))
        for q in ("给普通读者的读书会小说书评如何写？", "给自己做下周会议议程",
                  "给自己写读书会选书，读书会选书", "我想给自己看一篇小说书评",
                  "不参考历史，给自己写读书会的小说书评"):
            self.assertFalse(pr.profile_hint(q, self.base, self.now), q)
        data[pr.CONTEXT_FIELD][pr.context_card_key(card)]["refs"].append("removed")
        op.save(self.base, data)
        self.assertFalse(pr.profile_hint("给自己看读书会的小说书评", self.base, self.now))

    def test_revoked_or_expired_evidence_removes_context_clue(self):
        self.save_cards()
        query = "读书会选书的时候，我想看一篇给自己用的小说书评，几个部分怎么安排比较合适？"
        self.assertIn("先讲结局", pr.profile_hint(query, self.base, self.now))

        withdrawn = op.project([], [self.card], [], self.now + 1)
        op.save(self.base, withdrawn)
        self.assertFalse(pr.profile_hint(query, self.base, self.now + 1))

        old_rows = [
            up.Row(
                row.uid,
                row.area,
                row.project,
                row.stream,
                self.now - 366 * up.DAY,
                row.prev,
                row.state,
                row.text,
            )
            for row in self.rows
        ]
        expired = op.project(old_rows, [self.card], [], self.now)
        op.save(self.base, expired)
        self.assertFalse(pr.profile_hint(query, self.base, self.now))

    def test_bundle_cards_keep_strict_portable_shape_and_legacy_reads(self):
        data = self.save_cards()
        self.assertEqual(
            set(data["cards"][0]),
            {"scene", "choice", "limit", "refs", "stamp", "support"},
        )
        portable_card = {
            "scene": self.card["scene"],
            "choice": self.card["choice"],
            "limit": self.card["limit"],
            "support": 2,
            "stamp": self.now,
            "record": "a" * 64,
        }
        self.assertFalse(
            pr.profile_context_select(
                "读书会选书时如何安排小说书评", [portable_card], {}, self.now
            )
        )
        legacy = {"checked": self.now, "cards": [portable_card]}
        op.save(self.base, legacy)
        self.assertEqual(pr.profile_cards(self.base, self.now), [portable_card])


if __name__ == "__main__":
    unittest.main()
