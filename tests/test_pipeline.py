import unittest

from paperflow import Artifact, Block, Paper, Pipeline


class Parser:
    def parse(self, source):
        return Paper("Example", (Block("1", "paragraph", source.decode()),))


class Processor:
    def process(self, paper):
        return Paper(
            paper.title,
            tuple(Block("2", b.kind, b.text.upper(), (b.id,)) for b in paper.blocks),
        )


class Renderer:
    def render(self, paper):
        return Artifact("text/plain", paper.blocks[0].text.encode())


class PipelineTest(unittest.TestCase):
    def test_composition(self):
        self.assertEqual(
            Pipeline(Parser(), (Processor(),), Renderer()).run(b"hello").data, b"HELLO"
        )
