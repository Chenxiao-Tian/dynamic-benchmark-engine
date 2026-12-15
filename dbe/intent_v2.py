"""Scope preferences and proposed constraints before running the frozen grammar.

This version still describes a finite vocabulary. Intent is not evidence. Only
the caller has an authoritative snapshot, so checking it is a separate step.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator
from typing import Any

from . import intent as base
from .intent import FITNESS_ALIASES as FITNESS_ALIASES
from .intent import extract_minutes as extract_minutes

_EXTRA = {
    "minutes": "钟头 空余时间 时限 空闲 剩余时间",
    "place": "自己家 我家 家内 家附近 屋里 室外 户外 公园 操场 训练室 住的地方 宿舍 酒店 场所",
    "equipment": "器具 负重 徒手 跳绳 杠铃 壶铃 瑜伽球 拉力带 垫子 哑铃架 跑步机 动感单车 健身车 划船机 椭圆机",
    "partner": "独立完成 单独练 一个人 单独做 无人陪 没人陪 只有我一个 就我一个 只我一人 人配合 人搭手 人帮忙 人协助 搭伴 两人 两个人 无人配合",
    "mode": "跳的 跳起 跳离 不许跳 不用跳 不准跳 不能有跳 不要有跳 禁止跳 不安排跳 免跳 离开地面 双脚离地",
    "noise": "轻手轻脚 扰民 声响 太响 出动静 声音 响动 噪音 吵人 声量 嘈杂",
    "focus": "肩臂 肩背 下半身 背肌 腿臀 核心肌群 腰腹",
    "format": "组与组 分步 引导 组结束 组开始 组和组 分阶段 组次 组数 一轮一轮",
}
# Anaphoric qualification applies only to the immediately preceding clause.
_WISH = re.compile(
    r"理想|并非硬性|偏向|倾向|顺带|顺手|额外|加分|锦上添花|更合|更喜欢|挺喜欢|最省|有的话|挺好|"
    r"比较(?:方便|顺手)|方便多了|不(?:作|算|是|做|当|属于)?(?:硬性|强制)|不限定|不挑|不限制|"
    r"不强求|不赶|宽松|无所谓|能免就免|酌情|能省就省|(?:选|允许)的话|没有.{0,6}也(?:行|成|可)|"
    r"可选|没说一定|不一定非要|尽可能|有就用|越.{1,4}越好"
)
_AFTER = re.compile(
    r"(?:实在)?(?:没有?|没它|不带|不用|不行).{0,4}也(?:没关系|没事|可以|行|成|好)|越.{1,5}越好|能免就免|长点短点都行|能用上最好|也能换"
)
_OLD = re.compile(
    r"刚才|原先|原计划|先前|从前|一开始|作废|撤掉|不用管|不再算|取消了|略过|没说一定"
)
_HARD = re.compile(r"必须|一定要|明确要求|别省|禁止|不能少|务必|只能")
_MINIMUM = re.compile(r"至少|不少于|不得少于|不短于|最少|不低于")
_MAXIMUM = re.compile(
    r"最多|至多|不(?:能|得)?超过|不长于|不能长于|不得长于|不多于|封顶|上限|以内|之内|后(?:就)?(?:必须|得|务必)(?:结束|停止|走|出发|收工)"
)
_WINDOW = re.compile(
    r"只有|只剩|腾出|还剩|还有|限时|全程|收工|时间就|时长|合计|总共|一共|就得走|给我|用时|安排|改为|改成|更正为|只能练|得练|想练|要练"
)
_NEGATIVE = re.compile(
    r"(?:不(?:要|去|许|能|允许|可以|可|准|需要|得)?|别|没有|不用|没|禁用|禁止|无须|无需|排除|避免|拒绝)(?:使用|用|拿|安排|在|去|到|选|带|任何|可用|有|借助|再|上|携带|的|一个|一对){0,3}$"
)
_GYM = {
    "place": {
        "家": r"在家|家里|家中|自己家|我家|宅家|居家|不出门|不用出门|住处|卧室|客厅|^家$",
        "健身房": r"健身房|训练馆",
        "公园": r"公园",
        "操场": r"操场",
        "宿舍": r"宿舍",
        "酒店": r"酒店",
    },
    "equipment": {
        "徒手": r"徒手|无器材|无器械|不用任何器材|不用器材|不借助器械|没(?:有)?器材",
        "弹力带": r"弹力带|阻力带|拉力带",
        "哑铃": r"哑铃",
        "杠铃": r"杠铃",
        "壶铃": r"壶铃",
        "瑜伽垫": r"瑜伽垫",
        "跳绳": r"跳绳",
        "跑步机": r"跑步机",
        "健身车": r"动感单车|健身车",
        "划船机": r"划船机",
        "椭圆机": r"椭圆机",
    },
}


def _expand(aliases: dict[str, list[str]]) -> dict[str, list[str]]:
    return {k: [*terms, *_EXTRA.get(k, "").split()] for k, terms in aliases.items()}


def _scoped(brief: str, aliases: dict[str, list[str]]) -> Iterator[str]:
    """Limit modal scope to a sentence. Never erase an active disclosure veto."""
    for sentence in re.split(r"[。!;?\n]+", base._normalize(brief)):
        clauses = list(base._clauses(sentence))
        for index, chunk in enumerate(clauses):
            if base._classify(chunk) == "forbidden":
                yield chunk
                continue
            if base._classify(chunk) == "history" or _OLD.search(chunk):
                continue
            # "主要是" and "每次要" do not mark a conditional or a preference.
            chunk = re.sub(r"(?<=主要)是", "为", chunk)
            chunk = re.sub(r"(?<=[这每本上])次要", "次需", chunk)
            following = clauses[index + 1] if index + 1 < len(clauses) else ""
            qualify = _AFTER.fullmatch(following.rstrip("啊呀吧了呢"))
            if qualify:
                # A different explicit subject starts its own preference.
                for terms in aliases.values():
                    if any(t in following for t in terms) and not any(
                        t in chunk for t in terms
                    ):
                        qualify = None
                        break
            if (
                _WISH.search(chunk) or _AFTER.fullmatch(chunk) or qualify
            ) and not _HARD.search(chunk):
                chunk = "最好" + chunk
            yield chunk


def _bounds(chunk: str) -> tuple[int, int] | None:
    """Interpret one exact duration or one bound. Bounds do not create claims."""
    if base._classify(chunk) != "required" or re.search(
        r"别人|朋友说|她|他|上面写|每组|每次休息|不是|大约|左右|车程|路程|公交车|汽车|飞机|火车|"
        r"到[0-9一二三四五六七八九十]+分钟|[-+.~]",
        chunk,
    ):
        return None
    chunk = re.split(r"(?=改成|改为|更正为)", chunk)[-1]
    matches = list(base._DURATION.finditer(chunk))
    if len(matches) != 1:
        return None
    parsed = base._durations(matches[0][0])
    value = next(iter(parsed), None)
    if value is None:
        return None
    if _MAXIMUM.search(chunk):
        return 1, value
    if _MINIMUM.search(chunk):
        return value, 1440
    if _WINDOW.search(chunk) or extract_minutes(chunk) is not None:
        return value, value
    return None


def _values(field: str, text: str) -> Iterator[tuple[str, bool]]:
    updated = re.split("改成|改为|换成|换到|更正为", text)[-1]
    if any(re.search(p, updated) for p in _GYM[field].values()):
        text = updated
    for item, pattern in _GYM[field].items():
        for m in re.finditer(pattern, text):
            denied = bool(
                _NEGATIVE.search(text[: m.start()])
                or re.match(
                    r"不要|不行|不许用|不能用|用不了|别用|没有", text[m.end() :]
                )
            )
            yield item, denied


def check_constraints(brief: str, facts: dict[str, str]) -> dict[str, str]:
    """Check conflicts for known gym values, without inventing absent evidence.

    A missing key is handled separately by the evidence gate. A free-form
    unrecognized value is not enough to assert a match or a contradiction.
    """
    errors: dict[str, str] = {}
    low, high = 1, 1440
    yes: dict[str, set[str]] = defaultdict(set)
    no: dict[str, set[str]] = defaultdict(set)
    for part in _scoped(brief, _expand(FITNESS_ALIASES)):
        if base._classify(part) != "required":
            continue
        window = _bounds(part)
        if window:
            low, high = max(low, window[0]), min(high, window[1])
        for field in _GYM:
            for item, denied in _values(field, part):
                (no if denied else yes)[field].add(item)
    if low > high:
        errors["minutes"] = "本次请求中的时长条件互相冲突，请确认可用时间。"
    elif (low, high) != (1, 1440) and "minutes" in facts:
        raw = base._normalize(str(facts["minutes"]))
        values = {base._number(raw)} if raw.isdecimal() else base._durations(raw)
        if len(values) > 1:
            errors["minutes"] = "当前快照含多个时长，请先明确有效时长。"
        actual = next(iter(values)) if len(values) == 1 else None
        if actual is not None and not low <= actual <= high:
            errors["minutes"] = "本次时长要求与当前快照不符，请确认时长或更新记录。"
    for field, label in (("place", "地点"), ("equipment", "器材")):
        if yes[field] & no[field] or (
            len(yes[field]) > 1 and (field == "place" or "徒手" in yes[field])
        ):
            errors[field] = f"请求中包含不相容的{label}条件，请明确本次要求。"
        elif field in facts:
            known = {
                name
                for name, denied in _values(field, base._normalize(str(facts[field])))
                if not denied
            }
            if known and (yes[field] - known or no[field] & known):
                errors[field] = f"本次{label}要求与当前快照不符，请核对后重试。"
    return errors


def parse_intent(brief: str, aliases: dict[str, list[str]]) -> dict[str, Any]:
    """Delegate longest literal matches, vetoes and aggregation to the v1 grammar."""
    gym = FITNESS_ALIASES.keys() <= aliases.keys()
    catalog = _expand(aliases) if gym else aliases
    chunks = []
    for chunk in _scoped(brief, catalog):
        if (
            gym
            and (_MAXIMUM.search(chunk) or _MINIMUM.search(chunk))
            and _bounds(chunk)
        ):
            # A ceiling is a required dimension; it is not a confirmed duration.
            chunk = base._DURATION.sub("时长", chunk)
        chunks.append(chunk)
    result = base.parse_intent("。".join(chunks), catalog)
    if gym:
        for key, reason in check_constraints(brief, {}).items():
            for bucket in ("required", "optional"):
                if key in result[bucket]:
                    result[bucket].remove(key)
            if key not in result["unclear"]:
                result["unclear"].append(key)
            result["reasons"][key] = reason
    return result
