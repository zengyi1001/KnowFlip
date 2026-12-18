import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pymupdf

from paperflow import Block, Paper, SourceAnchor
from paperflow.application import checked_generate
from paperflow.chapter_context import MAX_BYTES, batches, size
from paperflow.model_study import enrich, guide_for, paper_guide_for, supported_summary
from paperflow.profile import Profile
from paperflow.sample import example
from paperflow.study import Plan, StudyOptions, study
from paperflow.web import app

ALL = StudyOptions(vocabulary=True, summaries=True, flashcards=True)


LEAD = "为什么星系中明亮的旋臂能长期保持舒展？如果旋臂始终由同一批恒星组成，不同半径上的恒星旋转速度不同，旋臂就会越缠越紧。文章从密度波理论出发，把旋臂理解为星系盘中密度较高的区域。恒星和气体可以穿过这些区域，就像车辆穿过拥堵路段。部分气体受到压缩后冷却、坍缩，形成明亮的年轻恒星。这一解释把旋臂的形态与恒星的形成联系起来，也说明为何观察年轻星团有助于辨认旋臂。"


class ModelStudy(unittest.TestCase):
    def test_extra_verified_citations_and_named_metric(self):
        refs = {
            i: SimpleNamespace(text=f"Observation {i} on experimental data.")
            for i in range(5, 10)
        }
        refs[10] = SimpleNamespace(text="Recall@3 is averaged over 42 experiments.")
        guide = {
            "topic": "实验如何衡量检索效果？",
            "claim": "作者使用 Recall@3 评估检索结果的覆盖情况。",
            "sources": list(range(5, 10)),
        }
        _, cited = guide_for(guide, refs)
        self.assertEqual(cited, [*refs.values()])
        self.assertIsNone(
            guide_for({**guide, "claim": guide["claim"] + "新增42个样本。"}, refs)
        )
        self.assertIsNone(guide_for({**guide, "sources": [5, 6, 7, 8, 99]}, refs))
        refs[11] = SimpleNamespace(text="Recall@3 also measured on another dataset.")
        self.assertIsNone(guide_for(guide, refs))

    def test_lead_before_original_abstract_with_separate_evidence(self):
        long_lead = (
            LEAD
            + "为了让读者更容易理解，作者还用道路交通说明图案与物质的区别。拥堵的位置可以相对固定，车辆却在不断移动。用同样的角度理解星系，就不必假设明亮的旋臂始终由同一批恒星组成。"
        )
        self.assertGreater(len(long_lead), 250)

        def send(batch, timeout):
            self.assertLessEqual(size(batch), MAX_BYTES)
            abstract, first, last = batch["paper_guide"]
            self.assertEqual(abstract["title"], "Abstract")
            ids = [s["passages"][0]["id"] for s in (last, first, abstract)]
            return {"paper_guide": {"text": long_lead, "sources": ids}}

        edition, outputs, report = checked_generate(
            example(), options=StudyOptions(summaries=True), study_model=send
        )
        stats = report["models"]["dsh"]
        self.assertEqual(
            (
                stats["paper_guide"],
                stats["chapters"],
                stats["summaries"],
                stats["batches"],
            ),
            ("ready", 2, 0, 1),
        )
        guide = report["study"]["paper_guide"]
        self.assertEqual(guide["ai_summary"], long_lead)
        self.assertEqual(len(guide["summary_ids"]), 3)
        blocks = list(edition.blocks)
        i = next(i for i, b in enumerate(blocks) if b.text == "摘要")
        self.assertEqual(blocks[i - 1].text, long_lead)
        self.assertEqual(blocks[i - 2].text, "全文导读  ·  AI")
        with pymupdf.open(stream=outputs["reading"].data) as doc:
            page = doc[guide["reading_page"] - 1]
            self.assertIn("全文导读", "".join(page.get_text().split()))
            self.assertTrue(page.get_links())

    def test_reject_unverified_paper_guide_without_losing_chapter(self):
        for ids, text in [
            ([10000], LEAD),
            ([10001], LEAD),
            ([10000, 1], LEAD),
            ([10000, 10001], LEAD + "增幅为987%。"),
            ([10000, 10001], "很短的文字。"),
        ]:
            answer = {
                "paper_guide": {"sources": ids, "text": text},
                "chapters": [
                    {
                        "id": 0,
                        "guide": {
                            "topic": "旋臂为什么难以保持舒展？",
                            "claim": "若旋臂由同一群恒星组成，多次旋转后会逐渐缠紧。",
                            "sources": [1],
                        },
                    }
                ],
            }
            _, _, report = checked_generate(
                example(),
                options=StudyOptions(summaries=True),
                study_model=Mock(return_value=answer),
            )
            self.assertNotIn("paper_guide", report["study"])
            self.assertEqual(report["models"]["dsh"]["paper_guide"], "missing")
            self.assertEqual(report["models"]["dsh"]["summaries"], 1)

    def test_recover_only_missing_overview_and_keep_chapters(self):
        send = Mock(
            side_effect=[
                {
                    "chapters": [
                        {
                            "id": 0,
                            "guide": {
                                "topic": "旋臂为什么难以保持舒展？",
                                "claim": "若旋臂由同一群恒星组成，多次旋转后会逐渐缠紧。",
                                "sources": [1],
                            },
                        }
                    ]
                },
                {"paper_guide": {"text": LEAD, "sources": [10000, 10001]}},
            ]
        )
        edition, outputs, report = checked_generate(
            example(), options=ALL, study_model=send
        )
        stats = report["models"]["dsh"]
        self.assertEqual(
            (stats["paper_guide"], stats["summaries"], stats["batches"]),
            ("ready", 1, 2),
        )
        self.assertEqual(
            send.call_args.args[0],
            {
                "retry_guide": True,
                "paper_guide": send.call_args_list[0].args[0]["paper_guide"],
            },
        )
        self.assertEqual(sum(b.text == LEAD for b in edition.blocks), 1)
        with pymupdf.open(stream=outputs["reading"].data) as doc:
            text = "".join("".join(p.get_text().split()) for p in doc)
            self.assertLess(text.index("全文导读"), text.index("摘要"))

    def test_overview_links_exact_definition_without_authorizing_other_numbers(self):
        refs = {
            0: SimpleNamespace(block=0, text="The study considers star clusters."),
            1: SimpleNamespace(block=1, text="The survey measured rotation."),
            2: SimpleNamespace(
                block=2, text="The Observation to Orbit (O2O) survey measured 27 stars."
            ),
        }
        guide = {"text": LEAD + "研究采用了 O2O 数据。", "sources": [0, 1]}

        def check(**changes):
            return paper_guide_for({**guide, **changes}, refs, [0])

        self.assertEqual(check()[1], list(refs.values()))
        for extra in ("共2组。", "共27组。", "也采用了 X2X。"):
            self.assertIsNone(check(text=guide["text"] + extra))
        self.assertIsNone(check(sources=[0]))
        self.assertIsNone(check(sources=[1]))
        refs[3] = SimpleNamespace(
            block=3, text="Observation to Orbit (O2O) is also used here."
        )
        self.assertIsNotNone(check())
        refs[3] = SimpleNamespace(
            block=3, text="Other to Other (O2O) refers to another survey."
        )
        self.assertIsNone(check())

    def test_pdf_sources_and_custom_glossary(self):
        send = Mock(
            return_value={
                "terms": [
                    {"id": 0, "meaning": "不应覆盖"},
                    {"id": 1, "meaning": "星系中传播的密度扰动"},
                ],
                "chapters": [
                    {
                        "id": 0,
                        "guide": {
                            "topic": "星系的旋臂为什么能一直保持舒展？",
                            "claim": "若旋臂始终由同一群恒星组成，多次旋转后会逐渐缠紧，与观测结果相矛盾。",
                            "sources": [1, 2],
                        },
                        "cards": [
                            {
                                "sources": [1, 2],
                                "question": "如果旋臂一直由同一群恒星组成，它的形态会如何变化？",
                                "answer": "随着星系多次旋转，这样的旋臂会逐渐缠紧。",
                            }
                        ],
                    }
                ],
            }
        )
        edition, outputs, report = checked_generate(
            example(),
            options=ALL,
            profile=Profile(glossary="旋臂=我的秘密用词"),
            study_model=send,
        )
        batch, timeout = send.call_args_list[0].args
        self.assertEqual(set(send.call_args.args[0]), {"paper_guide", "retry_guide"})
        self.assertLessEqual(timeout, 98)
        self.assertNotIn("我的秘密用词", str(batch))
        self.assertNotIn("旋臂", [t["word"] for t in batch["terms"]])
        self.assertEqual(set(outputs), {"reading", "flashcards"})
        study = report["study"]
        self.assertEqual(study["terms"][0]["source"], "custom")
        self.assertEqual(study["terms"][1]["source"], "dsh")
        self.assertTrue(report["models"]["dsh"]["partial"])
        card = study["deck"][0]
        self.assertNotIn("___", card["question"])
        self.assertEqual(card["source"], "dsh")
        self.assertEqual(card["source_ids"], study["chapters"][0]["summary_ids"])
        self.assertTrue(any(q["kind"] == "card_support" for q in study["evidence"]))
        self.assertNotIn(card["answer"], card["text"])
        first = study["chapters"][0]
        blocks = list(edition.blocks)
        n = next(i for i, b in enumerate(blocks) if b.id == first["block"])
        self.assertEqual(
            [b.kind for b in blocks[n : n + 4]],
            ["heading", "overview", "summary", "paragraph"],
        )
        self.assertEqual(blocks[n + 2].text, first["ai_summary"])
        self.assertEqual(len(first["summary_ids"]), 2)
        with pymupdf.open(stream=outputs["flashcards"].data) as doc:
            front, back = ["".join(doc[i].get_text().split()) for i in (0, 1)]
            self.assertIn(card["question"], front)
            self.assertNotIn(card["answer"], front)
            self.assertIn(card["answer"], back)
            self.assertIn("原文依据", back)
            self.assertIn(card["text"], back)
        self.assertEqual(card["text"], batch["chapters"][0]["sentences"][1]["text"])
        with pymupdf.open(stream=outputs["reading"].data) as doc:
            text = "".join("".join(p.get_text() for p in doc).split())
        for phrase in (
            "我的秘密用词",
            "星系中传播的密度扰动（AI）",
            "章节导读·AI",
            study["chapters"][0]["ai_summary"],
            card["text"],
        ):
            self.assertIn(phrase, text)

    def test_disabled_tools_and_local_glossary(self):
        send = Mock(return_value={})
        for name in ("summaries", "flashcards"):
            send.reset_mock()
            checked_generate(
                example(), options=StudyOptions(**{name: True}), study_model=send
            )
            batch = send.call_args_list[0].args[0]
            self.assertNotIn("terms", batch)
            self.assertEqual("paper_guide" in batch, name == "summaries")
            self.assertEqual("summary_requirements" in batch, name == "summaries")
            for chapter in batch["chapters"]:
                self.assertEqual(chapter["summary"], name == "summaries")
                self.assertEqual(chapter["cards"], name == "flashcards")
        send.reset_mock()
        checked_generate(
            example(),
            options=StudyOptions(vocabulary=True),
            profile=Profile(words="custom", glossary="旋臂=秘密"),
            study_model=send,
        )
        checked_generate(example(), study_model=send)
        checked_generate(
            example(),
            options=StudyOptions(concise=True, summaries=True),
            study_model=send,
        )
        send.assert_not_called()

    def test_unusable_reply_preserves_reading_and_glossary_without_quotes(self):
        data = example()
        baseline, _, local = checked_generate(
            data, options=StudyOptions(vocabulary=True)
        )
        bad = {
            "terms": [
                {"id": False, "meaning": "无效索引"},
                {"id": 1, "meaning": "<script>危险</script>"},
                {"id": 999, "meaning": "未知词条"},
            ],
            "chapters": [
                {
                    "id": 0,
                    "summary": "旋臂数量增加了1234%。",
                    "cards": [
                        {"id": 0, "answer": "杜撰答案"},
                        {"id": 5, "answer": "旋臂"},
                    ],
                },
                {"id": 1, "summary": ["无效"], "cards": [None]},
            ],
        }
        for send in (Mock(side_effect=TimeoutError), Mock(return_value=bad)):
            edition, outputs, report = checked_generate(
                data, options=ALL, study_model=send
            )
            self.assertEqual(report["study"]["terms"], local["study"]["terms"])
            self.assertEqual(report["study"]["deck"], [])
            self.assertEqual(set(outputs), {"reading"})
            self.assertFalse(report["study"]["summaries"])
            self.assertEqual(edition.blocks, baseline.blocks)
            self.assertTrue(report["models"]["dsh"]["partial"])
            self.assertEqual(send.call_count, 1 if send.side_effect else 2)

    def test_reject_lost_qualifiers_and_keep_other_chapters(self):
        send = Mock(
            return_value={
                "chapters": [
                    {
                        "id": 0,
                        "guide": {
                            "topic": "旋臂为什么难以保持舒展？",
                            "claim": "若旋臂由同一群恒星组成，旋转后会缠紧。",
                            "sources": [1],
                        },
                    },
                    {
                        "id": 1,
                        "guide": {
                            "topic": "本章解释恒星形成的物理过程。",
                            "claim": "气体受压缩后冷却坍缩，孕育年轻恒星。",
                            "sources": [2],
                        },
                    },
                ]
            }
        )
        _, _, report = checked_generate(
            example(), options=StudyOptions(summaries=True), study_model=send
        )
        first, second = report["study"]["chapters"]
        self.assertIn("ai_summary", first)
        self.assertNotIn("ai_summary", second)
        self.assertFalse(second["summary_ids"])
        self.assertTrue(report["models"]["dsh"]["partial"])
        for source, good, bad in (
            ("部分样本出现改善。", "部分样本改善。", "所有样本改善。"),
            ("This applies only in winter.", "仅在冬季适用。", "该方法普遍适用。"),
            ("The change was not significant.", "变化不显著。", "变化显著。"),
            ("A subset of students improved.", "一些学生有进步。", "学生都有进步。"),
        ):
            self.assertTrue(supported_summary(good, source))
            self.assertFalse(supported_summary(bad, source))

    def test_reject_unbound_guide_and_non_knowledge_cards(self):
        for ids in ([0, 0], [True], [3], [], None, 0):
            self.assertIsNone(guide_for({"sources": ids}, {0: None}))
        bad = [
            {
                "sources": [0],
                "question": "不同半径处的恒星具有不同的______？",
                "answer": "不同半径处的恒星具有不同的角速度。",
            },
            {
                "sources": [1],
                "question": "为什么旋臂会越缠越紧？",
                "answer": "不同恒星的角速度相差88倍。",
            },
            {"sources": [2], "question": "观察旋臂能看到什么？", "answer": "旋臂"},
        ]
        _, _, r = checked_generate(
            example(),
            options=StudyOptions(flashcards=True),
            study_model=Mock(return_value={"chapters": [{"id": 0, "cards": bad}]}),
        )
        self.assertEqual(r["study"]["deck"], [])
        self.assertEqual(r["models"]["dsh"]["cards"], 0)

    def test_chinese_required_for_each_independent_field(self):
        item = {
            "id": 0,
            "guide": {
                "topic": "这一章讨论旋臂的形态。",
                "claim": "角速度差会让固定的旋臂缠紧。",
                "sources": [0, 1],
            },
            "cards": [
                {
                    "question": "固定旋臂为何逐渐缠紧？",
                    "answer": "不同半径上的恒星转速不同。",
                    "sources": [0, 1],
                }
            ],
        }
        for field in ("topic", "claim", "question", "answer"):
            target = item["guide"] if field in item["guide"] else item["cards"][0]
            before = target[field]
            target[field] = "中文说明 The rotation speed changes with radius?"
            _, out, r = checked_generate(
                example(), options=ALL, study_model=lambda b, t: {"chapters": [item]}
            )
            target[field] = before
            valid_guide = field in ("question", "answer")
            self.assertEqual(r["study"]["summaries"], int(valid_guide))
            self.assertEqual("flashcards" in out, not valid_guide)
            self.assertTrue(all(c["source"] == "dsh" for c in r["study"]["deck"]))

    def test_spliced_source_sentences_are_not_a_guide(self):
        _, _, report = checked_generate(
            example(),
            options=StudyOptions(summaries=True),
            study_model=lambda b, t: (
                {}
                if "retry_guide" in b
                else {
                    "chapters": [
                        {
                            "id": 0,
                            "guide": {
                                "topic": b["chapters"][0]["sentences"][0]["text"],
                                "claim": b["chapters"][0]["sentences"][1]["text"],
                                "sources": [0, 1],
                            },
                        }
                    ]
                }
            ),
        )
        self.assertEqual(report["study"]["summaries"], 0)

    def test_full_english_chapter_across_pages_and_chinese_explanations(self):
        def block(i, kind, text):
            return Block(
                str(i), kind, text, anchor=SourceAnchor(1 + i // 7, (0, 0, 20, 50))
            )

        body = [block(0, "heading", "1 Experiments")]
        body.extend(
            block(
                n,
                "paragraph",
                f"Trial {n} compared two different retrieval strategies.",
            )
            for n in range(1, 21)
        )
        body[12] = block(
            12, "paragraph", "BERT improved retrieval by matching contextual meaning."
        )
        body.append(
            block(21, "paragraph", "The method applies only in short passages.")
        )
        original = Paper("Contextual retrieval", tuple(body))
        plan = Plan()
        opts = StudyOptions(summaries=True, flashcards=True)
        edition, _, cards = study(original, opts, plan=plan, model_only=True)

        def reply(batch, timeout):
            self.assertEqual(batch["paper"]["title"], original.title)
            rows = batch["chapters"][0]["sentences"]
            self.assertEqual([r["text"] for r in rows], [b.text for b in body[1:]])
            return {
                "chapters": [
                    {
                        "id": 0,
                        "guide": {
                            "topic": "作者研究了 BERT 在检索中的作用。",
                            "claim": "上下文语义匹配能改善检索，但仅适用于短段落。",
                            "sources": [11, 20],
                        },
                        "cards": [
                            {
                                "question": "BERT 如何改善检索？",
                                "answer": "它利用上下文匹配语义，结论仅适用于短段落。",
                                "sources": [11, 20],
                            }
                        ],
                    }
                ]
            }

        rendered, stats = enrich(original, edition, plan, opts, reply, lambda s: True)
        self.assertFalse(stats["partial"])
        self.assertIn("仅适用", rendered.blocks[2].text)
        self.assertIn("匹配语义", cards[0].answer)
        self.assertEqual(set(cards[0].pages), {2, 4})

    def test_long_chapter_requires_all_part_notes_and_respects_byte_budget(self):
        text = "A longer observation about the orbit of a star around the center of a galaxy. "
        blocks = tuple(
            Block(str(n), "paragraph", text * 8, anchor=SourceAnchor(1, (0, 0, 20, 50)))
            for n in range(100)
        )
        original = Paper("Stars", blocks)
        opts = StudyOptions(summaries=True)
        for fail in (True, False):
            calls = []
            plan = Plan()
            edition, _, _ = study(original, opts, plan=plan, model_only=True)

            def reply(batch, timeout, calls=calls, fail=fail):
                self.assertLessEqual(size(batch), MAX_BYTES)
                c = batch["chapters"][0]
                calls.append(c)
                if "part" in c:
                    if fail and c["part"] == 2:
                        return {"chapters": []}
                    return {
                        "chapters": [
                            {
                                "id": 0,
                                "note": "本段给出恒星环绕星系中心运行的观测。",
                                "sources": [c["sentences"][0]["id"]],
                            }
                        ]
                    }
                self.assertEqual(len(c["notes"]), len(calls) - 1)
                return {
                    "chapters": [
                        {
                            "id": 0,
                            "guide": {
                                "topic": "作者讨论了恒星的轨道。",
                                "claim": "多次观测记录了恒星环绕星系中心的运动。",
                                "sources": [r["id"] for r in c["sentences"]],
                            },
                        }
                    ]
                }

            rendered, stats = enrich(
                original, edition, plan, opts, reply, lambda s: True
            )
            self.assertEqual(stats["partial"], fail)
            self.assertEqual(stats["summaries"], int(not fail))
            self.assertLessEqual(len(calls), 4)
            if not fail:
                self.assertEqual(sum(len(c["sentences"]) for c in calls[:-1]), 800)
            else:
                self.assertEqual(rendered.blocks, original.blocks)

    def test_crowded_guide_precedes_overflow_terms_within_four_calls(self):
        def busy(context, chapters, terms):
            for chapter in chapters:
                yield {"paper": {"title": "x" * 16500}, "chapters": [chapter]}
            for i in range(6):
                yield {"terms": [{"id": i, "context": "text"}]}

        for first in ({}, {"paper_guide": {"text": LEAD, "sources": [10000, 10001]}}):
            calls = []

            def send(batch, timeout, calls=calls, first=first):
                calls.append(batch)
                return (
                    first
                    if len(calls) == 1
                    else {"paper_guide": {"text": LEAD, "sources": [10000, 10001]}}
                )

            with patch("paperflow.model_study.batches", busy):
                _, _, report = checked_generate(
                    example(), options=ALL, study_model=send
                )
            self.assertEqual(len(calls), 4)
            self.assertEqual(set(calls[0]), {"paper_guide"})
            self.assertEqual([c["chapters"][0]["id"] for c in calls[1:3]], [0, 1])
            self.assertEqual(report["models"]["dsh"]["paper_guide"], "ready")
            if first:
                self.assertEqual(len(calls[3]["terms"]), 2)
            else:
                self.assertTrue(calls[3]["retry_guide"])

    def test_packing_preserves_terms_and_chapters(self):
        terms = [{"id": i, "context": "x" * 150} for i in range(60)]
        chapters = [
            {"id": i, "summary": True, "sentences": [{"text": "x" * 15000}]}
            for i in range(7)
        ]
        calls = list(batches({}, chapters, terms))
        self.assertTrue(all(size(b) <= MAX_BYTES for b in calls))
        self.assertEqual([c for b in calls for c in b.get("chapters", [])], chapters)
        self.assertEqual([t for b in calls for t in b.get("terms", [])], terms)

    def test_failed_batch_does_not_hide_later_chapters(self):
        for error, reason in (
            (TimeoutError("secret"), "timeout"),
            (ValueError("secret"), "format"),
        ):
            send = Mock(
                side_effect=[
                    error,
                    {
                        "chapters": [
                            {
                                "id": 1,
                                "guide": {
                                    "topic": "作者探讨年轻恒星的形成。",
                                    "claim": "气体受到压缩后，部分会冷却坍缩并形成恒星。",
                                    "sources": [2],
                                },
                            }
                        ]
                    },
                    {"paper_guide": {"text": LEAD, "sources": [10000, 10001]}},
                ]
            )
            with patch("paperflow.chapter_context.MAX_CHAPTERS", 1):
                _, _, report = checked_generate(
                    example(), options=StudyOptions(summaries=True), study_model=send
                )
            stats = report["models"]["dsh"]
            self.assertEqual(stats["failures"], [reason])
            self.assertEqual(
                stats["paper_guide"], "ready" if reason == "format" else "missing"
            )
            self.assertEqual(send.call_count, 3 if reason == "format" else 2)
            self.assertEqual(stats["summaries"], 1)
            self.assertNotIn("secret", str(stats))

    def test_web_cannot_enable_dsh_or_concise(self):
        with app.test_client() as client, patch("paperflow.web.worker") as worker:
            for query in ("summaries=1", "concise=1"):
                response = client.post(
                    "/api/convert?" + query,
                    data=example(),
                    content_type="application/pdf",
                    headers={"X-PaperFlow-AI": "f" * 32},
                )
                self.assertEqual(response.status_code, 422)
            worker.assert_not_called()
