"""Reconstruct the frozen 2026-12-14 synthetic fitness controls.

The original selector (sha256 6fa116572da786501ef130b767ce65f6e5694bf2b80a71dbaf1eac2d0c130bf2)
used set containment on clean four-field packages after reference verification.
All 3,200 historical baseline decisions are pinned by an independent witness in
context_study.py. These shortcuts are inappropriate for real or untrusted inputs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import combinations
from random import Random

Fields = tuple[str, ...]
FIELDS = (
    "minutes",
    "place",
    "equipment",
    "mode",
    "noise",
    "partner",
    "focus",
    "format",
)
FIXED = ("minutes", "place", "equipment")
GOAL = {
    "strength": ("equipment", "focus", "minutes"),
    "cardio": ("mode", "minutes", "noise"),
    "mobility": ("focus", "format", "minutes"),
    "mixed": ("minutes", "place", "mode"),
}
TERMS = (
    "分钟|时长|时间|空档|多久|空[余闲]|二十|20分|赶时间",
    "家|地点|场地|室内|房间|卧室|客厅|住处|居家|公寓|空间",
    "弹力|带子|器材|器械|工具|阻力|设备",
    "不跳|跳跃|蹦|腾空|冲击|离地|跑跳|跳动|动作限制",
    "安静|声音|噪|吵|静音|扰|轻声|邻|音量|动静|楼下|小声|静默",
    "单人|独|自己|伙伴|同伴|人数|搭档|一人|一个人|搭子|陪练|双人",
    "上肢|手臂|肩|胸|背部|胳膊|上身|上半身|部位|肌群|上体",
    "分组|每组|组间|按组|一组|几组|逐组|组别|每一组|提示|提醒|口令|分段|分轮",
)
SOFT = "顺便|如果|有余|最好|有空|方便|优先考虑|可以的话|另外|尽量|最好能|有条件|加分|更好|更佳|也可|其次|偏好|不是必须|非必需|不强求|次要|可选|有就|能再|额外|若能"

HISTORY = "上一次的器材、训练地点和时间都不必参考。"
N_POOLS = 32
LEGACY_ARMS = ("fixed", "old_direct", "old_selected", "old_rerank", "old_top3")


def context_pools() -> list[list[Fields]]:
    packages = list(combinations(FIELDS, 4))
    return [Random(44100 + i).sample(packages, 24) for i in range(N_POOLS)]


def _papers() -> list[Fields]:
    items = list(combinations(FIELDS, 3))
    pinned = {frozenset(x) for x in [FIXED, *GOAL.values()]}
    rest = [x for x in items if frozenset(x) not in pinned]
    omit = Random(20261214).sample(rest, 6)
    return [x for x in items if x not in omit]


PAPERS = _papers()


@dataclass(frozen=True)
class Legacy:
    weights: dict[str, int]
    paper: Fields
    top3: Fields

    @classmethod
    def plan(cls, brief: str, goal: str) -> Legacy:
        chunks = re.split(r"[，,。；;！!?？\n]", brief)
        weights = {}
        for field, pattern in zip(FIELDS, TERMS, strict=True):
            scores = [
                2 if re.search(SOFT, c) else 10 for c in chunks if re.search(pattern, c)
            ]
            weights[field] = max(scores, default=0) + int(field in GOAL[goal])
        paper = max(PAPERS, key=lambda p: sum(weights[k] for k in p))
        top3 = tuple(sorted(FIELDS, key=weights.__getitem__, reverse=True)[:3])
        return cls(weights, paper, top3)

    def pick(self, pool: list[Fields]) -> dict[str, Fields | None]:
        def score(x: Fields) -> int:
            return sum(self.weights[k] for k in x)

        def matches(p: Fields) -> list[Fields]:
            return [x for x in pool if set(p).issubset(x)]

        passed = matches(self.paper)
        return {
            "fixed": next(iter(matches(FIXED)), None),
            "old_direct": max(pool, key=score),
            "old_selected": next(iter(passed), None),
            "old_rerank": max(passed, key=score, default=None),
            "old_top3": next(iter(matches(self.top3)), None),
        }
