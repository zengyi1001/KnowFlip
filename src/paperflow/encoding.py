"""Check a second extraction against the actual glyphs of embedded Type 1 fonts."""

import pymupdf as pdf

EXTRA_CODES = frozenset(map(ord, "“”‘’–—ﬀﬁﬂﬃﬄ"))


def verified_glyphs(before, after, name, font):
    """Require identical drawing order, glyph indices and coordinates throughout."""
    if len(before) != len(after):
        return False
    accepted = {}
    for old, new in zip(before, after):
        if old["font"] != new["font"] or len(old["chars"]) != len(new["chars"]):
            return False
        if old["font"] != name:
            if old["chars"] != new["chars"]:
                return False
            continue
        if old["dir"] != (1, 0) or old["type"] != 0:
            return False
        for previous, current in zip(old["chars"], new["chars"]):
            code, gid, *_ = current
            if (
                previous[1:] != current[1:]
                or not 0x4E00 <= previous[0] <= 0x9FFF
                or gid <= 0
                or not (32 <= code <= 126 or code in EXTRA_CODES)
            ):
                return False
            if code not in accepted:
                accepted[code] = font.has_glyph(code, fallback=False)
            if accepted[code] != gid:
                return False
    return len(accepted) >= 4


def recover_prose(page, source, name, extract):
    """Read without a suspect ToUnicode map in a disposable copy only.

    Keep original layout decisions and coordinates. Accept only unambiguous
    paragraph rectangles. Never substitute text for equations or tables.
    """
    matches = {
        (xref, ext, kind, encoding)
        for xref, ext, kind, base, _, encoding in page.get_fonts()
        if base.split("+")[-1] == name
    }
    if len(matches) != 1:
        return {}
    xref, ext, kind, encoding = matches.pop()
    if (ext, kind, encoding) != ("pfa", "Type1", "") or page.parent.xref_get_key(
        xref, "ToUnicode"
    )[0] != "xref":
        return {}
    try:
        with pdf.open(stream=source, filetype="pdf") as doc:
            data = doc.extract_font(xref)[-1]
            if not data:
                return {}
            font = pdf.Font(fontbuffer=data)
            doc.xref_set_key(xref, "ToUnicode", "null")
            alternate = doc[page.number]
            if alternate.rotation or not verified_glyphs(
                page.get_texttrace(), alternate.get_texttrace(), name, font
            ):
                return {}
            candidates = {}
            for rect, kind, text in extract(alternate):
                key = tuple(rect)
                if key in candidates:
                    candidates[key] = None
                elif kind == "paragraph" and type(text) is str and len(text) >= 80:
                    candidates[key] = text
                else:
                    candidates[key] = None
            return candidates
    except (RuntimeError, ValueError, IndexError, pdf.FileDataError):
        # Optional recovery must never prevent the original image fallback.
        return {}
