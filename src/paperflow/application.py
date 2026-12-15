from collections import Counter
from dataclasses import replace

import pymupdf as pdf

from . import Block, ConversionError, SourceAnchor
from .cards import render_cards
from .editorial import ADDRESSES
from .fallback import recover_rows
from .math_recovery import recover_math
from .mobile import DEFAULT_LAYOUT, MobilePDF
from .parser import PDFParser
from .profile import DEFAULT_PROFILE
from .proofs import fold_proofs
from .provenance import attach_traces
from .quality import (
    VerificationError,
    comparable,
    content_check,
    inventory,
    issue,
    validate_pdf,
)
from .reading import ReadingEdition
from .study import Plan, StudyOptions, study
from .table_search import TableSearchError

DEFAULT_STUDY = StudyOptions()


def preserve_uncovered_pages(source, paper, pages):
    """Replace only suspect pages before selecting evidence or deleting text."""
    blocks = []
    with pdf.open(stream=source, filetype="pdf") as document:
        by_page = {}
        for block in paper.blocks:
            by_page.setdefault(block.anchor.page, []).append(block)
        for n in range(1, len(document) + 1):
            if n not in pages:
                blocks.extend(by_page.get(n, ()))
                continue
            page = document[n - 1]
            if page.rotation:
                page.remove_rotation()
            blocks.append(
                Block(
                    f"p{n}-original",
                    "facsimile",
                    "",
                    anchor=SourceAnchor(n, tuple(page.rect)),
                )
            )
    return replace(paper, blocks=tuple(blocks))


def checked_generate(
    source,
    layout=DEFAULT_LAYOUT,
    rewrite=None,
    options=DEFAULT_STUDY,
    *,
    reviewer=None,
    study_model=None,
    ocr_language=None,
    strict=False,
    profile=DEFAULT_PROFILE,
    podcast_source=None,
):
    if options.concise and profile.compression == "semantic" and (reviewer or rewrite):
        raise ConversionError("本地语义精简不能与外部复核或改写同时启用。")
    parser = PDFParser(ocr_language)
    paper = parser.parse(source)
    original = ReadingEdition().process(paper)
    report, layers, outline = inventory(
        source, paper, original, options, layout, parser.ocr_pages
    )

    def affected(*codes):
        return {p for i in report["issues"] if i["code"] in codes for p in i["pages"]}

    math_codes = ("split_scripts", "detached_scripts", "stray_math")
    page_codes = ("source_words", "fragmented_table")
    before = report["inventory"]
    suspect = affected(*math_codes) - affected(*page_codes)
    changes = []
    if suspect:
        paper, changes = recover_math(source, paper, original, suspect)
        if changes:
            original = ReadingEdition().process(paper)
            report, layers, outline = inventory(
                source, paper, original, options, layout, parser.ocr_pages
            )
    if podcast_source is not None:
        from .paper_audio import collect

        podcast_source.update(collect(paper))
    missing = affected(*page_codes, *math_codes)
    if missing:
        paper = preserve_uncovered_pages(source, paper, missing)
        original = ReadingEdition().process(paper)
        report, layers, outline = inventory(
            source, paper, original, options, layout, parser.ocr_pages
        )
        if report["inventory"]["uncovered_word_centers"]:
            raise VerificationError("原页回退后仍有文字未覆盖，已停止交付。")
        if report["inventory"]["fragmented_tables"]:
            raise VerificationError("原页回退后仍有表格缺失，已停止交付。")
        if affected(*math_codes):
            raise VerificationError("原页回退后仍有数学标记断开，已停止交付。")
        changes = [r for r in changes if r["page"] not in missing]
        issue(
            report,
            "page_fallback",
            "文字、表格或数学标记无法安全重排，已改用整页原图。请放大核对，该页不参与选句。",
            missing,
        )
    if changes or missing:
        report["inventory_before_fallback"] = before
    if changes:
        report["math_recovery"] = changes
        issue(
            report,
            "math_fallback",
            "为保留断开的上下标或分式，已将相连的原文区域作为公式原图保留。该区域无法搜索或选句，请放大核对。",
            {r["page"] for r in changes},
        )
    report["rewritten"] = rewrite is not None
    report["preferences"] = {
        "depth": profile.depth,
        "fold": profile.fold,
        "words": profile.words,
        "compression": profile.compression,
    }
    plan = Plan()

    def supported(s):
        return comparable(s.text) in layers[s.block.anchor.page]

    model_only = study_model is not None and not options.concise
    edition, short, cards = study(
        original,
        options,
        outline,
        plan=plan,
        model_only=model_only,
        reviewer=reviewer,
        supported=supported,
        profile=profile,
    )
    model_stats = None
    if model_only and (options.summaries or options.vocabulary or options.flashcards):
        from .model_study import enrich

        edition, model_stats = enrich(
            original, edition, plan, options, study_model, supported
        )
    if plan.unverified:
        issue(
            report,
            "source_alignment",
            "部分句子无法与原页文字层精确匹配，已保留原文并排除在学习选句之外。",
            plan.unverified,
        )
    if rewrite is not None:
        edited = {b.id: b for b in ReadingEdition(rewrite).process(paper).blocks}
        edition = replace(
            edition, blocks=tuple(edited.get(b.id, b) for b in edition.blocks)
        )
    try:
        content_check(
            original, edition, short, plan, options, report, layers, rewrite is not None
        )
    except VerificationError:
        if not plan.removed:
            raise
        plan.restored.update(dict.fromkeys(plan.removed, "完整性检查失败，恢复原句"))
        plan.removed.clear()
        short = original
        content_check(
            original, edition, short, plan, options, report, layers, rewrite is not None
        )
        issue(report, "fallback", "删减校验失败，已回退到完整正文。")
    if plan.paper_map:
        report["study"]["paper_map"] = plan.paper_map.audit()
    attach_traces(paper, original, report["study"])
    report["study"]["terms"] = plan.terms
    if (
        options.concise
        and profile.compression in ("focus", "semantic")
        and plan.removed
    ):
        issue(
            report,
            "focus",
            "速读删减可能省略背景或推导。请检查删句，必要时恢复原句。",
            [row["page"] for row in report["study"]["removed"]],
        )
    if (
        options.concise
        and profile.fold
        and not any(row["code"] == "fallback" for row in report["issues"])
    ):
        short = fold_proofs(short, report, plan.reserved)
        if report["study"]["proofs"]:
            report["issues"] = [
                item for item in report["issues"] if item["code"] != "no_cuts"
            ]
    outputs = {}

    def render(name, document):
        document = recover_rows(source, document, layout.size)
        args = (
            source,
            layout,
            rewrite is not None and name == "reading",
            name == "concise",
        )
        renderer = MobilePDF(*args)
        try:
            artifact = renderer.render(document)
            validate_pdf(name, artifact, report, trace=renderer.trace, paper=document)
        except (TableSearchError, VerificationError) as error:
            # An optional layer must never weaken the body/image checks. Only
            # retry a PDF that attempted it, and revalidate the entire edition.
            if isinstance(error, VerificationError) and not any(
                p.table_search for p in renderer.trace
            ):
                raise
            renderer = MobilePDF(*args, table_search=False)
            artifact = renderer.render(document)
            validate_pdf(name, artifact, report, trace=renderer.trace, paper=document)
            issue(
                report,
                "table_search_fallback",
                "已重新验证并保留表格原图。此版本不含表格检索层。",
                edition=name,
            )
        outputs[name] = artifact

    render("reading", edition)
    if options.concise:
        render("concise", short)
        stats = report["study"]
        before = stats["body_chars"]
        folded = stats.get("folded_chars", 0)
        pages = report["outputs"]
        deleted = before - stats["retained_chars"]
        affiliations = sum(
            len(row["text"])
            for row in stats["removed"]
            if ADDRESSES.fullmatch(row["text"])
        )
        stats["compression"] = {
            "deleted_chars": deleted,
            "repeated_affiliation_chars": affiliations,
            "other_deleted_chars": deleted - affiliations,
            "folded_chars": folded,
            "folded_percent": round(100 * folded / max(1, before), 2),
            "hidden_percent": round(
                100 * (before - stats["retained_chars"] + folded) / max(1, before), 2
            ),
            "reading_body_pages": len(pages["reading"]["origins"]),
            "concise_body_pages": len(pages["concise"]["origins"]),
            "page_delta": len(pages["concise"]["origins"])
            - len(pages["reading"]["origins"]),
        }
    if options.flashcards and (cards or not model_only):
        artifact = render_cards(cards)
        validate_pdf("flashcards", artifact, report, cards=cards)
        outputs["flashcards"] = artifact
    report["models"] = {
        "rewrite": rewrite is not None,
        "text_review": False,
        "vision_samples": [],
    }
    if model_stats is not None:
        report["models"]["dsh"] = model_stats
    if plan.semantic_stats:
        stats = plan.semantic_stats
        stats["removed"] = len(plan.removed.intersection(plan.semantic))
        stats["removed_roles"] = dict(
            Counter(plan.semantic[u].role for u in plan.removed if u in plan.semantic)
        )
        report["models"]["semantic"] = stats
        warning = {
            "unconfigured": "本地模型未配置。请设置 PAPERFLOW_LOCAL_PORT 后再试。",
            "unavailable": "无法连接本地模型，请检查服务。",
            "invalid": "本地模型返回结果未通过格式或编号检查。",
            "timeout": "本地模型处理超时。",
            "budget": "已达到本地模型处理上限，未复核的候选句已保留。",
        }.get(stats["status"])
        if warning:
            if stats["status"] != "budget":
                warning += "本次仅使用速读规则。"
            issue(report, "semantic", warning, edition="concise")
    if reviewer:
        reviewer.finish(source, outputs, report)
    report["status"] = "review" if report["issues"] else "checked"
    if strict and report["issues"]:
        raise VerificationError(
            "严格模式发现需复核项，已停止交付。" + report["issues"][0]["detail"]
        )
    return edition, outputs, report


def generate(source, layout=DEFAULT_LAYOUT, rewrite=None, options=DEFAULT_STUDY):
    edition, outputs, _ = checked_generate(source, layout, rewrite, options)
    return edition, outputs


def convert(source, layout=DEFAULT_LAYOUT, rewrite=None):
    edition, outputs = generate(source, layout, rewrite)
    return edition, outputs["reading"]
