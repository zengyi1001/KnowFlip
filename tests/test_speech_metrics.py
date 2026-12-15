import unittest

from tools.benchmark_speech import distance, metrics


class SpeechMetrics(unittest.TestCase):
    def test_edits_and_normalization(self):
        self.assertEqual(distance("", "文本"), 2)
        self.assertEqual(distance("点", ""), 1)
        self.assertEqual(distance("一二三", "一四三五"), 2)
        self.assertEqual(distance("a" * 256, "b" + "a" * 255), 1)
        result = metrics([[0, "ＡＩ，不。"], [4, "三"]], "ai，3")
        self.assertEqual(result["edits"], 2)
        self.assertEqual(result["cer_percent"], 66.67)
        self.assertEqual(result["largest_start_gap_s"], 4)

    def test_no_empty_scores_or_reversed_time(self):
        for lines, reference in [
            ([], "你好"),
            ([[0, "你好"]], "。"),
            ([[3, "先"], [1, "后"]], "先后"),
        ]:
            with self.assertRaises(ValueError):
                metrics(lines, reference)
