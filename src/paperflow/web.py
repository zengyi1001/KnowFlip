import json
import re
import secrets
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from flask import Flask, Response, render_template, request

from . import ConversionError, arxiv
from .mobile import Layout
from .parser import MAX_BYTES
from .profile import Profile
from .report import html_report, summary
from .study import StudyOptions

app = Flask(__name__)
app.config["ENABLE_CONCISE"] = False
app.config["MAX_CONTENT_LENGTH"] = MAX_BYTES
slots = threading.BoundedSemaphore(2)
imports = threading.BoundedSemaphore(2)
lock = threading.Lock()
documents = {}
TTL = 900


def worker(source, options):
    if not slots.acquire(blocking=False):
        raise ConversionError("转换任务较多，请稍后再试。")
    try:
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "result"
            # Preferences may contain private terminology. Avoid process command lines.
            output.with_suffix(".settings").write_text(
                json.dumps(options), encoding="utf8"
            )
            process = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "paperflow.worker",
                    str(output),
                ],
                input=source,
                timeout=310 if options.get("dsh") else 90,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            if process.returncode == 2 and output.with_suffix(".error").is_file():
                raise ConversionError(output.with_suffix(".error").read_text())
            if process.returncode:
                raise ConversionError("文档处理失败，请检查 PDF 或拆分后重试。")
            if "page" in options:
                return output.read_bytes()
            manifest = json.loads(output.read_text())
            return (
                {
                    name: (output.with_suffix("." + name).read_bytes(), pages)
                    for name, pages in manifest["pages"].items()
                },
                manifest["counts"],
                manifest["report"],
            )
    except subprocess.TimeoutExpired as exc:
        raise ConversionError("处理超时，请拆分后重试。") from exc
    finally:
        slots.release()


def discard(key):
    with lock:
        entry = documents.pop(key, None)
        if entry:
            entry[1].cancel()


@app.after_request
def protect(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    )
    return response


@app.errorhandler(ConversionError)
def invalid(error):
    return {"error": str(error)}, 422


@app.errorhandler(413)
def too_large(error):
    return {"error": "文件超过 25 MB，请压缩或拆分后重试。"}, 413


@app.get("/")
def index():
    return render_template(
        "index.html",
        concise=app.config["ENABLE_CONCISE"],
        preview_minutes=TTL // 60,
    )


@app.post("/api/import/arxiv")
def import_arxiv():
    # JSON only: a cross-origin HTML form must not be able to initiate a download.
    request.max_content_length = 8192
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ConversionError("请输入 arXiv 论文链接。")
    if not imports.acquire(blocking=False):
        return {"error": "正在下载其他论文，请稍后重试。"}, 503
    try:
        name, data = arxiv.download(payload.get("url"))
        return Response(
            data,
            mimetype="application/octet-stream",
            headers={"Content-Disposition": "attachment", "X-Paper-Name": name},
        )
    finally:
        imports.release()


@app.post("/api/convert")
def generate():
    if not app.config["ENABLE_CONCISE"] and request.args.get("concise") == "1":
        raise ConversionError("该版本暂不可用，请刷新工作台后重试。")
    settings = {}
    if request.mimetype == "multipart/form-data":
        request.max_content_length = MAX_BYTES + 256 * 1024
        try:
            settings = json.loads(request.form.get("profile", "{}"))
        except (ValueError, RecursionError) as exc:
            raise ConversionError("学习设置格式无效。") from exc
        Profile.parse(settings)
        if not app.config["ENABLE_CONCISE"]:
            # An older open tab may still submit editing preferences.
            for key in ("compression", "fold", "keep", "omit"):
                settings.pop(key, None)
        upload = request.files.get("document")
        if not upload and request.args.get("sample") != "1":
            raise ConversionError("请选择 PDF 文件。")
        source = upload.read(MAX_BYTES + 1) if upload else b""
    elif request.mimetype == "application/pdf":
        source = request.get_data()
    else:
        raise ConversionError("请选择 PDF 文件。")
    if any(
        request.args.get(name, "0") not in ("0", "1")
        for name in ("originals", "sample", *vars(StudyOptions()))
    ):
        raise ConversionError("排版参数无效。")
    try:
        layout = Layout(
            int(request.args.get("size", 13)),
            float(request.args.get("spacing", 1.65)),
            request.args.get("originals", "1") == "1",
        )
    except ValueError as exc:
        raise ConversionError("排版参数无效。") from exc
    sample = request.args.get("sample") == "1"
    study = {name: request.args.get(name) == "1" for name in vars(StudyOptions())}
    ocr = request.args.get("ocr") or None
    if ocr not in (None, "eng", "chi_sim", "eng+chi_sim"):
        raise ConversionError("OCR 语言无效。")
    model = None
    key = request.headers.get("X-PaperFlow-AI")
    if key and any(study.values()):
        path = app.config.get("DSH_SOCKET")
        if not path or not re.fullmatch("[a-f0-9]{32}", key) or study["concise"]:
            raise ConversionError("请在 DSH 工作台中使用模型学习功能。")
        model = {"path": path, "key": key}
    requires_model = bool(
        app.config.get("DSH_SOCKET")
        and not model
        and (study["summaries"] or study["flashcards"])
    )
    if requires_model:
        study["summaries"] = study["flashcards"] = False
    outputs, counts, report = worker(
        source,
        {
            **vars(layout),
            "profile": settings,
            "sample": sample,
            "study": study,
            "ocr": ocr,
            **({"dsh": model} if model else {}),
        },
    )
    encoded = json.dumps(report, ensure_ascii=False).encode()
    key = cache_document(outputs, encoded)
    if not key:
        return {"error": "工作台缓存已满，请关闭旧预览后重试。"}, 503
    return {
        "id": key,
        "counts": counts,
        "quality": summary(report),
        "requires_model": requires_model,
        "model": report.get("models", {}).get("dsh"),
        "pages": outputs["reading"][1],
        "editions": {name: count for name, (_, count) in outputs.items()},
    }


def cache_document(outputs, encoded):
    key = secrets.token_urlsafe(24)
    expiry = threading.Timer(TTL, discard, args=(key,))
    with lock:
        if (
            sum(
                len(data)
                for bundle, _, _ in documents.values()
                for data, _ in bundle.values()
            )
            + sum(len(entry[2]) for entry in documents.values())
            + len(encoded)
            + sum(len(data) for data, _ in outputs.values())
            > 256 * 1024**2
            or len(documents) >= 100
        ):
            return None
        documents[key] = (outputs, expiry, encoded)
    expiry.daemon = True
    expiry.start()
    return key


@app.post("/api/reopen")
def reopen():
    """Restore only rendered copies for preview. No source, profile or LLM."""
    request.max_content_length = 65 * 1024**2
    if (
        request.mimetype != "multipart/form-data"
        or request.headers.get("X-Document") != "snapshot"
    ):
        raise ConversionError("请选择本地项目。")
    outputs = {}
    total = 0
    for name in ("reading", "flashcards", "concise"):
        upload = request.files.get(name)
        if upload is None:
            continue
        count = request.form.get(name, type=int)
        data = upload.read()
        total += len(data)
        if (
            not count
            or not 1 <= count <= 10000
            or not data.startswith(b"%PDF-")
            or total > 64 * 1024**2
            or (name == "concise" and not app.config["ENABLE_CONCISE"])
        ):
            raise ConversionError("项目文件无效，请重新导入原论文。")
        outputs[name] = (data, count)
    if "reading" not in outputs:
        raise ConversionError("项目缺少阅读版。")
    key = cache_document(outputs, b"")
    if not key:
        return {"error": "工作台缓存已满，请稍后重试。"}, 503
    return {"id": key}


@app.delete("/api/document")
def remove():
    discard(request.headers.get("X-Document"))
    return "", 204


@app.get("/api/document")
@app.get("/api/document/<int:page>")
def document(page=None):
    key = request.headers.get("X-Document")
    with lock:
        entry = documents.get(key)
    if not entry:
        return {"error": "预览已过期，请重新生成。"}, 404
    name = request.args.get("edition", "reading")
    if name not in entry[0]:
        return {"error": "该版本未生成，请检查学习选项。"}, 404
    data, count = entry[0][name]
    if page is None:
        return Response(
            data,
            mimetype="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="ReadPetal-{name}.pdf"'
            },
        )
    if not 1 <= page <= count:
        return {"error": "页码超出范围。"}, 404
    settings = {"page": page}
    if not entry[2]:
        settings["snapshot"] = count
    if "crop" in request.args and not entry[2]:
        digest = request.args.get("digest", "")
        index = request.args.get("crop", type=int)
        if not index or index < 1 or not re.fullmatch("[0-9a-f]{32}", digest):
            return {"error": "原图信息无效。"}, 404
        settings.update(crop=index, digest=digest)
    elif "crop" in request.args:
        index = request.args.get("crop", type=int)
        meta = json.loads(entry[2])["outputs"][name]
        crops = meta.get("crop_areas", {}).get(str(page), ())
        if index is None or not 1 <= index <= len(crops):
            return {"error": "本页没有该图像，请重新选择。"}, 404
        settings.update(crop=index, digest=crops[index - 1]["digest"])
    image = worker(data, settings)
    return Response(image, mimetype="image/png")


@app.get("/api/quality")
def quality():
    with lock:
        entry = documents.get(request.headers.get("X-Document"))
    if not entry or not entry[2]:
        return {"error": "报告已过期，请重新生成。"}, 404
    fmt = request.args.get("format", "json")
    if fmt not in ("json", "html"):
        return {"error": "报告格式无效。"}, 400
    body = entry[2] if fmt == "json" else html_report(json.loads(entry[2]))
    return Response(
        body,
        mimetype="application/json" if fmt == "json" else "text/html",
        headers={
            "Content-Disposition": f'attachment; filename="ReadPetal-quality.{fmt}"'
        },
    )
