"""Experimental, offline layout providers. No generated text enters KnowFlip."""

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path

import pymupdf as pdf

from paperflow.parser import PDFParser

PP_SHA256 = "45bf71750b00739a41fc209f132eb104a4d6b5bb29483c9078164d8b87cf28ba"
PP_CLASSES = [
    "abstract",
    "algorithm",
    "aside_text",
    "chart",
    "content",
    "display_formula",
    "doc_title",
    "figure_title",
    "footer",
    "footer_image",
    "footnote",
    "formula_number",
    "header",
    "header_image",
    "image",
    "inline_formula",
    "number",
    "paragraph_title",
    "reference",
    "reference_content",
    "seal",
    "table",
    "text",
    "vertical_text",
    "vision_footnote",
]


@dataclass(frozen=True)
class Region:
    """Coordinates in fractions of the upright, cropped page. Order may tie."""

    box: tuple[float, float, float, float]
    order: int
    label: str
    score: float | None = None

    def __post_init__(self):
        x, y, right, bottom = self.box
        if not (0 <= x < right <= 1 and 0 <= y < bottom <= 1):
            raise ValueError("Invalid normalized layout box")
        if type(self.order) is not int or self.order < 0 or not self.label:
            raise ValueError("Invalid region")
        if self.score is not None and not 0 <= self.score <= 1:
            raise ValueError("Invalid region confidence")

    def contains(self, point):
        x, y, right, bottom = self.box
        return x <= point[0] < right and y <= point[1] < bottom


def region(box, width, height, order, label, score=None):
    if not all(math.isfinite(v) for v in box):
        raise ValueError("Non-finite prediction")
    x, y, right, bottom = box
    return Region(
        (
            max(0, x / width),
            max(0, y / height),
            min(1, right / width),
            min(1, bottom / height),
        ),
        order,
        label,
        score,
    )


class Native:
    name = "paperflow"

    def __init__(self):
        self.settings = {"pymupdf": pdf.VersionBind}

    def predict(self, source):
        paper = PDFParser().parse(source)
        with pdf.open(stream=source, filetype="pdf") as doc:
            sizes = [p.rect for p in doc]
        pages = [[] for _ in sizes]
        for block in paper.blocks:
            page = block.anchor.page - 1
            size = sizes[page]
            pages[page].append(
                region(
                    block.anchor.bbox,
                    size.width,
                    size.height,
                    len(pages[page]),
                    block.kind,
                )
            )
        return pages


def pp_regions(rows, threshold):
    # The graph returns detections by confidence. The last field encodes
    # reading order, independent of row index. Preserve ties and overlaps.
    regions = []
    for label, score, x, y, right, bottom, order in rows:
        if score < threshold:
            continue
        if (
            label != int(label)
            or not 0 <= label < len(PP_CLASSES)
            or order != int(order)
        ):
            raise ValueError("Unexpected PP-DocLayout prediction")
        regions.append(
            region(
                (x, y, right, bottom),
                800,
                800,
                int(order),
                PP_CLASSES[int(label)],
                score,
            )
        )
    return sorted(regions, key=lambda r: r.order)


class PPLayout:
    name = "pp-doclayout-v3"

    def __init__(self, model: Path, threshold=0.5):
        if not 0 < threshold <= 1:
            raise ValueError("Expected a threshold in (0, 1]")
        with model.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != PP_SHA256:
                raise ValueError("Expected the pinned PP-DocLayoutV3 ONNX file")
        import numpy as np
        import onnxruntime as ort
        import PIL

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 4
        self.net = ort.InferenceSession(
            str(model), opts, providers=["CPUExecutionProvider"]
        )
        self.settings = {
            "model_sha256": PP_SHA256,
            "threshold": threshold,
            "runtime": ort.__version__,
            "pymupdf": pdf.VersionBind,
            "pillow": PIL.__version__,
            "numpy": np.__version__,
            "threads": 4,
            "device": "cpu",
        }

    def predict(self, source):
        import numpy as np
        from PIL import Image

        pages = []
        with pdf.open(stream=source, filetype="pdf") as doc:
            for page in doc:
                # Bound peak raster size even on unusual page formats.
                zoom = min(1.5, 2048 / max(page.rect.width, page.rect.height))
                pix = page.get_pixmap(
                    matrix=pdf.Matrix(zoom, zoom), colorspace=pdf.csRGB, alpha=False
                )
                im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                image = im.resize((800, 800), Image.Resampling.BICUBIC)
                feeds = {
                    "image": np.asarray(image, dtype=np.float32).transpose(2, 0, 1)[
                        None
                    ]
                    / 255,
                    "im_shape": np.full((1, 2), 800, np.float32),
                    "scale_factor": np.ones((1, 2), np.float32),
                }
                rows, count, _ = self.net.run(None, feeds)
                if count.tolist() != [len(rows)] or rows.shape[1] != 7:
                    raise ValueError("Unexpected PP-DocLayout output dimensions")
                pages.append(pp_regions(rows.tolist(), self.settings["threshold"]))
        return pages


HERON_FILES = {
    "config.json": "fdea30805ce2f5666b147fca941dcdd27ad468e27d6ed21902207d3da056a97d",
    "model.safetensors": "00333a43451945aaf89db8ca9c0a17e75d1537c17db60fdb91aa95f4c7929e0c",
    "preprocessor_config.json": "cd38cd59999e7a95d68e487fbe5132df3d4e5c32a0836add57e6126ba0c4eaf1",
}


class DoclingLayout:
    name = "docling-heron"

    def __init__(self, model: Path):
        import os
        from importlib.metadata import version

        folder = model.resolve() / "docling-project--docling-layout-heron"
        for name, expected in HERON_FILES.items():
            with (folder / name).open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    raise ValueError("Expected the pinned Docling Heron files")
        os.environ.update(
            HF_HUB_OFFLINE="1",
            HF_HUB_DISABLE_TELEMETRY="1",
            TOKENIZERS_PARALLELISM="false",
        )
        from docling.datamodel.accelerator_options import (
            AcceleratorDevice,
            AcceleratorOptions,
        )
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        options = PdfPipelineOptions(
            artifacts_path=model.resolve(),
            do_ocr=False,
            do_table_structure=False,
            enable_remote_services=False,
            accelerator_options=AcceleratorOptions(
                num_threads=4, device=AcceleratorDevice.CPU
            ),
        )
        self.converter = DocumentConverter(
            allowed_formats=[InputFormat.PDF],
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)},
        )
        self.converter.initialize_pipeline(InputFormat.PDF)
        self.settings = {
            "model_sha256": HERON_FILES["model.safetensors"],
            "docling": version("docling"),
            "torch": version("torch"),
            "device": "cpu",
            "threads": 4,
            "ocr": False,
            "table_structure": False,
        }

    def predict(self, source):
        from io import BytesIO

        from docling.datamodel.base_models import ConversionStatus, DocumentStream
        from docling_core.types.doc.document import ContentLayer

        result = self.converter.convert(
            DocumentStream(name="paper.pdf", stream=BytesIO(source))
        )
        if result.status != ConversionStatus.SUCCESS:
            raise ValueError("Partial Docling conversion")
        doc = result.document
        pages = [[] for _ in doc.pages]
        for order, (item, _) in enumerate(
            doc.iterate_items(included_content_layers=set(ContentLayer))
        ):
            for ref in item.prov:
                size = doc.pages[ref.page_no].size
                box = ref.bbox.to_top_left_origin(page_height=size.height)
                pages[ref.page_no - 1].append(
                    region(
                        (box.l, box.t, box.r, box.b),
                        size.width,
                        size.height,
                        order,
                        item.label.value,
                    )
                )
        return pages
