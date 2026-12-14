"""A short, original demonstration document with a simulated spiral galaxy."""

from pathlib import Path

import pymupdf as pdf

from .mobile import write


def example():
    with pdf.open() as doc:
        page = doc.new_page(width=520, height=800)
        write(page, 40, 58, "星系旋臂的形成与演化", 25)
        write(page, 40, 95, "天体物理学研究组", 13)
        page.insert_image(
            pdf.Rect(40, 122, 480, 287),
            filename=str(Path(__file__).with_name("static") / "spiral.jpg"),
        )
        write(page, 40, 310, "图 1   双旋臂星系的模拟图像", 12)
        write(page, 40, 354, "摘要", 18)
        for i, line in enumerate(
            [
                "旋涡星系中明亮的旋臂，是恒星、气体和尘埃共同勾勒出的结构。",
                "研究旋臂的形成机制，有助于理解星系内部的物质分布与恒星形成",
                "过程。本文从密度波理论出发，讨论旋臂的形态与动力学演化。",
            ]
        ):
            write(page, 40, 384 + i * 19, line, 13)
        write(page, 40, 476, "1   旋臂的结构", 18)
        for i, line in enumerate(
            [
                "在星系盘中，不同半径上的恒星往往有不同的角速度。如果旋臂",
                "始终由同一群恒星组成，经过多次旋转后，它就会逐渐缠紧。",
                "然而，在许多星系中，我们依然能看到舒展的旋臂。下面进入下一节。",
            ]
        ):
            write(page, 40, 508 + i * 19, line, 13)
        write(page, 40, 604, "2   密度波与恒星形成", 18)
        for i, line in enumerate(
            [
                "一种解释是，旋臂对应着星系盘中的高密度区域。物质可以穿过",
                "这些区域，就像车辆经过拥堵路段。气体受到压缩后，部分冷却",
                "并坍缩，孕育出高温、明亮的年轻恒星。",
            ]
        ):
            write(page, 40, 636 + i * 19, line, 13)
        write(page, 40, 715, "例如，蓝色的年轻星团能帮助我们辨认旋臂。", 13)
        doc.subset_fonts()
        return doc.tobytes(deflate=True)
