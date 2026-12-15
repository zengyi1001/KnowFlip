import json
from dataclasses import asdict, dataclass
from typing import Protocol

__version__ = "0.4.0-dev.1"


@dataclass(frozen=True)
class SourceAnchor:
    page: int
    bbox: tuple[float, float, float, float]


@dataclass(frozen=True)
class Block:
    id: str
    kind: str
    text: str
    source_ids: tuple[str, ...] = ()
    anchor: SourceAnchor | None = None
    has_scripts: bool = False
    has_paired_scripts: bool = False
    formula_clip: tuple[float, float] | None = None


@dataclass(frozen=True)
class Paper:
    title: str
    blocks: tuple[Block, ...]
    schema_version: int = 1
    source_hash: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)

    @classmethod
    def from_json(cls, data: str) -> "Paper":
        record = json.loads(data)
        if record.get("schema_version", 1) not in (1, 2):
            raise ValueError("不支持的文档版本")
        blocks = []
        for block in record["blocks"]:
            if anchor := block.get("anchor"):
                block["anchor"] = SourceAnchor(anchor["page"], tuple(anchor["bbox"]))
            block["source_ids"] = tuple(block.get("source_ids", ()))
            if block.get("formula_clip") is not None:
                block["formula_clip"] = tuple(block["formula_clip"])
            blocks.append(Block(**block))
        return cls(**{**record, "blocks": tuple(blocks)})


class ConversionError(ValueError):
    """An actionable failure that can be shown to a reader."""


@dataclass(frozen=True)
class Artifact:
    media_type: str
    data: bytes


class Parser(Protocol):
    def parse(self, source: bytes) -> Paper: ...


class Processor(Protocol):
    def process(self, paper: Paper) -> Paper: ...


class Renderer(Protocol):
    def render(self, paper: Paper) -> Artifact: ...


class Pipeline:
    def __init__(
        self, parser: Parser, processors: tuple[Processor, ...], renderer: Renderer
    ):
        self.parser, self.processors, self.renderer = parser, processors, renderer

    def run(self, source: bytes) -> Artifact:
        paper = self.parser.parse(source)
        for processor in self.processors:
            paper = processor.process(paper)
        return self.renderer.render(paper)
