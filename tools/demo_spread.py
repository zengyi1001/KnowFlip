"""Generate the original two-column example and reflow it with the actual engine."""

import argparse
from pathlib import Path

import pymupdf as pdf

from paperflow.application import checked_generate
from paperflow.mobile import Layout


def diagram():
    with pdf.open() as doc:
        p = doc.new_page(width=220, height=83)
        ink = (0.14, 0.15, 0.29)
        purple = (0.33, 0.26, 0.86)
        for i, name in enumerate(("Ready", "Active", "Draining")):
            x = 2 + i * 80
            p.draw_rect(
                (x, 24, x + 56, 50),
                color=purple,
                fill=purple if i == 1 else (0.95, 0.94, 1),
                radius=0.18,
            )
            p.insert_textbox(
                (x, 31, x + 56, 49),
                name,
                fontsize=10,
                fontname="hebo",
                color=(1, 1, 1) if i == 1 else ink,
                align=1,
            )
            if i < 2:
                p.draw_line((x + 56, 37), (x + 79, 37), color=purple)
                p.draw_polyline(
                    [(x + 74, 34), (x + 79, 37), (x + 74, 40)], color=purple
                )
                p.insert_textbox(
                    (x + 39, 6, x + 95, 22),
                    ["start", "stop"][i],
                    fontsize=9,
                    color=ink,
                    align=1,
                )
        p.draw_polyline([(190, 50), (190, 64), (30, 64), (30, 51)], color=purple)
        p.draw_polyline([(27, 56), (30, 51), (33, 56)], color=purple)
        p.insert_textbox(
            (25, 66, 195, 83), "all requests complete", align=1, fontsize=9, color=ink
        )
        return p.get_pixmap(matrix=pdf.Matrix(5, 5))


def equation():
    with pdf.open() as doc:
        p = doc.new_page(width=151, height=24)
        for x, sym in [(2, "N"), (46, "N"), (85, "A"), (122, "D")]:
            p.insert_text((x, 16), sym, fontname="tiit", fontsize=16)
            p.insert_text(
                (x + 12, 20), "t+1" if x == 2 else "t", fontname="tiro", fontsize=10
            )
        for x, sym in [(32, "="), (67, "+"), (105, "-")]:
            p.insert_text((x, 16), sym, fontname="tiro", fontsize=16)
        return p.get_pixmap(matrix=pdf.Matrix(6, 6))


def example():
    doc = pdf.open()
    page = doc.new_page(width=520, height=718)

    def para(text, size=12, font="tiro", gap=10):
        nonlocal y
        space = page.insert_textbox(
            (x, y, x + 220, 682),
            text,
            fontsize=size,
            fontname=font,
            align=3,
            lineheight=1.24,
            color=(0.08, 0.09, 0.14),
        )
        if space < 0:
            raise ValueError((text[:20], space))
        y = 682 - space + gap

    def figure(pix, width):
        nonlocal y
        height = width * pix.height / pix.width
        left = x + (220 - width) / 2
        page.insert_image((left, y, left + width, y + height), pixmap=pix)
        y += height + 9

    x, y = 30, 34
    para("4.2   Component lifecycle", 14, "hebo")
    para(
        "A plugin can stop accepting requests while it still has work in progress. We distinguish three states to make this interval explicit."
    )
    figure(diagram(), 220)
    para("Figure 1.   States of a single plugin.", 11, "tibo")
    para("4.2.1   Pending requests", 14, "hebo")
    para(
        "At each step we count new arrivals and completed requests. The number of pending requests evolves as follows."
    )
    figure(equation(), 155)
    para(
        "Here N counts pending requests, A counts accepted arrivals and D counts departures. Each request enters and leaves the queue exactly once."
    )
    para(
        "When a plugin enters the draining state, it closes its input queue. Arrivals fall to zero. The count then decreases whenever a worker completes a request."
    )
    para(
        "For example, suppose three requests are pending when the plugin receives a stop signal. If two finish in the next step, one remains in the queue."
    )
    para(
        "The final departure brings the count to zero. The host may now reclaim the resources of this plugin."
    )
    x, y = 270, 34
    para("4.2.2   Safe removal", 14, "hebo")
    para(
        "The host keeps the plugin loaded until the last worker has returned. Only then can the host release the resources shared by all workers."
    )
    para(
        "Consider a document reader that generates a preview and a searchable text layer in parallel. Both workers hold a reference to the same file. Closing it when the preview appears can interrupt the second worker."
    )
    para(
        "We give each worker a lease on the file. The host records the lease before dispatch and releases it when the worker returns, including when the operation fails."
    )
    para("4.2.3   Restarting a plugin", 14, "hebo")
    para(
        "A restart consists of two operations. First the host drains the old queue. Then it creates a new instance and switches the input route to that instance."
    )
    para(
        "The simplest implementation pauses incoming requests during the transition. This pause protects callers from seeing a partially initialized instance."
    )
    para(
        "A worker that never returns can delay a restart indefinitely. A timeout can notify the operator, but the timeout alone cannot establish that the file is safe to close."
    )
    para(
        "In practice, the host can list outstanding leases and record the age of each request. This gives the operator a way to identify the worker blocking a restart."
    )
    page.insert_text((257, 698), "1", fontsize=10, fontname="tiro")
    return doc.tobytes(deflate=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    root = parser.parse_args().directory
    root.mkdir(exist_ok=True, parents=True)
    source = example()
    _, files, _ = checked_generate(source, Layout(13, 1.65))
    for name, data in [("before", source), ("after", files["reading"].data)]:
        (root / f"{name}.pdf").write_bytes(data)
        with pdf.open(stream=data) as doc:
            scale = 1436 / doc[0].rect.height
            pix = doc[0].get_pixmap(matrix=pdf.Matrix(scale, scale))
            print(name, pix.width, pix.height)
            pix.save(root / f"preview-{name}.jpg", jpg_quality=94)


if __name__ == "__main__":
    main()
