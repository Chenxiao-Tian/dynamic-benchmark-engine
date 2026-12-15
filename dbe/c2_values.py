"""Small, closed value grammar for the independent reviewer.

Parse only from the instruction. A typed value always needs independent
corroboration. Unrepresentable values are never turned into an unconstrained
request for the current fact.
"""

import re


class UnsupportedValue(ValueError):
    """The instruction contains a constraint outside the equality schema."""


NUMBER = r"[0-9零〇一二两三四五六七八九十百千万]+"
CLOCK = rf"(?:[0-9]{{1,2}}:[0-9]{{1,2}}|{NUMBER}点)"
MONEY = rf"{NUMBER}(?:元|块钱?)"
COUNT = rf"{NUMBER}(?:个?人|位(?!置|于)|名(?:乘客|旅客|成人))"
_TIME = re.compile(
    rf"(?P<period>凌晨|早上|上午|中午|下午|晚上|傍晚)?"
    rf"(?:(?P<h>[0-9]+):(?P<m>[0-9]+)|(?P<hour>{NUMBER})点"
    rf"(?P<minute>半|一刻|三刻|{NUMBER}分?)?)"
)
_DIGITS = dict(zip("零一二三四五六七八九", range(10), strict=True)) | {"两": 2, "〇": 0}
_UNITS = {"十": 10, "百": 100, "千": 1000}
_INTERVAL = re.compile(
    rf"{NUMBER}(?:点|元|块|码|人|位|分钟|小时)?(?:至|到(?={NUMBER})|[-~–—]){NUMBER}"
    r"|[0-9][.][0-9]|(?:超过|大于|小于|少于|多于|高于|低于)(?<!不超过)(?<!不高于)(?<!不低于)"
)


def _int(token: str) -> int:
    if token.isascii() and token.isdecimal():
        return int(token)
    if not token or any(c not in _DIGITS and c not in _UNITS for c in token):
        raise UnsupportedValue
    if all(c in _DIGITS for c in token):
        return int("".join(str(_DIGITS[c]) for c in token))
    result, last, digit = 0, 10000, 0
    for i, c in enumerate(token):
        if c in _DIGITS:
            if digit or (not i and not _DIGITS[c]):
                raise UnsupportedValue
            digit = _DIGITS[c]
        else:
            unit = _UNITS[c]
            if unit >= last or (not digit and (i or unit != 10)):
                raise UnsupportedValue
            result += (digit or 1) * unit
            last, digit = unit, 0
    # Do not reinterpret colloquial "一百二" as either 102 or 120.
    if digit and last > 10 and token[-2] not in "零〇":
        raise UnsupportedValue
    return result + digit


def _clock(phrase: str) -> set[str]:
    out = set()
    for m in _TIME.finditer(phrase):
        h = _int(m["h"] or m["hour"])
        tail = m["m"] or m["minute"] or "0"
        parts = {"半": 30, "一刻": 15, "三刻": 45}
        minute = parts[tail] if tail in parts else _int(tail.removesuffix("分"))
        period = m["period"]
        if period and not 1 <= h <= 12:
            raise UnsupportedValue
        if period in {"下午", "傍晚", "晚上"}:
            if h == 12 and period == "晚上":
                raise UnsupportedValue
            h = h % 12 + 12
        elif period in {"凌晨", "早上", "上午"} and h == 12:
            raise UnsupportedValue
        elif period == "中午" and h != 12:
            raise UnsupportedValue
        if h >= 24 or minute >= 60 or (m["m"] and len(m["m"]) != 2):
            raise UnsupportedValue
        if phrase[m.end() :].startswith((":", "之前", "之后")):
            raise UnsupportedValue
        out.add(f"{h:02d}:{minute:02d}")
    return out


def quantitative(key: str, phrase: str, scene: str) -> set[str] | None:
    """None means a field without this grammar, empty set a plain field query."""
    if key not in {
        "minutes",
        "duration",
        "deadline",
        "arrive",
        "start",
        "budget",
        "size",
        "riders",
    }:
        return None
    if key == "deadline" and scene == "shopping":
        return None
    # Modals and counters next to a field name do not specify its value.
    # Keep amounts such as 千万元 intact.
    phrase = re.sub(
        r"一定|一律|一概|一并|一项|一栏|一条|千万(?=别|不|要|务必)", " ", phrase
    )
    if _INTERVAL.search(phrase):
        raise UnsupportedValue
    if key in {"minutes", "duration"}:
        if re.search(
            rf"{NUMBER}(?:个)?半小时|{NUMBER}小时半|{NUMBER}小时{NUMBER}分", phrase
        ):
            raise UnsupportedValue
        values = {
            str(_int(n) * {"小时": 60, "刻钟": 15, "分钟": 1}[unit])
            for n, unit in re.findall(rf"({NUMBER})(?:个)?(分钟|小时|刻钟)", phrase)
        }
        if "半小时" in phrase:
            values.add("30")
        return {f"{v} 分钟" if key == "duration" else v for v in values}
    if key in {"deadline", "arrive", "start"}:
        return _clock(phrase)
    if key == "budget":
        if re.search(r"美元|港元|欧元|美金|日元|英镑|[¥$£€]|[负-][0-9]", phrase):
            raise UnsupportedValue
        values = {
            f"{_int(n)} 元" for n in re.findall(rf"({NUMBER})(?:元|块钱?)", phrase)
        }
        if not values and re.search(
            rf"(?:预算|上限|金额|额度|车费|价格|价位)(?:是|为|到|不超过|:|=)?{NUMBER}(?![点人位个码])",
            phrase,
        ):
            # No currency unit, do not guess the denomination.
            raise UnsupportedValue
        return values
    if key == "size":
        if re.search(r"半码|码半|美码|英码|童码", phrase):
            raise UnsupportedValue
        return {str(_int(n)) for n in re.findall(rf"({NUMBER})码", phrase)} | {
            str(_int(n))
            for n in re.findall(rf"(?:欧码|鞋码|尺码)(?:为|是|:)?({NUMBER})", phrase)
        }
    riders = {
        f"{_int(n)} 人"
        for n in re.findall(
            rf"({NUMBER})(?:个?人|位(?!置|于)|名(?:乘客|旅客|成人))", phrase
        )
    }
    if re.search(r"独自|单人|仅我|只[有剩]?我|我自己|独乘|独行|就我(?:自己)?$", phrase):
        riders.add("1 人")
    if re.search(r"双人|我俩|俩人|我们俩", phrase):
        riders.add("2 人")
    if (
        re.search(
            r"加上|另加|再加|外加|还有|(?:成人|大人).{0,5}(?:儿童|孩子|小孩)", phrase
        )
        and riders
    ):
        raise UnsupportedValue
    return riders
