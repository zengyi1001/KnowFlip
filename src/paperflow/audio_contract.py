"""Shared conventions for dialogue tracks."""

from . import ConversionError

SPEEDS = {"slow": 0.93, "normal": 1.0, "fast": 1.08}
CREDIT = "本期为人工智能改编的中文对谈，两位主播均为合成声音。"


DIGITS = str.maketrans("0123456789", "零一二三四五六七八九")


def read_number(match):
    raw = match[0]
    integer, _, fraction = raw.rstrip("%").partition(".")
    if len(integer) > 4 or integer.startswith("0"):
        result = integer.translate(DIGITS)
    else:
        result = ""
        for index, digit in enumerate(integer):
            if digit == "0":
                if result and not result.endswith("零"):
                    result += "零"
                continue
            result += (
                digit.translate(DIGITS)
                + ("", "十", "百", "千")[len(integer) - 1 - index]
            )
        result = result.rstrip("零")
        if result.startswith("一十"):
            result = result[1:]
    if fraction:
        result += "点" + fraction.translate(DIGITS)
    return ("百分之" if raw.endswith("%") else "") + result


def verify_duration(seconds, full):
    if full and not 300 <= seconds <= 900:
        raise ConversionError(
            f"对谈实测 {seconds:.0f} 秒，超出 5 到 15 分钟范围，请调整台词后再配音。"
        )
