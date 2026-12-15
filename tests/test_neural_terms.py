import unittest

from test_editorial import source

from paperflow.profile import DEFAULT_PROFILE, Profile
from paperflow.study import Plan, StudyOptions, study, vocabulary


class NeuralTermsTests(unittest.TestCase):
    def notes(self, *rows, profile=DEFAULT_PROFILE):
        plan = Plan()
        study(source(*rows), StudyOptions(vocabulary=True), plan=plan, profile=profile)
        return {t["word"]: t["meaning"] for t in plan.terms}

    def test_network_and_local_evidence(self):
        notes = self.notes(
            "We train convolutional neural networks to detect objects.",
            "A residual block performs two convolutions with kernel size 3.",
            "We train with dropout for several epochs.",
            "Our image classification datasets support object localisation.",
            "We discuss the changing accuracy.",
        )
        self.assertEqual(notes["convolutional neural networks"], "卷积神经网络")
        self.assertNotIn("neural", notes)
        self.assertEqual(notes["convolutions"], "卷积")
        self.assertEqual(notes["kernel size"], "卷积核大小")
        self.assertEqual(notes["residual block"], "残差块")
        self.assertIn("随机置零", notes["dropout"])
        self.assertIn("训练轮次", notes["epochs"])
        self.assertEqual(notes["datasets"], "数据集")
        self.assertEqual(notes["localisation"], "目标定位")
        self.assertFalse({"changing", "discuss"} & notes.keys())
        self.assertFalse(list(vocabulary("changed changing discuss")))
        self.assertEqual(next(vocabulary("discus"))[0], "discus")

    def test_ambiguous_words_and_maximum_flow(self):
        for sentence in (
            "The training dataset measures patient dropout at follow-up.",
            "We train a classifier to predict college dropout.",
            "Neural networks classify EEG epochs during sleep.",
            "The students study historical epochs during training.",
            "Data from several epochs are available.",
            "File localization changed the spacing.",
        ):
            with self.subTest(sentence=sentence):
                notes = self.notes("We train a deep neural network.", sentence)
                self.assertFalse({"epochs", "dropout", "localization"} & notes.keys())
        notes = self.notes("An augmenting path exists in the residual network.")
        self.assertNotIn("残差网络", notes.values())
        self.assertNotIn(
            "卷积核大小",
            self.notes("The operating system kernel size matters.").values(),
        )

    def test_multiword_inflections_and_user_precedence(self):
        self.assertEqual(
            [
                meaning
                for _, _, meaning in vocabulary(
                    "Fully-connected layers and mini-batches", curated=True
                )
            ],
            ["全连接层", "小批量样本"],
        )
        rows = (
            "We train neural networks on large datasets.",
            "Training with dropout controls overfitting.",
        )
        for mode in ("auto", "extended", "custom"):
            notes = self.notes(
                *rows, profile=Profile(words=mode, glossary="dropout=随机失活")
            )
            self.assertEqual(notes["dropout"], "随机失活")
            if mode == "custom":
                self.assertEqual(len(notes), 1)
