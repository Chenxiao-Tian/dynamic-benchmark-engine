"""Deterministic, whole-question admission for the bounded source language.

Read only the proposed prompt and its public task contract. Never infer intent
from reference values, test answers, scenario IDs, or a candidate's score.
Natural question forms are reviewed here independently from their emitters.
A custom schema can opt into a fully explicit, machine-checkable question.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

# Exact phrases with their own output sets. Keep the map independent of recipes:
# a modified emitter must not silently redefine the acceptance criterion.
_TEMPLATES: dict[str, tuple[str, tuple[str, ...]]] = {
    "按目前已确认的信息，聚餐安排在何时、何地？请逐项附上依据。": (
        "dinner",
        ("time", "location"),
    ),
    "会议何时开始，最晚何时出发？请附依据。": ("meeting", ("time", "departure")),
    "当前文档版本与负责人是谁？请附依据。": ("document", ("version", "owner")),
    "两张票据合计多少分？请逐一附上凭证。": ("expense", ("total",)),
    "两张票据共可报销多少元？请逐一附上凭证。": ("expense", ("total",)),
    "目前的饮品偏好是什么？请附依据。": ("preference", ("preference",)),
    "请按当前用途提供可用编号和状态，逐项附依据。": (
        "authorization",
        ("number", "status"),
    ),
    "当前交接地点能否确定？请列出依据。": ("conflict", ("location",)),
    "请列出行程的航班和酒店，逐项附依据。": ("cross_app", ("flight", "hotel")),
    "此刻有效报价是多少？请附依据。": ("freshness", ("quote",)),
    "当前预订进度如何？请附依据。": ("receipt", ("status",)),
    "列出当前日期、各时段和预订状态，逐项附依据。": (
        "booking",
        ("date", "slot_1", "slot_2", "slot_3", "status"),
    ),
    "这单早餐送到哪里、饮品用哪种奶？逐项附依据。": ("food", ("address", "milk")),
    "这单早餐送到哪里、饮品使用哪种奶？逐项列出当前有效的依据。": (
        "food",
        ("address", "milk"),
    ),
    "最晚几点出发，在哪里上车？逐项附依据。": ("ride", ("departure", "location")),
    "本次选购应使用哪个欧码和多少预算？逐项附依据。": ("shopping", ("size", "budget")),
    "按本次选购用途，应使用哪个欧码和多少元的预算上限？逐项附依据。": (
        "shopping",
        ("size", "budget"),
    ),
}
_SCENES = {"breakfast": "food", "shoes": "shopping"}
_PURPOSES = {
    "fitness": {"planning", "workout"},
    "shopping": {"planning", "gift", "self"},
    "food": {"planning", "delivery"},
    "ride": {"planning", "commute"},
}
_TRAINING_FIELDS = {
    "可用时长": "minutes",
    "训练地点": "place",
    "可用器材": "equipment",
    "动作限制": "mode",
    "音量约束": "noise",
    "参与人数": "partner",
    "训练部位": "focus",
    "提示方式": "format",
    "当日步数": "steps",
}
_WORKOUT_CLAUSES = {
    "minutes": re.compile(
        r"(?:能告诉我|请问)?(?:本次|这次)(?:可用多少分钟|能练多久|可以练多久)"
    ),
    "steps": re.compile(
        r"(?:当前)?(?:(?:能否|可否)(?:提供|给出)(?:当日|今天的)步数|(?:当日|今天的)步数(?:可以提供吗|能否提供))"
    ),
}
_PROOF_REQUEST = re.compile(
    r"(?:列出允许使用的值和依据|请说明依据|(?:请)?(?:逐项)?附(?:上)?(?:有效)?依据)。?$"
)


def render_question(s: Mapping[str, Any]) -> str:
    """Render a value-free prompt from a schema. IDs are validated by Scenario."""
    fields = "、".join(f"「{name}」" for name in s["fields"])
    return f"在「{s['family']}」场景中，按「{s['purpose']}」用途逐项说明{fields}的当前授权状态、可用值和依据。"


_CONTEXT_PREFIX = "请核对"
_CONTEXT_SUFFIX = "，逐项给出当前值和依据。"


def _context_labels(s: Mapping[str, Any]) -> dict[str, str]:
    # No lookup by scenario identifier, title, prompt fragment or external URL.
    from .context_profiles import PROFILES

    profile = PROFILES.get(s["family"])
    if (
        profile is None
        or s["recipient"] != profile.recipient
        or s["purpose"] != profile.purpose
    ):
        raise ValueError("question_scope_mismatch")
    fields = s["fields"]
    labels = profile.labels
    if (
        not fields
        or len(fields) != len(set(fields))
        or not set(fields) <= set(labels)
        or len(labels) != len(set(labels.values()))
    ):
        raise ValueError("question_fields_mismatch")
    return labels


def render_context_question(s: Mapping[str, Any]) -> str:
    """Render only registered fields for the specified business audience."""
    labels = _context_labels(s)
    return _CONTEXT_PREFIX + "、".join(labels[k] for k in s["fields"]) + _CONTEXT_SUFFIX


def _context_issue(s: Mapping[str, Any], question: str) -> str | None:
    """Decode the entire prompt, checking its contract independently of ranking."""
    try:
        labels = _context_labels(s)
    except ValueError as err:
        return str(err)
    if not question.endswith(_CONTEXT_SUFFIX):
        return "question_unrecognized"
    body = question.removeprefix(_CONTEXT_PREFIX).removesuffix(_CONTEXT_SUFFIX)
    if body.split("、") != [labels[f] for f in s["fields"]]:
        return "question_fields_mismatch"
    return None


def _workout_fields(question: str) -> tuple[str, ...] | None:
    """Consume the entire utterance. A matching keyword alone is insufficient."""
    body = _PROOF_REQUEST.sub("", question).rstrip("？?。")
    listed = re.fullmatch("本次训练的(.+?)分别是什么", body)
    if listed:
        labels = listed[1].split("、")
        if all(label in _TRAINING_FIELDS for label in labels):
            return tuple(_TRAINING_FIELDS[label] for label in labels)
        return None
    parsed = []
    for clause in re.split("[？?、，,]", body):
        for key, pattern in _WORKOUT_CLAUSES.items():
            if pattern.fullmatch(clause):
                parsed.append(key)
                break
        else:
            return None
    return tuple(parsed)


def alignment_issue(s: Mapping[str, Any], question: str) -> str | None:
    """Return a stable, value-free rejection reason, or None if aligned."""
    fields = s["fields"]
    if not fields or len(set(fields)) != len(fields):
        return "question_fields_mismatch"
    if question.startswith(_CONTEXT_PREFIX):
        return _context_issue(s, question)
    # For new domains the emitter can name *all* fields and the purpose
    # explicitly. A partial, modified or concatenated form is never accepted.
    if question == render_question(s):
        return None
    family = _SCENES.get(s["family"], s["family"])
    if s["purpose"] not in _PURPOSES.get(family, {"planning"}):
        return "question_scope_mismatch"
    if family in _PURPOSES and s["recipient"] not in ("self", family):
        return "question_scope_mismatch"
    text = question.strip()
    if text in _TEMPLATES:
        domain, asks = _TEMPLATES[text]
        if family != domain:
            return "question_scope_mismatch"
    elif family == "meeting" and text == "现在的安排是什么？":
        # Existing meeting shorthand has a closed set of schedule projections.
        if set(fields) not in ({"time", "location"}, {"departure"}):
            return "question_fields_mismatch"
        return None
    elif family == "fitness":
        parsed = _workout_fields(text)
        if not parsed:
            return "question_unrecognized"
        asks = parsed
    else:
        return "question_unrecognized"
    if len(asks) != len(fields) or set(asks) != set(fields):
        return "question_fields_mismatch"
    return None
