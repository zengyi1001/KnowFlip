"""Short-lived isolated PDF process. The web server never parses submitted PDFs."""

import json
import sys
from pathlib import Path

import pymupdf as pdf

from . import ConversionError
from .application import checked_generate
from .mobile import Layout
from .profile import Profile
from .sample import example
from .study import StudyOptions


def crop_image(page, index, digest):
    """Read only a previously verified bitmap from the delivered PDF."""
    images = page.get_image_info(xrefs=True)
    if not 1 <= index <= len(images):
        raise ConversionError("页面图像已变化，请重新生成。")
    image = images[index - 1]
    if not image["xref"] or image["digest"].hex() != digest:
        raise ConversionError("无法核对页面图像，请重新生成。")
    pix = pdf.Pixmap(page.parent, image["xref"])
    if pix.digest.hex() != digest:
        raise ConversionError("图像像素与质量报告不符，请重新生成。")
    return pix


def run():
    if sys.platform.startswith("linux"):
        import resource

        memory = 1024**3
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    output = Path(sys.argv[1])
    options = json.loads(output.with_suffix(".settings").read_bytes())
    source = sys.stdin.buffer.read()
    if "page" in options:
        with pdf.open(stream=source) as document:
            if options.get("snapshot") and (
                document.needs_pass or len(document) != options["snapshot"]
            ):
                raise ConversionError("项目页数不一致，请重新导入论文。")
            page = document[options["page"] - 1]
            if options.get("snapshot") and (
                page.rect.width > 1024 or page.rect.height > 1024
            ):
                raise ConversionError("已保存的预览尺寸异常。")
            pix = (
                crop_image(page, options["crop"], options["digest"])
                if "crop" in options
                else page.get_pixmap(matrix=pdf.Matrix(3, 3))
            )
            pix.save(str(output), output="png")
        return
    if options.pop("sample"):
        source = example()
    study = StudyOptions(**options.pop("study"))
    ocr = options.pop("ocr")
    profile = Profile.parse(options.pop("profile", {}))
    model = None
    if config := options.pop("dsh", None):
        from .model_study import dsh_client

        model = dsh_client(**config)
    if options.pop("media", False):
        from .transcript import render

        tidy = options.pop("tidy", False)
        _, outputs, report = render(
            source, Layout(**options), model, tidy=tidy, study=study, profile=profile
        )
    else:
        podcast_source = {}
        _, outputs, report = checked_generate(
            source,
            Layout(**options),
            options=study,
            ocr_language=ocr,
            profile=profile,
            study_model=model,
            podcast_source=podcast_source,
        )
        report["_podcast"] = podcast_source
    if sum(len(a.data) for a in outputs.values()) > 64 * 1024 * 1024:
        raise ConversionError("生成文件合计超过 64 MB，请拆分原文或关闭原文对照。")
    manifest = {}
    for name, artifact in outputs.items():
        with pdf.open(stream=artifact.data) as document:
            output.with_suffix("." + name).write_bytes(artifact.data)
            manifest[name] = len(document)
    counts = {
        "summaries": sum(bool(c["summary_ids"]) for c in report["study"]["chapters"])
        if study.summaries
        else 0,
        "vocabulary": report["study"]["vocabulary"],
    }
    output.write_text(
        json.dumps(
            {"pages": manifest, "counts": counts, "report": report}, ensure_ascii=False
        )
    )


if __name__ == "__main__":
    try:
        run()
    except ConversionError as exc:
        Path(sys.argv[1]).with_suffix(".error").write_text(str(exc))
        sys.exit(2)
