import unittest
from unittest.mock import patch

from test_editorial import FOCUS, OPTIONS, cuts, render, source

from paperflow.application import checked_generate
from paperflow.editorial import matches_byline
from paperflow.profile import Profile
from paperflow.report import html_report
from paperflow.study import Plan, StudyOptions, study

NAMES = "MAYA LI, East College IVO LEE, North School; West Academy"
FOOT = "Authors’ addresses: Maya Li, East College; Ivo Lee, North School; West Academy."
ACTION = "describe the archive of songs from the eastern islands."
CUE = "In a later section, we will " + ACTION
OPEN = "In this section, we " + ACTION
LEAD = "The survey documents a coastal community."
NEXT = "Field teams recorded the original songs in spring."


class PairedCuts(unittest.TestCase):
    def test_byline_requires_complete_ordered_name_and_affiliation_pairs(self):
        self.assertTrue(matches_byline(FOOT, NAMES))
        self.assertEqual(cuts(NAMES, LEAD, FOOT, NEXT), {"2:1"})
        for changed in (
            FOOT.replace("East", "West"),
            FOOT.replace("Li,", "Lin,"),
            FOOT.replace("; West Academy", ""),
            FOOT.replace(
                "Maya Li, East College; Ivo Lee, North School",
                "Ivo Lee, East College; Maya Li, North School",
            ),
            FOOT[:-1] + ", 12 Kings Road.",
            FOOT[:-1] + ", maya@example.org.",
        ):
            self.assertFalse(cuts(NAMES, LEAD, changed, NEXT))
        self.assertFalse(cuts(NAMES, NAMES, LEAD, FOOT, NEXT))
        self.assertFalse(
            cuts(NAMES, LEAD, FOOT, NEXT, supported=lambda s: s.text != NAMES)
        )

    def test_source_binding_manual_recovery_and_character_accounting(self):
        data = render(NAMES, LEAD, FOOT, NEXT)
        _, _, report = checked_generate(data, options=OPTIONS, profile=FOCUS)
        (row,) = report["study"]["removed"]
        self.assertEqual(row["support"][0]["text"], NAMES)
        stats = report["study"]["compression"]
        self.assertEqual(stats["repeated_affiliation_chars"], len(FOOT))
        self.assertEqual(stats["other_deleted_chars"], 0)
        self.assertIn("重复署名与单位", html_report(report).decode())
        for profile in [Profile(), Profile(compression="focus", keep=(row["id"],))]:
            _, _, r = checked_generate(data, options=OPTIONS, profile=profile)
            self.assertFalse(r["study"]["removed"])
            self.assertEqual(r["study"]["compression"]["repeated_affiliation_chars"], 0)

    def test_exact_preview_across_paragraphs(self):
        rows = (LEAD, CUE, NEXT, OPEN, "A local festival follows the harvest.")
        plan = Plan()
        study(source(*rows), OPTIONS, profile=FOCUS, plan=plan)
        self.assertEqual(plan.removed, {"1:1"})
        self.assertEqual(plan.cut_support["1:1"], ("3:1",))
        self.assertIn("3:1", plan.reserved)
        for changed in (
            OPEN.replace("eastern", "western"),
            OPEN.replace("archive", "collection"),
            OPEN[:-1] + " during winter.",
            OPEN.replace("we ", "we do not "),
        ):
            self.assertFalse(cuts(LEAD, CUE, NEXT, changed))
        self.assertFalse(cuts(*rows, OPEN))
        self.assertFalse(cuts(*rows, supported=lambda s: s.text != OPEN))
        self.assertFalse(cuts(LEAD, CUE, "These songs are unique to the region.", OPEN))
        self.assertFalse(
            cuts(
                LEAD,
                CUE.replace("songs", "34 songs"),
                NEXT,
                OPEN.replace("songs", "34 songs"),
            )
        )

    def test_editorial_sequence_does_not_delete_process_steps(self):
        cue = "We then " + ACTION
        self.assertFalse(cuts(LEAD, cue, NEXT, OPEN))
        para = f"We first review the coastline. {cue} We conclude with a discussion of local life."
        self.assertEqual(cuts(LEAD, para, NEXT, OPEN), {"1:2"})
        self.assertFalse(
            cuts(
                LEAD,
                para.replace(
                    "We first review the coastline.",
                    "We assemble the recording equipment.",
                ),
                NEXT,
                OPEN,
            )
        )

    def test_chinese_reprise_and_option_independence(self):
        text = "介绍东部丘陵地区各村落传统歌谣的分类与整理工作。"
        rows = (
            "东部丘陵地区的歌谣流传了许多代。",
            "后文将" + text,
            "沿岸地区有多个相邻的村落。",
            "本节" + text,
            "本次走访范围覆盖八个村落。",
        )
        for opts in (OPTIONS, StudyOptions(True, True, True, True)):
            plan = Plan()
            study(source(*rows), opts, profile=FOCUS, plan=plan)
            self.assertEqual(plan.removed, {"1:1"})
        self.assertFalse(cuts(*rows[:3], rows[3].replace("东部", "西部"), rows[4]))

    def test_tampered_target_rolls_back(self):
        def corrupted(*args, **kwargs):
            result = study(*args, **kwargs)
            plan = kwargs["plan"]
            (uid,) = plan.removed
            plan.cut_support[uid] = (uid,)
            return result

        data = render(LEAD, CUE, NEXT, OPEN)
        with patch("paperflow.application.study", side_effect=corrupted):
            _, _, report = checked_generate(data, options=OPTIONS, profile=FOCUS)
        self.assertFalse(report["study"]["removed"])
        self.assertIn("fallback", [r["code"] for r in report["issues"]])
