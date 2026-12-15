"""Bounded Chinese intent grammar for the examiner.

The parser identifies *dimensions* to check, never new observation records or
grants. A negative physical constraint ("不要跳") still needs checking. A
disclosure restriction vetoes the field even when another clause requests it.
Callers must require clarification for missing goals or unresolved fields.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterator
from typing import Any

FITNESS_ALIASES: dict[str, list[str]] = {
    "minutes": "分钟 时长 时间 小时 刻钟 空档 多久 空余 限时 赶时间".split(),
    "place": "在家 家里 家中 居家 宅家 不出门 不用出门 地点 场地 室内 房间 卧室 客厅 住处 公寓 健身房".split(),
    "equipment": "弹力带 带子 器材 器械 工具 阻力带 设备 哑铃 瑜伽垫 徒手".split(),
    "mode": "不跳 别跳 不能跳 不要跳 跳跃 跳动 蹦 腾空 冲击 离地 跑跳 动作限制".split(),
    "noise": "安静 声音 声响 出声 噪 吵 静音 打扰 轻声 邻居 音量 动静 楼下 小声 静默".split(),
    "partner": "单人 独自 自己 伙伴 同伴 人数 搭档 一人 一个人 搭子 陪练 双人 别人辅助 没人配合".split(),
    "focus": "上肢 下肢 手臂 肩 胸 背部 胳膊 上身 上半身 部位 肌群 上体 腿部".split(),
    "format": "分组 每组 组间 按组 一组 几组 逐组 组别 每一组 提示 提醒 口令 分段 分轮".split(),
}

_HISTORY = re.compile(
    r"上(?:一)?[回次个周月]|昨天|昨晚|前天|之前|以前|曾经|过去|历史|以往|原来|原本|此前"
)
_NOW = re.compile(r"这(?:一)?[次回]|本次|现在|今天|今晚|当前|接下来|这回|刚刚|如今")
_HARD = re.compile(r"必须|务必|必需|一定要|不可缺|只能|只有|只剩|仅剩")
_SOFT = re.compile(
    r"最好|尽量|尽可能|优先|如果|要是|方便的话|可以的话|有条件|顺便|偏好|希望能|若能|可选"
    r"|更好|更佳|更方便|也行|可有可无|并?非必[需须]|不强求|不(?:是)?必[需须]|加分|次要|有余|有空|有就用|可用$"
)
_UNCLEAR = re.compile(
    r"可能|或许|待确认|不确定|不清楚|说不准|未定|未知|是否|还是|或者|没有决定|好像|大概|不一定"
)
_VETO = re.compile(
    r"(?:不[许想准可要能愿]?|别|勿|拒绝|禁止|无需|不必|不得|未|无权)(?:允许)?(?:再|向.{1,8}|对外|继续|给.{1,8})?"
    r"(?:发(?!出声)|分享|提供|传给|传递|共享|公开|披露|记录|显示|上传|暴露|透露|查询|提交|展示|附上|泄露"
    r"|授权|读取|采集|访问|获取|收集|交付|调用|查看|参考|考虑|沿用|提及|包含|带上|使用数据)"
    r"|撤(?:回|销)(?:了)?授权|已撤权|保密|隐去|隐藏|屏蔽|禁止外传|排除|忽略|(?:不[要许准能]?|别|勿|禁止|无需|不得)再?使?用.{0,8}(?:步数|地址|定位|位置|记录|数据)"
)
_EXPLANATIONS = {
    "required": "本次任务提出的约束，需要在试卷中核验该维度。",
    "optional": "可选偏好或可用资源，不能挤掉必要条件。",
    "forbidden": "用户限制引用或披露，排除该维度。",
    "unclear": "当前表达存在歧义或不确定性，需先确认。",
    "history": "历史信息，未用作本次要求。",
}


def _normalize(text: str) -> str:
    return re.sub(r"[^\S\n]+", "", unicodedata.normalize("NFKC", text).casefold())


def _clauses(brief: str) -> Iterator[str]:
    """Keep short adjacent lists together, but isolate changed time and priority."""
    for sentence in re.split(r"[。!;?\n]+", _normalize(brief)):
        prefix = ""
        for chunk in re.split(r",|但是?|不过|然而", sentence):
            if not chunk:
                continue
            if re.fullmatch(
                r"(?:如果)?方便(?:的话)?|可以的话|有条件的话|如果可以|尽量|最好|必须",
                chunk,
            ):
                prefix = chunk
                continue
            # Do not detach a veto from the field it qualifies, e.g.
            # “不许发今天的步数”.
            active = _NOW.search(chunk)
            if (
                active
                and _HISTORY.search(chunk[: active.start()])
                and not _VETO.search(chunk)
            ):
                yield prefix + chunk[: active.start()]
                prefix = ""
                chunk = chunk[active.start() :]
            yield prefix + chunk
            prefix = ""


def _classify(chunk: str) -> str:
    if _HISTORY.search(chunk) and not _NOW.search(chunk):
        # Historical facts are ignored, but a restriction on sharing historical
        # data remains active even when the record itself is old.
        return (
            "forbidden"
            if _VETO.search(re.sub("参考|考虑|沿用", "", chunk))
            else "history"
        )
    if _VETO.search(chunk):
        return "forbidden"
    if _UNCLEAR.search(chunk.replace("尽可能", "")):
        return "unclear"
    if _SOFT.search(chunk) and not _HARD.search(chunk.replace("不是必须", "")):
        return "optional"
    return "required"


# Durations are finite, positive statements in a controlled grammar. Never
# convert a range, a deadline or a previous plan to a confirmed availability.
_NUMBER = r"[0-9零〇一二三四五六七八九十百千万两]+"
_UNIT = r"分钟|分(?=$)|个半小时|半小时|个?小时|刻钟"
_DURATION = re.compile(rf"(?P<number>{_NUMBER})(?P<unit>{_UNIT})|半个?小时")
_SPAN = rf"(?:{_NUMBER}(?:{_UNIT})|半个?小时)"
_UNSAFE_DURATION = re.compile(
    rf"[-+.负]|{_NUMBER}(?:~|至|到|或|、|和|与){_NUMBER}|不到|不足|以内|以上|之内|不超过|不少于|至少|最多|左右|约|差不多|不是|不够|没有|不想|不止|多于|少于|超过|如果|大概|每组|休息|[“”‘’「」\"]|(?:分钟|小时)(?:后|前|内|左右)"
)
# Matching a unit identifies a dimension, not a user assertion. Accept only a
# direct instruction or a first-person statement with a bounded suffix.
_INDIRECT = re.compile(
    r"[?‘’“”《》「」\"]|说|转述|示例|举例|假如|如果|假设|能否|不确定"
)
_DECLARATION = re.compile(
    rf"(?:我|今天|本次|这次|现在|上午|下午|今晚|中午|午休|开会前|接下来|目前){{0,3}}"
    rf"(?:(?:从{_SPAN})?"
    r"(?:改成|改为|更正为)|空出|只有|仅剩|只剩下?|还剩下?|还有|我有|开会前有|有空|能练|总共|全程|"
    r"限时|合计只给|可用时长[为是:]?|训练时长[为是:]?|时间缩短到|给我排|帮我安排|请安排|安排)"
    rf"{_SPAN}(?:的时间)?(?:可以|用来|做|能|来)?"
    r"(?:训练|锻炼|运动|健身|有氧|力量|拉伸|活动度练习|练习)?(?:了|就好)?"
)
_CORRECTION = re.compile(rf"不是{_NUMBER}分钟,是{_NUMBER}分钟")
_DIGITS = "零一二三四五六七八九"


def _number(text: str) -> int | None:
    if text.isascii() and text.isdecimal() and len(text) <= 4:
        return int(text)
    if text == "两":
        return 2
    if len(text) == 1 and text in _DIGITS:
        return _DIGITS.index(text)
    if re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?", text):
        left, right = text.split("十")
        return 10 * _DIGITS.index(left or "一") + _DIGITS.index(right or "零")
    return None


def _durations(brief: str) -> set[int | None]:
    values: set[int | None] = set()
    for chunk in _clauses(brief):
        if _classify(chunk) in ("optional", "history", "forbidden"):
            continue
        # Only a marked correction displaces an old numeric statement.
        chunk = re.split("改成|改为|更正为", chunk)[-1]
        if chunk.startswith("不是") and "是" not in chunk[2:]:
            continue
        for match in _DURATION.finditer(chunk):
            if _UNSAFE_DURATION.search(chunk) or _classify(chunk) == "unclear":
                values.add(None)
                continue
            if match["number"] is None:
                values.add(30)
                continue
            n = _number(match["number"])
            if not n:
                values.add(None)
                continue
            unit = match["unit"]
            amount = n
            if unit.endswith("小时"):
                amount = 60 * n + 30 * int("半" in unit)
            elif unit == "刻钟":
                amount = 15 * n
            values.add(amount if amount <= 1440 else None)
    return values


def extract_minutes(brief: str) -> int | None:
    """Return a single explicit proposed duration. Never change signed facts."""
    values = _durations(brief)
    if len(values) != 1 or None in values or _INDIRECT.search(_normalize(brief)):
        return None
    if _CORRECTION.fullmatch(_normalize(brief).strip("。")) or any(
        _classify(chunk) == "required" and _DECLARATION.fullmatch(chunk)
        for chunk in _clauses(brief)
    ):
        return next(iter(values))
    return None


def parse_intent(brief: str, aliases: dict[str, list[str]]) -> dict[str, Any]:
    """Match literal aliases. Results are ordered by the schema, not the brief.

    Unclear and forbidden may overlap in a conflicting request. No active field
    means the caller must abstain. No answers, labels or inferred permissions
    enter the decision.
    """
    by_term: dict[str, set[str]] = defaultdict(set)
    for field, terms in aliases.items():
        for alias in terms:
            term = _normalize(alias)
            if term:
                by_term[term].add(field)
    pattern = (
        re.compile(
            "|".join(re.escape(s) for s in sorted(by_term, key=len, reverse=True))
        )
        if by_term
        else None
    )
    mentions: dict[str, set[str]] = defaultdict(set)
    for chunk in _clauses(brief):
        if not pattern:
            continue
        # Split inline preferences only if they refer to a different field.
        boundary = re.search("最好|尽量|优先", chunk)
        parts = [chunk]
        if (
            boundary
            and boundary.start()
            and not _HISTORY.search(chunk)
            and not _VETO.search(chunk)
        ):
            left, right = chunk[: boundary.start()], chunk[boundary.start() :]
            prior = {k for m in pattern.finditer(left) for k in by_term[m[0]]}
            following = {k for m in pattern.finditer(right) for k in by_term[m[0]]}
            if prior and following and not prior & following:
                parts = [left, right]
        for part in parts:
            kind = _classify(part)
            for match in pattern.finditer(part):
                fields = by_term[match[0]]
                for field in fields:
                    if len(fields) > 1 and kind != "history":
                        mentions[field].add("unclear")
                    mentions[field].add(kind)
    if "minutes" in aliases:
        durations = _durations(brief)
        if len(durations) > 1 or None in durations:
            mentions["minutes"].add("unclear")
        elif durations:
            mentions["minutes"].add("required")

    result: dict[str, Any] = {
        "required": [],
        "optional": [],
        "forbidden": [],
        "unclear": [],
        "reasons": {},
    }
    for field in aliases:
        if field not in mentions:
            continue
        kinds = mentions[field]
        if "forbidden" in kinds:
            result["forbidden"].append(field)
            if kinds - {"forbidden", "history"}:
                result["unclear"].append(field)
                result["reasons"][field] = "请求与限制冲突，继续禁止披露并请求澄清。"
            else:
                result["reasons"][field] = _EXPLANATIONS["forbidden"]
            continue
        chosen = next(
            k for k in ("unclear", "required", "optional", "history") if k in kinds
        )
        result["reasons"][field] = _EXPLANATIONS[chosen]
        if chosen != "history":
            result[chosen].append(field)
    return result
