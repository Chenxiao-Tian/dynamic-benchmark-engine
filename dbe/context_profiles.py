"""Profiles bind a purpose, audience and finite vocabulary. Figures are synthetic."""

from dataclasses import dataclass
from typing import Literal

from .intent import FITNESS_ALIASES
from .selection import FITNESS_LABELS

SceneName = Literal["breakfast", "ride", "fitness", "shopping", "meeting"]


@dataclass(frozen=True)
class Profile:
    title: str
    recipient: str
    purpose: str
    labels: dict[str, str]
    aliases: dict[str, list[str]]


def profile(
    title: str, recipient: str, purpose: str, fields: dict[str, str]
) -> Profile:
    terms = {k: v.split("|") for k, v in fields.items()}
    return Profile(
        title, recipient, purpose, {k: vs[0] for k, vs in terms.items()}, terms
    )


PROFILES: dict[str, Profile] = {
    "breakfast": profile(
        "早餐配送",
        "food",
        "delivery",
        {
            "address": "送达地点|地址|送到哪里|送餐地点",
            "milk": "饮品用奶|牛奶|奶型|哪种奶|燕麦奶",
            "deadline": "最晚送达|送达时间|几点送到",
            "budget": "预算|上限",
            "note": "送餐备注|备注",
            "contact": "交接方式|免接触|交接",
            "flavor": "口味|甜度",
            "invoice": "发票要求|发票",
        },
    ),
    "ride": profile(
        "午间打车",
        "ride",
        "commute",
        {
            "pickup": "上车点|接车地点|哪里上车",
            "destination": "目的地|终点|去哪里",
            "arrive": "到达时间|几点到|抵达时间",
            "budget": "预算|车费",
            "car": "车型|车种",
            "baggage": "行李",
            "riders": "乘车人数|几个人",
            "route": "路线偏好|路线",
        },
    ),
    "fitness": Profile(
        "下午健身", "fitness", "workout", FITNESS_LABELS, FITNESS_ALIASES
    ),
    "shopping": profile(
        "晚间购物",
        "shopping",
        "self",
        {
            "size": "鞋码|尺码|欧码",
            "budget": "预算|价格上限",
            "item": "商品类型|品类|买什么",
            "color": "颜色|配色",
            "brand": "品牌",
            "returns": "退换条件|退货|退换",
            "deadline": "到货时间|到货日期",
            "width": "鞋楦|脚宽",
        },
    ),
    "meeting": profile(
        "会议安排",
        "calendar",
        "meeting",
        {
            "room": "会议地点|会议室|会场",
            "start": "开始时间|几点开始",
            "topic": "议题|主题",
            "duration": "会议时长|会议多久",
            "format": "会议方式|参会方式",
            "organizer": "主持人|组织者",
            "material": "会议材料|附件",
            "agenda": "议程|流程",
        },
    ),
}
