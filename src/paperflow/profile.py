"""Per-document preferences. Glossaries and editorial choices never become global."""

import re
from dataclasses import dataclass

from . import ConversionError


@dataclass(frozen=True)
class Profile:
    depth: str = "standard"
    compression: str = "safe"
    words: str = "auto"
    glossary: str = ""
    keep: tuple[str, ...] = ()
    fold: bool = False
    omit: tuple[str, ...] = ()

    def __post_init__(self):
        if (
            type(self.fold) is not bool
            or self.depth not in ("brief", "standard", "detailed")
            or self.compression not in ("safe", "focus", "semantic")
            or self.words not in ("auto", "extended", "custom")
        ):
            raise ConversionError("请检查学习偏好中的选项。")
        if (
            not isinstance(self.keep, (list, tuple))
            or len(self.keep) > 3000
            or any(
                not isinstance(i, str) or not re.fullmatch(r"[\w.-]{1,64}:\d{1,5}", i)
                for i in self.keep
            )
        ):
            raise ConversionError("恢复原句列表无效。")
        if (
            not isinstance(self.omit, (list, tuple))
            or len(self.omit) > 300
            or any(
                not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{32}", key)
                for key in self.omit
            )
        ):
            raise ConversionError("请从当前文档中选择待删句。")
        if not isinstance(self.glossary, str) or len(self.glossary) > 12000:
            raise ConversionError("术语表不得超过 12000 字符。")
        self.entries()

    def entries(self):
        result = {}
        for n, line in enumerate(self.glossary.splitlines(), 1):
            if not line.strip():
                continue
            parts = re.split(r"[=\t]", line, maxsplit=1)
            word = " ".join(parts[0].split()).casefold()
            gloss = " ".join(parts[1].split()) if len(parts) == 2 else ""
            if (
                not re.fullmatch(
                    r"(?=.{1,80}$)[a-z][a-z0-9-]{0,39}(?: [a-z0-9][a-z0-9-]{0,39}){0,7}|[一-鿿]{1,20}",
                    word,
                )
                or not 1 <= len(gloss) <= 48
                or not gloss.isprintable()
            ):
                raise ConversionError(
                    f"术语表第 {n} 行无效，请使用 单词=释义，每行一条。"
                )
            if word in result:
                raise ConversionError(f"术语表第 {n} 行词条重复。")
            result[word] = gloss
        if len(result) > 500:
            raise ConversionError("每篇论文最多自定义 500 个词条。")
        return result

    @classmethod
    def parse(cls, data):
        if not isinstance(data, dict) or data.keys() - {
            "depth",
            "compression",
            "words",
            "glossary",
            "keep",
            "omit",
            "fold",
        }:
            raise ConversionError("学习设置字段无效。")
        return cls(**data)


DEFAULT_PROFILE = Profile()
