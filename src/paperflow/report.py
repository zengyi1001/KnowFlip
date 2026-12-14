"""Portable, script-free reports. Text from documents is always escaped."""

from html import escape

LABELS = {
    "reading": "阅读版",
    "concise": "精简版",
    "flashcards": "闪卡",
    "source": "原文",
}


def page_label(edition, row):
    total = row["pages"]
    appendix = row.get("appendix", 0)
    if edition == "flashcards":
        return f"{total // 2} 张卡片 · 正反面共 {total} 页"
    details = len(row.get("detail_pages", {}))
    body = total - appendix - details
    if details:
        extra = f" + 原文附录 {appendix} 页" if appendix else ""
        return f"正文 {body} 页 + 放大 {details} 页{extra}，共 {total} 页"
    if appendix:
        return f"正文 {body} 页 + 原文附录 {appendix} 页，共 {total} 页"
    return f"正文 {body} 页"


def summary(report):
    semantic = report.get("models", {}).get("semantic")
    message = ""
    if semantic:
        message = (
            f"本地模型处理 {semantic['submitted']}/{semantic['candidates']} 个候选句，"
            f"实际新增删句 {semantic['removed']} 句，调用 {semantic['calls']} 次。"
        )
        if semantic["calls"] and semantic["usage_complete"]:
            message += f"输入 {semantic['prompt_tokens']}、输出 {semantic['completion_tokens']} 个 token。"
    return {
        "semantic": message,
        "status": report["status"],
        "issues": report["issues"],
        "removed": len(report["study"]["removed"]),
        "suggestions": len(report["study"].get("suggestions", [])),
        "folded": len(report["study"].get("proofs", [])),
        "compression": report["study"].get("compression"),
        "reduction": report["study"]["reduction_percent"],
        "evidence": len(report["study"]["evidence"]),
        "source_pages": report["source_pages"],
        "reading_appendix": report["outputs"]["reading"].get("appendix", 0),
        "page_labels": {
            name: page_label(name, report["outputs"][name])
            for name in LABELS
            if name in report["outputs"]
        },
        "pages": sum(row["pages"] for row in report["outputs"].values()),
    }


def html_report(report):
    study = report["study"]
    item = summary(report)
    inventory = report["inventory"]
    stats = study.get("compression", {})
    breakdown = ""
    if repeated := stats.get("repeated_affiliation_chars"):
        breakdown = (
            f"其中重复署名与单位占 {repeated} 个字符，"
            f"其余删句减少 {stats['other_deleted_chars']} 个字符（含间隔）。"
        )
    status = "有待复核项" if report["issues"] else "自动检查通过"
    concise = "concise" in report["outputs"]
    cut_link = '<a href="#cuts">精简记录</a>' if concise else ""
    edition_list = "".join(
        f"<div><dt>{LABELS[key]}</dt><dd>{escape(label)}</dd></div>"
        for key, label in item["page_labels"].items()
    )
    intro = f"原文 {item['source_pages']} 页。"
    if item["evidence"]:
        intro += f"核对了 {item['evidence']} 条选句依据。"
    intro += item["semantic"]
    parts = [
        """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<title>ReadPetal 质量报告</title><style>
body{font:16px/1.7 system-ui;color:#202136;background:#f6f7fb;margin:0}
main{max-width:790px;margin:auto;padding:32px 18px;overflow-wrap:anywhere}
header{color:#4934d4;font-weight:700}h1{font-size:1.6rem}h2{font-size:1.12rem;margin:26px 0 8px}
section{background:white;padding:12px 18px;border-radius:12px;border:1px solid #deddec}
details{padding:10px 0}details+details{border-top:1px solid #e2e3ee}
summary{cursor:pointer;color:#4934d4;min-height:44px;display:list-item;align-content:center;font-weight:600}
dl{margin:10px 0 16px;font-variant-numeric:tabular-nums}
dl div{display:grid;grid-template-columns:4.2em 1fr;padding:6px 0;border-bottom:1px solid #deddec}
dt{font-weight:600}dd{margin:0}h2{scroll-margin-top:16px}
nav a{display:inline-flex;align-items:center;min-height:44px}
:focus-visible{outline:3px solid #4934d4;outline-offset:3px}
small,code{display:block;font-size:.82rem;color:#53586d}article{margin:16px 0}
p{margin:5px 0 12px}a{color:#4934d4;margin-right:16px}nav{display:flex;flex-wrap:wrap}
@media print{details>*,details::details-content{display:block;content-visibility:visible}body{background:white}}
</style></head><body><main><header>ReadPetal / 质量报告</header>""",
        f"<h1>{status}</h1><p>{intro}</p><dl>{edition_list}</dl>",
        f'<small>{escape(report["scope"])}</small><nav><a href="#review">待核对</a><a href="#evidence">选句依据</a>{cut_link}<a href="#files">文件校验</a></nav>',
        '<h2 id="review">待核对</h2><section>',
    ]
    if not report["issues"]:
        parts.append("未发现违反已检查规则的情况。")
    for issue in report["issues"]:
        pages = "、".join(map(str, issue["pages"]))
        name = LABELS[issue["edition"]]
        where = f"{name}第 {pages} 页" if pages else f"{name}全文"
        parts.append(
            f"<details><summary>{name} · {escape(issue['detail'])}</summary><p>{where}</p></details>"
        )
    parts.append(
        f"</section><h2>原文与解析</h2><section><p>原文 {report['source_pages']} 页，检查了 {inventory['words']} 个文字单元和 {inventory['images']} 个位图区域。落在解析范围外的文字中心有 {inventory['uncovered_word_centers']} 处，未被单块完整覆盖的位图有 {inventory['uncovered_images']} 处。</p>"
    )
    reading = report["outputs"]["reading"]
    sizes = [
        s for page in reading.get("type_size_390", {}).values() for s in page.values()
    ]
    if sizes:
        before_small = sum(s["below_10"] for s in sizes)
        after_small = sum(s.get("enlarged", s)["below_10"] for s in sizes)
        parts.append(
            f"<p>按 390 像素屏宽估算，阅读版裁图内 {sum(s['chars'] for s in sizes)} 个可测字符中，约 {before_small} 个小于 10 像素。使用对应放大页后，预计仍有 {after_small} 个。</p>"
            f"<small>基于原稿字号与绘制比例估算，含上下标。未计入 {sum(not s['chars'] for s in sizes)} 处没有可测文字的裁图。实际效果取决于设备和阅读器。</small>"
        )
    if before := report.get("inventory_before_fallback"):
        parts.append(
            f"<p>回退前有 {before['uncovered_word_centers']} 处文字中心未覆盖。上方统计已计入回退后的整页原图，原图中的文字不能逐句检索。</p>"
        )
    if inventory.get("clip_filtered_words"):
        pages = "、".join(map(str, inventory["clip_filtered_pages"]))
        parts.append(
            f"<p>按 PDF 裁剪边界提取后，文字单元比原始文字层少 {inventory['clip_filtered_words']} 个，涉及原文第 {pages} 页。该差值单独统计。</p>"
        )
    parts.append(
        "<p>解析块数量</p><code>" + escape(str(inventory["blocks"])) + "</code>"
    )
    if concise and (counts := study.get("decision_coverage")):
        parts.append(
            f"<p>在正文的 {counts['total']} 个分句单元中，{counts['classified']} 个进入删句分级。"
            f"其余包括章节范围外 {counts['outside_chapters']} 个、格式或长度筛除 {counts['filtered']} 个、"
            f"原页文字无法对齐 {counts['unaligned']} 个。</p>"
            "<small>分句单元可能含跨页片段和参考文献。目录导航、公式及图表单列，均不参与删句。</small>"
        )
    if concise:
        parts.append(
            "<p>候选句分级</p><code>"
            + escape(str(study["levels"]))
            + "</code><small>P0 定义及关键主张，P1 重要或存疑内容。只允许删除 P2 辅助说明和 P3 过渡或举例。未参与分级的内容一律保留。</small>"
        )
    parts.append(
        "<p>模型调用</p><code>"
        + escape(str(report.get("models", {})))
        + "</code></section>"
    )
    if view := study.get("paper_map"):
        labels = {
            "question": "研究问题",
            "claim": "主要观点",
            "reason": "推理或方法",
            "evidence": "支持证据",
            "limit": "适用限制",
        }
        parts.append("<h2>精简前的全文分析</h2><section>")
        parts.append(
            f"<p>扫描正文 {view['scanned']} 个分句，{view['aligned']} 个与原页文字对齐。"
            f"从 {view['represented']}/{view['chapters']} 个部分选出 {view['sample_count']} 条原句供分析。"
            f"发现 {len(view['dependencies'])} 处可能被后文引用的原句。</p>"
            "<small>下列原句受删减保护。分类来自自动判断，请对照原文核实。</small>"
        )
        for key, label in labels.items():
            if row := view["core"].get(key):
                origin = "模型选择" if key in view["selected_roles"] else "程序选择"
                parts.append(
                    f"<article><small>{label} · 第 {row['page']} 页 · {origin} · {escape(row['id'])}</small>{escape(row['text'])}</article>"
                )
        parts.append("</section>")
    parts.append('<h2 id="evidence">小结和闪卡依据</h2><section>')
    for chapter in study["chapters"]:
        parts.append(f"<p>第 {chapter['page']} 页　{escape(chapter['title'])}</p>")
    if concise:
        parts.append("<small>关闭小结时，算法仍可选取关键句用于删减保护。</small>")
    for key, title in (("summary", "小结候选"), ("flashcard", "闪卡原句")):
        rows = [s for s in study["evidence"] if s["kind"] == key]
        parts.append(f"<details><summary>{title} · {len(rows)} 条</summary>")
        for row in rows:
            parts.append(
                f"<article><small>第 {row['page']} 页 · {escape(row['id'])}</small>{escape(row['text'])}</article>"
            )
        parts.append("</details>")
    parts.append("</section>")
    if concise:
        parts.append('<h2 id="cuts">精简版记录</h2><section>')
        if item["removed"]:
            chars = f"共 {stats['deleted_chars']} 个字符，" if stats else ""
            parts.append(
                f"<p>删去 {item['removed']} 个分句单元，{chars}正文字符减少 {item['reduction']}%。{breakdown}</p>"
            )
        else:
            parts.append("<p>没有删句。</p>")
        for row in study["removed"]:
            parts.append(
                f"<details><summary>第 {row['page']} 页 · {escape(row['level'])} · {escape(row['reason'])}</summary><small>{escape(row['id'])}</small>{escape(row['text'])}"
            )
            if row.get("support"):
                parts.append(
                    "<p><strong>保留的相关原句</strong></p>"
                    if "selection" in row
                    else "<p><strong>精简版中保留的依据</strong></p>"
                )
                for link in row["support"]:
                    parts.append(
                        f"<article><small>原文第 {link['page']} 页 · {escape(link['id'])}</small>{escape(link['text'])}</article>"
                    )
            parts.append("</details>")
        if stats:
            if item["folded"]:
                parts.append(
                    f"<p>证明折叠另隐藏 {stats['folded_percent']}% 的正文字符，与删句合计隐藏 {stats['hidden_percent']}%。</p>"
                )
            parts.append(
                "<small>正文页数还受词注和小结影响，不能直接换算为删句比例。</small>"
            )
        if study.get("proofs"):
            parts.append(
                f"<h3>已收起 {len(study['proofs'])} 段证明</h3><p>原文对照中保留完整证明。折叠部分包含 {study['folded_chars']} 个正文字符，不计入删句比例。</p>"
            )
            for span in study["proofs"]:
                parts.append(
                    f"<small>{escape(span['label'])} · {len(span['blocks'])} 个内容块</small>"
                )
        if study.get("suggestions"):
            parts.append(
                "<h3>可选句 · 仍在正文中</h3><p>相关原句可能没有覆盖全部信息。请在工作台核对后选择。</p>"
            )
            for row in study["suggestions"]:
                parts.append(
                    f"<details><summary>第 {row['page']} 页 · {escape(row['reason'])}</summary>{escape(row['text'])}"
                )
                for link in row["support"]:
                    parts.append(
                        f"<article><small>相关原句 · 第 {link['page']} 页</small>{escape(link['text'])}</article>"
                    )
                parts.append("</details>")
        for uid, reason in study["restored"].items():
            parts.append(f"<small>恢复 {escape(uid)} · {escape(reason)}</small>")
        parts.append("</section>")
    parts.append(
        '<h2 id="files">文件校验</h2><section><p>原文 SHA-256</p><code>'
        + report["source_sha256"]
        + "</code>"
    )
    for key, row in report["outputs"].items():
        if row.get("contents_links"):
            parts.append(
                f"<p>{LABELS[key]}已核对 {row['contents_links']} 条目录链接。右侧数字保留原文页码，点击条目跳到本版对应标题页。</p>"
            )
        count = row.get("searchable_evidence")
        note = (
            ""
            if count is None
            else f"，按原页在正文检索到 {count}/{item['evidence']} 条选句依据"
        )
        parts.append(
            f"<p>{LABELS[key]} · {row['pages']} 页，已验证 {row['links']} 个跳转和 {row['verified_crops']} 个图像区域，映射 {row['mapped_bookmarks']} 个原文书签{note}</p><code>{row['sha256']}</code>"
        )
    parts.append("</section></main></body></html>")
    return "".join(parts).encode("utf8")
