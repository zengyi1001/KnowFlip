"""Optional end-to-end checks for a local KnowFlip server."""

import argparse
import shutil
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

import pymupdf as pdf
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from paperflow.sample import example

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--port", type=int)
launch = parser.add_mutually_exclusive_group()
launch.add_argument(
    "--isolated",
    action="store_true",
    help="Start a temporary standalone workbench on a free loopback port",
)
launch.add_argument(
    "--dsh",
    action="store_true",
    help="Launch an isolated DSH for the duration of the check",
)
parser.add_argument(
    "--experimental-concise",
    action="store_true",
    help="Exercise the hidden editor on an isolated test server",
)
parser.add_argument("--screenshots", type=Path)
args = parser.parse_args()
if args.experimental_concise and not args.isolated:
    parser.error("--experimental-concise requires --isolated")
if args.port is None:
    args.port = 3198 if args.dsh else 3000
if args.screenshots:
    args.screenshots.mkdir(exist_ok=True, parents=True)
errors = []


def capture(page, name):
    if args.screenshots:
        page.screenshot(path=args.screenshots / name)


@contextmanager
def workbench():
    if args.isolated:
        from werkzeug.serving import make_server

        from paperflow.web import app

        if args.experimental_concise:
            app.config["ENABLE_CONCISE"] = True
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}/", None
            finally:
                server.shutdown()
                thread.join(timeout=5)
        return
    root = f"http://127.0.0.1:{args.port}/"
    if not args.dsh:
        yield root, None
        return
    # Only use the entry URL issued by the test host started here.
    # Keep it in memory and out of screenshots, logs, and command arguments.
    child = subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).with_name("dsh_local.py")),
            "serve",
            "--no-open",
            "--port",
            str(args.port),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    timeout = threading.Timer(45, child.terminate)
    timeout.start()
    try:
        for line in child.stdout:
            _, sep, entry = line.strip().partition(": ")
            if sep and entry.startswith(root + "?"):
                timeout.cancel()
                yield root + "readpetal/", entry
                return
        raise RuntimeError("DSH did not provide a browser entry")
    finally:
        timeout.cancel()
        child.terminate()
        child.wait(timeout=20)
        child.stdout.close()


with workbench() as (url, entry), sync_playwright() as pw:
    b = pw.chromium.launch(
        executable_path=pw.chromium.executable_path
        if Path(pw.chromium.executable_path).exists()
        else shutil.which("chromium")
    )
    p = b.new_page(viewport={"width": 1320, "height": 880}, accept_downloads=True)
    p.on("pageerror", lambda error: errors.append(error))
    p.set_default_timeout(15000)
    if entry:
        assert p.request.get(url, max_redirects=0).status == 401, (
            "DSH route must require login"
        )
        try:
            response = p.goto(entry, wait_until="domcontentloaded")
            assert response.ok
        except PlaywrightError:
            raise RuntimeError("DSH browser startup failed") from None
    conversions = []
    p.on(
        "request",
        lambda req: conversions.append(req.url) if "/api/convert?" in req.url else None,
    )
    assert p.goto(url).ok

    def done():
        p.wait_for_selector(".sheet:not([hidden])")
        p.wait_for_selector("#loading[hidden]", state="attached")

    def click(s):
        p.locator(s).first.click()

    def check_width():
        assert p.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert p.evaluate(
            '[...document.querySelectorAll("dialog[open]")].every(x=>x.scrollWidth<=x.clientWidth+2)'
        )

    def intro():
        assert p.is_visible("#link-import") and p.is_visible("#paper-url")
        assert p.is_visible("#comparison") and p.is_hidden("#download")
        assert not p.locator("#quality-open, #quality").count()
        assert p.is_hidden(".tools") and p.is_hidden(".canvas")
        assert p.is_hidden("#loading") and p.is_hidden("#reader-bar")
        assert "原创双栏样稿" in p.inner_text("#comparison")
        assert p.locator("#comparison figcaption").all_inner_texts() == [
            "双栏示例",
            "手机单栏版",
        ]
        assert p.locator("#comparison img").evaluate_all(
            """imgs => imgs.length === 2 && imgs.every(img => img.complete && img.alt
                && img.naturalWidth === Number(img.getAttribute('width'))
                && img.naturalHeight === Number(img.getAttribute('height')))
                && Math.abs(imgs[0].height - imgs[1].height) <= 1"""
        )

    for w in [320, 390, 840, 1000, 1320]:
        p.set_viewport_size({"width": w, "height": 880})
        intro()
        check_width()
        assert p.locator("#comparison").evaluate(
            "el => el.clientWidth >= el.scrollWidth && el.clientHeight >= el.scrollHeight"
        )
        if w == 1320:
            capture(p, "comparison.png")
        if w in (320, 1320):
            click('[data-dialog="privacy"]')
            notice = p.inner_text("#privacy")
            assert "运行 KnowFlip 的设备" in notice and "本机处理" not in notice
            assert "arXiv" in notice
            if args.dsh:
                assert "使用 DSH 默认模型" in notice and "云端" in notice
                assert not p.is_checked("#use-model")
            else:
                assert (
                    "不调用大语言模型" in notice and not p.locator("#use-model").count()
                )
            assert ("实验性语义精简" in notice) == args.experimental_concise
            check_width()
            p.keyboard.press("Escape")
            for side in ("双栏示例", "手机单栏版"):
                opener = p.get_by_role("button", name="放大查看" + side)
                opener.focus()
                p.keyboard.press("Enter")
                assert p.inner_text("#detail-heading") == side
                assert p.is_hidden("#detail-compare") and p.is_hidden("#detail-nav")
                assert p.is_visible("#detail-image")
                assert p.get_attribute("#detail-image", "src") == opener.locator(
                    "img"
                ).evaluate("img => img.src")
                p.keyboard.press("+")
                assert p.inner_text("#detail-fit") == "150%"
                check_width()
                p.keyboard.press("Escape")
                assert opener.evaluate("el => document.activeElement === el")
    phone = p.get_by_role("button", name="放大查看手机单栏版")
    box = phone.bounding_box()
    phone.click(position={"x": box["width"] / 2, "y": box["height"] * 0.78})
    assert p.locator("#detail-scroll").evaluate(
        "el => el.scrollTop + el.clientHeight >= el.scrollHeight * 0.83"
    )
    click("#detail .dismiss")
    # No live downloads in CI. Exercise the real service for invalid input,
    # then substitute one synthetic source while keeping conversion real.
    endpoint = "**/api/import/arxiv"
    invalid = "https://example.com/paper.pdf"
    p.fill("#paper-url", invalid)
    p.press("#paper-url", "Enter")
    p.wait_for_selector("#error:visible")
    assert invalid == p.input_value("#paper-url")
    assert "arXiv" in p.inner_text("#error")
    link = "https://arxiv.org/abs/2505.13975v2"
    p.fill("#paper-url", link + "?tracking=1#page=2")
    assert p.is_hidden("#error")
    waiting = []
    p.route(endpoint, lambda route: waiting.append(route), times=1)
    with p.expect_request(endpoint):
        click("#link-import button")
    p.wait_for_selector("#link-progress:visible")
    assert p.inner_text("#link-import button") == "取消"
    click("#link-import button")
    assert p.is_hidden("#link-progress")
    waiting[0].abort()
    intro()
    assert not conversions
    imports = []

    def synthetic_import(route):
        imports.append(route.request.post_data_json)
        route.fulfill(
            content_type="application/octet-stream",
            headers={"X-Paper-Name": "2505.13975v2.pdf"},
            body=example(),
        )

    p.route(endpoint, synthetic_import)
    p.press("#paper-url", "Enter")
    done()
    assert p.inner_text("#filename") == "2505.13975v2.pdf"
    assert p.is_hidden("#link-import")
    p.locator('input[name=size][value="15"]').focus()
    p.keyboard.press("Space")
    done()
    assert len(conversions) == 2 and imports == [{"url": link}]
    click("#remove")
    intro()
    assert not p.input_value("#paper-url")
    p.unroute(endpoint)
    conversions.clear()
    print("arXiv validation, cancellation, import and local reflow passed")
    for size in ["15", "13"]:
        p.locator(f'input[name=size][value="{size}"]').focus()
        p.keyboard.press("Space")
    click("[aria-controls=study]")
    click("#tune")
    p.fill("#glossary", "星系=示例词条")
    click("#tuning .primary")
    click("[aria-controls=layout]")
    intro()
    assert not conversions
    p.set_input_files(
        "#file",
        {"name": "paper.pdf", "mimeType": "application/pdf", "buffer": example()},
    )
    done()
    assert len(conversions) == 1 and "sample=1" not in conversions[0]
    assert p.is_hidden("#comparison") and p.is_visible("#download")
    assert p.inner_text("#action") == "下载阅读版 PDF"
    click("[aria-controls=study]")
    click("#tune")
    assert p.input_value("#glossary") == "星系=示例词条"
    p.keyboard.press("Escape")
    click("[aria-controls=layout]")
    click("#save-project")
    p.get_by_text("项目已保存", exact=True).wait_for()
    with p.expect_response("**/api/convert?*"):
        click("#regenerate")
    done()
    p.wait_for_selector("#save-project:enabled")
    click("#projects-open")
    p.wait_for_selector("#project-list article:nth-child(2)")
    p.fill("#project-search", "notfound")
    p.get_by_text("没有匹配的项目。").wait_for()
    p.fill("#project-search", "paper")
    p.locator("#project-list article").last.locator("button").first.click()
    p.wait_for_selector("#projects", state="hidden")
    done()
    assert len(conversions) == 2
    if args.dsh:
        assert not p.is_checked("#use-model")
    click("#projects-open")
    p.fill("#project-search", "paper.pdf")
    p.locator("#project-list article").filter(has_text="已保存").locator(
        ".danger"
    ).click()
    p.get_by_text("确认删除", exact=True).click()
    p.wait_for_selector("#project-list article:nth-child(2)", state="hidden")
    p.keyboard.press("Escape")
    print("project save, regenerate, search, reopen and delete passed")
    print("fixed comparison, deferred settings and upload passed")
    # A failed transfer must leave the same conversion available.
    p.route("**/api/document?edition=reading", lambda route: route.abort(), times=1)
    click("#download")
    p.wait_for_selector("#download-error:visible")
    assert p.is_visible(".sheet") and p.is_enabled("#download")
    with p.expect_download() as retry:
        click("#download")
    assert retry.value.path().read_bytes().startswith(b"%PDF")
    assert p.is_hidden("#download-error")
    p.route("**/api/document/2?edition=reading", lambda route: route.abort(), times=1)
    click("#next")
    p.wait_for_selector("#retry-page:visible")
    assert p.is_enabled("#download") and not p.locator("#quality-open").count()
    assert p.locator("#retry-page").evaluate("el => el === document.activeElement")
    p.keyboard.press("Enter")
    done()
    assert p.locator("#number").inner_text().startswith("2 /")
    click("#prev")
    done()
    print("page and download recovery passed")
    # Exercise the same generated crop in both a narrow viewport and a modal.
    p.set_viewport_size({"width": 320, "height": 720})
    p.locator(".crop-link").first.focus()
    p.keyboard.press("Enter")
    p.wait_for_selector("#detail-image:visible")
    assert p.locator("#detail-image").evaluate("img => img.naturalWidth > 1000")
    check_width()
    p.keyboard.press("+")
    p.keyboard.press("+")
    assert p.locator("#detail-fit").inner_text() == "200%"
    assert p.locator("#detail-scroll").evaluate("el => el.scrollWidth > el.clientWidth")
    check_width()
    capture(p, "detail-phone.png")
    p.keyboard.press("Escape")
    p.wait_for_selector("#detail", state="hidden")
    assert p.locator(".crop-link").first.evaluate("el => document.activeElement === el")
    p.route("**/api/document/*?*crop=1*", lambda route: route.abort(), times=1)
    click("#magnify")
    p.wait_for_selector("#detail-retry:visible")
    click("#detail-retry")
    p.wait_for_selector("#detail-image:visible")
    click("#detail-compare")
    done()
    assert p.locator("#compare").inner_text() == "返回正文"
    assert p.is_hidden("#magnify")
    click("#back-jump")
    done()
    assert p.locator("#number").inner_text().startswith("1 /")
    assert p.is_visible("#magnify")
    p.set_viewport_size({"width": 1320, "height": 880})
    print("crop detail, keyboard zoom, retry and source return passed")
    click("[aria-controls=study]")
    if not args.experimental_concise:
        assert not p.locator(
            "[name=concise], [data-edition=concise], #compression, #fold, [data-section=cuts], #restore"
        ).count()
        assert p.locator("#study [role=switch][name]").count() == 3
        capture(p, "study.png")
        p.focus("[name=summaries]")
        p.keyboard.press("Tab")
        assert p.locator("[name=flashcards]").evaluate(
            "el => el === document.activeElement"
        )
    click("#tune")
    p.fill("#glossary", "invalid")
    click("#tuning .primary")
    assert p.locator("#profile-error").inner_text()
    p.fill("#glossary", "星系=由许多恒星组成的天体系统\ndeep learning=深度学习")
    if args.experimental_concise:
        p.select_option("#compression", "focus")
    click("#tuning .primary")
    done()
    extra = ["flashcards"]
    if args.experimental_concise:
        extra.insert(0, "concise")
    for k in ("vocabulary", "summaries", *extra):
        p.focus("input[name=" + k + "]")
        p.keyboard.press("Space")
    click("#apply")
    if args.dsh:
        done()
        assert not p.is_checked("#use-model")
        assert "开启「使用 DSH 默认模型」" in p.inner_text("#report")
        assert p.is_hidden("[data-edition=flashcards]")
        print("disabled model keeps the reading edition without extractive fallbacks")
    else:
        p.wait_for_selector("[data-edition=flashcards][aria-pressed=true]:visible")
        done()
        click("#practice")
        done()
        # Complete the keypress before the error handler moves focus to Retry.
        # A synchronous abort can deliver Space-up to the newly focused button.
        answer = "**/api/document/2?edition=flashcards"
        pending = []
        p.route(answer, pending.append, times=1)
        with p.expect_request(answer):
            p.keyboard.press("Space")
        p.wait_for_selector("#loading:not([hidden])", state="attached")
        assert len(pending) == 1
        pending[0].abort()
        p.wait_for_selector("#retry-page:visible")
        click("#retry-page")
        done()
        assert p.locator("#number").inner_text().startswith("2 /")
        p.keyboard.press("1")
        done()
        assert p.locator("#number").inner_text().startswith("3 /")
        p.keyboard.press("Space")
        done()
        p.keyboard.press("3")
        done()
        print("practice", p.locator("#progress").inner_text())
        click("#end-drill")
        click("#browse")
        with p.expect_download() as download:
            click("#download-list")
        assert download.value.suggested_filename.endswith("Anki.tsv")
        tsv = download.value.path().read_text(encoding="utf-8")
        assert len(tsv.splitlines()) > 0 and all(
            row.count("\t") == 1
            and "___" not in row
            and "？\t" in row
            and "原文第" in row
            for row in tsv.splitlines()
        )
        p.keyboard.press("Escape")
        click("[data-edition=reading]")
        done()
    capture(p, "sample-next.png")
    click("#browse")
    click("[data-section=terms]")

    p.locator("#library-list").get_by_text("由许多恒星组成的天体系统").first.wait_for()
    if args.dsh:
        assert p.is_hidden("[data-section=summaries]")
    else:
        click("[data-section=summaries]")
    capture(p, "quotes.png")
    for w in (375, 320, 850):
        p.set_viewport_size({"width": w, "height": 800})
        check_width()
        if w == 375:
            capture(p, "quotes-phone.png")
    click(
        "#library-list article button"
        if args.dsh
        else "#library-list article button:nth-of-type(2)"
    )
    done()
    print("jump", p.locator("#number").inner_text())
    click("#back-jump")
    done()
    click("#number")
    p.fill("#target-page", "2")
    click("#goto button")
    done()
    assert p.locator("#number").inner_text().startswith("2 /")
    if not args.dsh:
        click(
            "[data-edition=concise]"
            if args.experimental_concise
            else "[data-edition=reading]"
        )
        done()
    click("#browse")

    p.keyboard.press("Escape")
    p.set_viewport_size({"width": 320, "height": 720})
    check_width()
    click("#compare")
    done()
    assert p.inner_text("#compare") == "返回正文"
    click("#back-jump")
    done()
    if args.experimental_concise:
        assert (
            p.locator("[data-edition=concise]").get_attribute("aria-pressed") == "true"
        )
        click("#browse")
        click("#library-list input")
        p.route("**/api/convert?*", lambda route: route.abort(), times=1)
        click("#restore")
        p.get_by_text("原版本和勾选已保留", exact=False).wait_for()
        assert p.locator("#library-list input").first.is_checked()
        assert p.is_enabled("#restore")
        check_width()
        capture(p, "restore-retry.png")
        click("#restore")
        p.wait_for_selector("#library", state="hidden")
        done()
        assert "没有删句" in p.locator("#report").inner_text()
        assert "恢复原句" not in p.inner_text("#report")
    click("#tune")
    p.set_viewport_size({"width": 320, "height": 700})
    check_width()
    capture(p, "pref-phone.png")
    p.keyboard.press("Escape")
    check_width()
    print("end", p.locator("#report").inner_text())
    p.set_viewport_size({"width": 1320, "height": 880})
    with p.expect_download() as download:
        click("#download")
    document = download.value.path()
    assert document.read_bytes().startswith(b"%PDF")
    p.set_input_files(
        "#file",
        {
            "name": "test.pdf",
            "mimeType": "application/pdf",
            "buffer": document.read_bytes(),
        },
    )
    done()
    click("#tune")
    assert not p.input_value("#glossary")
    p.keyboard.press("Escape")
    for k in extra:
        p.focus("input[name=" + k + "]")
        p.keyboard.press("Space")
    assert p.is_visible("#pending") and p.is_disabled("#download")
    click("#apply")
    done()
    assert p.is_hidden("#pending") and p.is_enabled("#download")
    assert p.is_hidden("[data-edition=flashcards]") and p.is_hidden(
        "[data-edition=concise]"
    )
    print("upload, new document isolation and batch settings passed")
    with pdf.open() as doc:
        first = doc.new_page()
        first.insert_text((36, 62), "Contents", fontsize=18)
        first.insert_text((36, 110), "1. Fieldwork . . . . . . . 2")
        first.insert_text((36, 148), "2. Results . . . . . . . 3")
        for title in ("1. Fieldwork", "2. Results"):
            target = doc.new_page()
            target.insert_text((36, 56), title, fontsize=18)
            target.insert_text(
                (36, 115), "The observations cover each of the four regions."
            )
        p.set_input_files(
            "#file",
            {
                "name": "contents.pdf",
                "mimeType": "application/pdf",
                "buffer": doc.tobytes(),
            },
        )
    p.set_viewport_size({"width": 375, "height": 812})
    destination = p.get_by_role(
        "button", name="跳转到「2. Results」第 3 页", exact=True
    )
    destination.wait_for()
    done()
    check_width()
    assert destination.bounding_box()["height"] >= 24
    p.focus(".scroller")
    p.keyboard.press("Tab")
    p.keyboard.press("Tab")
    assert destination.evaluate(
        "el => el.matches(':focus-visible') && getComputedStyle(el).outlineStyle !== 'none'"
    )
    capture(p, "contents-phone.png")
    p.keyboard.press("Enter")
    done()
    assert p.locator("#number").inner_text().startswith("3 /")
    click("#back-jump")
    destination.wait_for()
    done()
    assert p.locator("#number").inner_text().startswith("1 /")
    p.set_viewport_size({"width": 1320, "height": 880})
    destination.click()
    done()
    assert p.locator("#number").inner_text().startswith("3 /")
    print("contents keyboard, back and click passed")
    with pdf.open() as doc:
        for name in ("east", "west"):
            leaf = doc.new_page()
            leaf.insert_text(
                (50, 95), f"The {name} bank was observed during the winter season."
            )
        leaf.draw_rect((40, 165, 422, 245))
        leaf.draw_line((200, 165), (200, 245))
        leaf.insert_text((70, 205), "Samples")
        leaf.insert_text((255, 205), "35")
        p.set_input_files(
            "#file",
            {
                "name": "adjacent.pdf",
                "mimeType": "application/pdf",
                "buffer": doc.tobytes(),
            },
        )
    p.set_viewport_size({"width": 320, "height": 760})
    p.wait_for_selector("#compare-lower:visible")
    done()
    check_width()
    p.locator("#compare-lower").scroll_into_view_if_needed()
    upper, lower = (
        p.locator(sel).bounding_box() for sel in ("#compare", "#compare-lower")
    )
    assert upper["y"] == lower["y"] and min(upper["height"], lower["height"]) >= 44
    capture(p, "adjacent-phone.png")
    click("#compare-lower")
    done()
    assert p.locator("#number").inner_text() == "4 / 4"
    click("#compare")
    done()
    assert p.locator("#number").inner_text() == "1 / 4"
    p.get_by_role("button", name="查看 PDF 放大页").focus()
    p.keyboard.press("Enter")
    done()
    assert p.locator("#number").inner_text() == "2 / 4"
    check_width()
    capture(p, "sheet-phone.png")
    click("#compare")
    done()
    assert p.locator("#number").inner_text() == "1 / 4"
    click("#magnify")
    p.wait_for_selector("#detail-image:visible")
    assert p.locator("#detail-origin").inner_text() == "原文第 2 页"
    p.keyboard.press("Escape")
    p.get_by_role("button", name="对照上段原文第 1 页").focus()
    p.keyboard.press("Enter")
    done()
    assert p.locator("#number").inner_text() == "3 / 4"
    print("adjacent pages, both footer links, lower crop and return passed")
    with pdf.open() as doc:
        leaf = doc.new_page()
        for i, text in enumerate(
            (
                "1 Climate",
                "1.1 River basins",
                "We measured seasonal flooding in seven regions.",
                "Section 1.2 reviews river basins.",
                "1.2 Sampling sites",
                "This section reviews river basins (Section 1.1).",
                "All surveyors recorded rainfall every morning.",
                "The difference was limited to the dry season.",
            )
        ):
            leaf.insert_text(
                (40, 48 + 30 * i), text, fontsize=17 if text.startswith("1") else 11
            )
        # A standalone rule produces a source warning even without the editor.
        leaf.draw_line((40, 300), (300, 300))
        p.set_input_files(
            "#file",
            {
                "name": "climate.pdf",
                "mimeType": "application/pdf",
                "buffer": doc.tobytes(),
            },
        )
    done()
    if args.experimental_concise:
        click("#tune")
        p.select_option("#compression", "semantic")
        click("#tuning .primary")
        done()
        p.focus("input[name=concise]")
        p.keyboard.press("Space")
        click("#apply")
        p.wait_for_selector("[data-edition=concise][aria-pressed=true]:visible")
        done()
        assert p.evaluate("result.quality.semantic.includes('本地模型')")
        check_width()
        click("#browse")
        p.focus(".cut-basis summary")
        p.keyboard.press("Enter")
        assert p.locator(".cut-basis[open] p").count() == 3
        p.fill("#query", "Sampling sites")
        assert p.locator(".cut-basis[open] p").count() == 3
        check_width()
        capture(p, "cuts-phone.png")
        click(".cut-basis button")
        done()
        assert p.locator("#compare").inner_text() == "返回正文"
        print("cut evidence, search, keyboard disclosure and source jump passed")
    # A source warning has no valid jump target when the appendix is off.
    click("[aria-controls=layout]")
    p.focus("input[name=originals]")
    p.keyboard.press("Space")
    done()
    assert not p.evaluate("result.quality.reading_appendix")
    assert p.is_hidden("#compare") and p.is_hidden("#compare-lower")
    # An expired conversion requires a fresh request instead of an endless retry.
    p.route(
        "**/api/document?edition=*",
        lambda route: route.fulfill(
            status=404, json={"error": "预览已过期，请重新生成。"}
        ),
        times=1,
    )
    click("#download")
    p.wait_for_selector("#error:visible")
    assert p.inner_text("#action") == "重新生成" and p.is_hidden("#retry-page")
    click("#download")
    done()
    assert p.is_hidden("#error")
    print("source warnings without appendix and expired conversion recovery passed")
    if args.experimental_concise:
        with pdf.open() as doc:
            leaf = doc.new_page(width=660, height=720)
            for i, text in enumerate(
                (
                    "1. River systems",
                    "We measured seasonal flooding in seven regions.",
                    "The coastal drainage network spans the entire region.",
                    "The coastal drainage network is explained below.",
                    "For example, the coastal drainage network includes marshes and ponds.",
                    "Flooding rose by 12 percent in the coastal drainage network.",
                    "The main result applies only to coastal catchments.",
                    "The coastal drainage network joins three isolated river basins.",
                )
            ):
                leaf.insert_text((36, 50 + 30 * i), text, fontsize=17 if not i else 11)
            p.set_input_files(
                "#file",
                {
                    "name": "rivers.pdf",
                    "mimeType": "application/pdf",
                    "buffer": doc.tobytes(),
                },
            )
        done()
        click("[aria-controls=study]")
        click("#tune")
        p.select_option("#compression", "focus")
        click("#tuning .primary")
        done()
        click("[data-edition=concise]")
        done()
        click("#browse")
        p.locator('input[name="omit"]').first.check()
        assert "删去 1 句" in p.inner_text("#restore")
        click(".cut-basis summary")
        for w in (320, 390, 850):
            p.set_viewport_size({"width": w, "height": 790})
            check_width()
            if w == 390:
                capture(p, "review-phone.png")
        click("#restore")
        p.wait_for_selector("#library", state="hidden")
        done()
        click("#browse")
        p.locator('input[name="keep"]').first.check()
        assert "手动删去" in p.inner_text("#library-list")
        click("#restore")
        p.wait_for_selector("#library", state="hidden")
        done()
        assert "没有删句" in p.inner_text("#report")
        print("review, apply and restore a source-bound sentence passed")
    count = len(conversions)
    click("#remove")
    intro()
    assert len(conversions) == count
    assert not p.locator("#paper").get_attribute("src")
    # Intercept only platform retrieval. Keep real conversion, links and preview.
    p.reload()
    p.set_viewport_size({"width": 390, "height": 810})
    incoming = []
    video = "https://www.youtube.com/watch?v=ABCDEFGHIJK"

    def fake_share(route):
        incoming.append(route.request.post_data_json)
        route.fulfill(status=202, json={"job": "offline"})

    origin = "字幕"

    def fake_job(route):
        if route.request.method == "DELETE":
            route.fulfill(status=204)
            return
        route.fulfill(
            json={
                "url": video,
                "title": "公开课",
                "origin": origin,
                "lines": [[3, "先观察现象，再讨论原因。"], [65, "A second point."]],
            }
        )

    p.route("**/api/import/share", fake_share)
    p.route("**/api/import/job", fake_job)
    outer = p
    p.fill("#paper-url", "保留论文输入")
    click("#media-tab")
    p.wait_for_selector("#media-space:visible")
    child = p.locator("#media-space").content_frame
    child.locator("#paper-url").wait_for()
    p = outer.frame(url="**/?workspace=media")
    assert p and p.is_hidden("#drop")
    p.fill("#paper-url", "分享课程 " + video + " 一起来看！")
    p.press("#paper-url", "Enter")
    done()
    check_width()
    assert incoming == [{"url": video, "episode": None}]
    assert p.is_hidden("#ocr") and p.is_visible("#media-hint")
    p.wait_for_selector("#source-links a")
    assert p.locator("#source-links a").first.get_attribute("href") == video + "&t=3s"
    with outer.expect_download() as text_file:
        click("#transcript-download")
    assert "[0:03] 先观察现象" in text_file.value.path().read_text()
    click("#save-project")
    p.wait_for_selector("#save-status:visible")
    outer.click("#paper-tab")
    assert outer.input_value("#paper-url") == "保留论文输入"
    outer.click("#projects-open")
    outer.locator("#project-list article").filter(has_text="公开课").first.get_by_text(
        "打开", exact=True
    ).click()
    outer.wait_for_selector("#media-space:visible")
    done()
    click("#regenerate")
    done()
    assert len(incoming) == 1
    click("#remove")
    assert p.is_hidden("#ocr") and p.is_hidden("#media-hint")
    assert p.is_hidden("#tidy-choice") and "tidy=1" not in conversions[-1]
    origin = "本机转写"
    p.fill("#paper-url", video)
    p.press("#paper-url", "Enter")
    done()
    check_width()
    assert p.is_visible("#tidy-choice") and "tidy=1" in conversions[-1]
    with outer.expect_response("**/api/convert?*"):
        p.locator("input[name=tidy]").press("Space")
    done()
    assert "tidy=1" not in conversions[-1] and len(incoming) == 2
    click("#remove")
    assert p.is_hidden("#tidy-choice")
    outer.click("#paper-tab")
    assert outer.input_value("#paper-url") == "保留论文输入"
    print("shared text, transcript preview, timestamps and offline reflow passed")
    if args.isolated:
        # Test the real PDF worker and workbench. Simulate the two expensive
        # stages so a development machine with credentials never uses them.
        import base64
        import io
        import wave
        from unittest.mock import patch

        from paperflow.web import app

        p = outer
        p.set_viewport_size({"width": 1190, "height": 820})
        p.unroute("**/api/import/job")
        with (
            patch.dict(app.config, DSH_SOCKET="/nonexistent", PAPERFLOW_DESKTOP=True),
            patch(
                "paperflow.audio_settings.public",
                return_value={
                    "revision": "mock",
                    "base_url": "https://example.org/v1",
                    "protocol": "speech",
                    "model": "demo",
                },
            ),
        ):
            p.reload()
        clip = io.BytesIO()
        with wave.open(clip, "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "NONE"))
            audio.writeframes(bytes(32000))
        requests = []
        outcomes = []

        def voice(route):
            requests.append(route.request)
            route.fulfill(status=202, json={"job": "fixture"})

        def poll_voice(route):
            if route.request.method == "DELETE":
                route.fulfill(status=204)
            else:
                payload = outcomes.pop(0)
                route.fulfill(
                    status=202 if "progress" in payload else 200, json=payload
                )

        p.route("**/api/duet", voice)
        p.route("**/api/import/job", poll_voice)
        click("[aria-controls=study]")
        assert p.is_visible("#study #study-audio")
        assert p.is_hidden("#duet")
        p.check("#study-audio")
        assert p.is_hidden("#duet-run") and p.is_visible("#drop")
        assert "接下来导入" in p.inner_text("#consent-auto")
        p.keyboard.press("Escape")
        assert not p.is_checked("#study-audio")
        p.check("#study-audio")
        click("#duet-allow")
        assert p.is_hidden("#duet-run") and p.is_hidden("#remove")
        p.check("#duet [value=relaxed]")
        p.check("#duet [value=slow]")
        assert not requests and not p.is_visible("#duet-consent")
        assert p.evaluate("""() => {
            const form = new FormData(options);
            return !form.has("style") && !form.has("speed") && !selectedStudyTools();
        }""")
        assert p.inner_text("#enabled") == "1"
        page, quote = 1, "旋涡星系中明亮的旋臂"
        script = {
            "title": "从星系结构谈起",
            "style": "relaxed",
            "speed": "slow",
            "source_kind": "paper",
            "duration": 1,
            "credit": "测试配音",
            "turns": [
                {
                    "text": "观察结果是什么？",
                    "sources": [0],
                    "speaker": "女",
                    "start": 0,
                }
            ],
            "evidence": {"0": {"page": page, "text": quote}},
        }
        ok = {"script": script, "mp3": base64.b64encode(clip.getvalue()).decode()}
        started = p.evaluate("Date.now()") - 25000

        def step(phase, text, n, kind="step"):
            return {
                "at": started + n * 1000,
                "text": text,
                "phase": phase,
                "kind": kind,
            }

        events = [
            step("source", "准备论文原文", 0, "start"),
            step("source", "正在通读论文 · 1/1", 1),
            step("script", "正在编写论文解读 · 1/1", 3),
            step("script", "正在核对台词和原文 · 1/1", 8),
            step("script", "对谈稿已就绪 · 2 句", 13, "ready"),
            step("voice", "正在合成 SoulX 双人对谈 · 1/2", 15),
        ]
        active = {"timeline": events, "progress": events[-1]["text"]}
        retry = [
            step("script", "准备核对已有稿件", 20, "start"),
            step("voice", "正在连接配音服务…", 21),
            step("verify", "正在检查音频时长…", 22),
            step("verify", "播客生成完成", 23, "done"),
        ]
        outcomes.extend(
            [
                active,
                active,
                {
                    "error": "本机配音未完成",
                    "script": script,
                    "timeline": [*events, step("voice", "本次生成未完成", 19, "error")],
                },
                {**ok, "timeline": retry},
                ok,
            ]
        )
        source = {
            "name": "demo-voice.pdf",
            "mimeType": "application/pdf",
            "buffer": example(),
        }
        with p.expect_file_chooser() as chooser:
            click("#drop")
        chooser.value.set_files(source)
        p.wait_for_selector("#production-current:has-text('1/2')")
        assert p.inner_text("#production-steps [aria-current]") == "双人配音"
        click("#production summary")
        assert p.locator("#production-events li").count() == len(events)
        assert "核对台词" in p.inner_text("#production-events")
        check_width()
        capture(p, "production.png")
        p.wait_for_selector("#duet-retry")
        assert "双人配音" in p.inner_text("#production-current")
        assert p.inner_text("#production-note") == "本机配音未完成"
        assert p.inner_text("#remove") == "新建任务"
        assert len(requests) == 1 and requests[0].post_data_json["style"] == "relaxed"
        assert requests[0].post_data_json["speed"] == "slow"
        assert not p.is_checked("#use-model") and p.is_hidden("#pending")
        print("single paper picker and automatic one-time consent passed")
        assert p.is_enabled("#download")
        assert (
            "x-paperflow-ai" in requests[0].headers
            and "paper" in requests[0].post_data_json
        )
        click("#duet-retry")
        click("#duet-allow")
        p.wait_for_selector("#duet-player")
        assert p.inner_text("#production-current") == "播客生成完成"
        assert p.locator("#production-steps [data-step=done]").count() == 3
        assert p.locator("#production-events li").count() == len(events) + 1 + len(
            retry
        )
        assert "timeline" not in requests[-1].post_data_json["draft"]
        assert "x-paperflow-ai" not in requests[-1].headers
        click("#duet-text")
        click("#duet-turns summary")
        click("#duet-turns details button")
        done()
        assert p.evaluate(
            "page === result.pages-result.report.outputs.reading.appendix+" + str(page)
        )
        click("#listen")
        p.check("#duet [value=fast]")
        click("#duet-retime")
        click("#duet-allow")
        p.wait_for_selector("#duet-progress:text-is('准备节目原稿…')", state="hidden")
        assert len(requests) == 3 and "x-paperflow-ai" not in requests[-1].headers
        assert (
            requests[-1].post_data_json["speed"] == "fast"
            and "draft" in requests[-1].post_data_json
        )
        print(
            "paper playback, consent, voice recovery, page citations and offline retiming passed"
        )
        click("#remove")
        p.wait_for_selector("#drop")
        intro()
        assert not p.is_checked("#study-audio")
        assert (
            p.is_hidden("#production")
            and not p.locator("#production-events li").count()
        )
        assert p.evaluate("Array.from(recent.values()).some(x=>x.info.duet)")
        p.set_input_files("#file", source)
        done()
        assert len(requests) == 3
        click("[aria-controls=study]")
        p.check("#study-audio")
        click("#duet-consent .dismiss")
        assert not p.is_checked("#study-audio") and len(requests) == 3
        p.check("[name=vocabulary]")
        p.check("#study-audio")
        click("#duet-allow")
        assert not p.is_hidden("#pending") and len(requests) == 3
        outcomes.append(ok)
        click("#apply")
        p.wait_for_selector("#duet-player")
        assert len(requests) == 4
        click("#read")
        click("[aria-controls=layout]")
        p.check('[name=size][value="15"]')
        done()
        assert len(requests) == 4
        click("#remove")
        p.wait_for_selector("#drop")
        click("[aria-controls=study]")
        p.check("#study-audio")
        click("#duet-allow")
        click("#projects-open")
        p.locator("#project-list article").filter(
            has_text="demo-voice.pdf"
        ).first.locator("button").first.click()
        p.wait_for_selector("#duet-player")
        assert len(requests) == 4 and p.evaluate("paperPermit===null")
        print("new task retains recent results and clears podcast consent passed")
        # A new desktop user can set defaults before configuring speech.
        import tempfile

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(app.config, DSH_SOCKET="/nonexistent", PAPERFLOW_DESKTOP=True),
            patch(
                "paperflow.audio_settings.location",
                return_value=Path(tmp) / "audio.json",
            ),
        ):
            # No remote inference or downloads in CI.
            with (
                patch.dict(
                    app.config, DSH_SOCKET="/nonexistent", PAPERFLOW_DESKTOP=True
                ),
                patch("paperflow.import_jobs.runtime", None),
            ):
                p.reload()
            click("#settings-open")
            assert p.is_visible("#reading-defaults")
            assert p.is_disabled("#settings-save")
            assert p.locator("#settings-title img").bounding_box()["width"] == 28
            before_size = p.locator("#type-example").evaluate(
                "e=>getComputedStyle(e).fontSize"
            )
            p.check("[name=default-size][value='15']")
            assert before_size != p.locator("#type-example").evaluate(
                "e=>getComputedStyle(e).fontSize"
            )
            click("[aria-controls=study-defaults]")
            p.check("[name=default-vocabulary]")
            click("[aria-controls=podcast-defaults]")
            p.check("[name=default-speed][value=fast]")
            click("#model-shortcut")
            assert p.is_visible("#audio-model")
            click("[aria-controls=reading-defaults]")
            assert p.is_checked("[name=default-size][value='15']")
            click("#settings-save")
            assert p.is_checked("[name=size][value='15']")
            assert p.is_checked("[name=vocabulary]")
            assert p.is_checked("#duet [value=fast]")
            assert not p.is_checked("#use-model")
            click("#settings-open")
            click("#reset-section")
            assert p.is_checked("[name=default-size][value='13']")
            click("#settings-cancel")
            assert p.is_checked("[name=size][value='15']")
            p.reload()
            assert p.is_checked("[name=size][value='15']")
            assert p.is_checked("[name=vocabulary]")
            assert not (Path(tmp) / "audio.json").exists()
            click("#media-tab")
            media_frame = p.frame_locator("#media-space")
            media_frame.locator("#voice-open").wait_for()
            assert media_frame.locator("[name=size][value='15']").is_checked()
            assert media_frame.locator("#duet [value=fast]").is_checked()
            media_frame.locator("#voice-open").click()
            assert p.is_visible("#audio-model")
            click("#settings-close")
            click("#paper-tab")
            print(
                "settings navigation, preview, preference isolation and cancellation passed"
            )
            p.set_viewport_size({"width": 390, "height": 860})
            p.set_input_files(
                "#file",
                {
                    "name": "draft.pdf",
                    "mimeType": "application/pdf",
                    "buffer": example(),
                },
            )
            done()
            click("[aria-controls=study]")
            outcomes.extend(
                [
                    {
                        "script": script,
                        "script_only": True,
                        "timeline": [
                            *events[:5],
                            step("script", "对谈稿生成完成", 13, "done"),
                        ],
                    },
                    ok,
                ]
            )
            p.check("#study-audio")
            click("#duet-allow")
            p.wait_for_selector("#script-excerpt")
            assert p.is_visible("#study #voice-open")
            assert p.is_hidden("#pace-choice")
            click("#settings-open")
            assert p.is_visible("#settings-categories")
            click("[aria-controls=reading-defaults]")
            click("#reset-section")
            click("#settings-back")
            click("#settings-index-save")
            assert p.is_checked("[name=size][value='15']")
            assert media_frame.locator("[name=size][value='13']").is_checked()
            click("#voice-open")
            check_width()
            click("#settings-close")
            assert p.is_hidden("#duet-download") and p.is_hidden("#duet-player")
            check_width()
            with p.expect_download() as download:
                click("#script-download")
            assert "出处" in download.value.path().read_text(encoding="utf-8-sig")
            click("#save-project")
            p.wait_for_selector("#save-status:visible")
            with (
                patch.dict(
                    app.config, DSH_SOCKET="/nonexistent", PAPERFLOW_DESKTOP=True
                ),
                patch("paperflow.import_jobs.runtime", None),
            ):
                p.reload()
            click("#projects-open")
            p.fill("#project-search", "draft.pdf")
            p.locator("#project-list article").filter(
                has_text="中文对谈稿"
            ).first.locator("button").first.click()
            p.wait_for_selector("#script-excerpt")
            assert p.is_checked("#study-audio") and p.is_visible("#study #duet")
            assert p.inner_text("#production-current") == "对谈稿生成完成"
            assert p.locator("#production-steps [data-step=done]").count() == 2
            click("#production summary")
            assert "核对台词" in p.inner_text("#production-events")
            check_width()
            capture(p, "saved-production.png")
            print("live stage, failure, voice retry and saved production log passed")
            click("#voice-open")
            p.fill("[name=base_url]", "https://example.org/v1")
            p.fill("[name=model]", "test-voice")
            p.fill("[name=female]", "voice-a")
            p.fill("[name=male]", "voice-b")
            p.fill("[name=token]", "fixture-secret")
            check_width()
            capture(p, "audio-settings.png")
            click("#settings-save")
            p.wait_for_selector("#voice-from-script")
            click("#settings-open")
            click("[aria-controls=audio-model]")
            assert p.input_value("[name=token]") == ""
            assert "fixture-secret" not in p.evaluate("JSON.stringify(localStorage)")
            click("#settings-close")
            click("#voice-from-script")
            assert "example.org" in p.inner_text("#consent-voice")
            click("#duet-allow")
            p.wait_for_selector("#duet-player")
            assert (
                "draft" in requests[-1].post_data_json
                and "x-paperflow-ai" not in requests[-1].headers
            )
            check_width()
            print(
                "mobile script export, saved draft, shared audio settings, consent and playback passed"
            )
    assert not errors, errors
    b.close()
