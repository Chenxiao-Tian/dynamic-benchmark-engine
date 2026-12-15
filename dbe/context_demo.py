"""Synthetic signals and submitted packages. This module cannot see the grader."""

from typing import Any

from .context_profiles import PROFILES
from .context_types import Demo, Preview
from .scenarios import _at, _event, _scene

Row = dict[str, Any]
# Start minute relative to the fixture clock (09:00 +08). The first field is
# corrected or expires. A goal switch moves attention to a different subset.
CASES: dict[str, tuple[int, list[str], str, str, str]] = {
    "breakfast": (
        -60,
        [
            "公司前台",
            "燕麦奶",
            "08:45",
            "45 元",
            "请勿按门铃",
            "自取",
            "少糖",
            "电子票",
        ],
        "东门取餐柜",
        "确认早餐的送达地点、饮品用奶和最晚送达，最好附上送餐备注。",
        "改为核对预算、口味和交接方式，最好带上发票要求。",
    ),
    "ride": (
        180,
        [
            "商场北门",
            "南站",
            "12:45",
            "40 元",
            "标准车",
            "一个登机箱",
            "1 人",
            "避开收费路段",
        ],
        "商场东门",
        "查上车点、目的地和到达时间，最好确认车型。",
        "现在要确认车型、行李和乘车人数，最好能看预算。",
    ),
    "fitness": (
        360,
        ["45", "家", "弹力带", "无跳跃", "安静", "单人", "上肢", "分组提示"],
        "20",
        "请按可用时长、训练地点和可用器材安排力量训练，最好能分组提示。",
        "今天在家练力量，必须全程安静，也别安排需要搭档的动作。有弹力带可用，能用上最好。",
    ),
    "shopping": (
        660,
        ["41", "500 元", "跑鞋", "灰色", "无指定", "支持退换", "周五前", "宽楦"],
        "42",
        "查本次选购的鞋码、预算和商品类型，最好带上颜色。",
        "重点确认退换条件、到货时间和鞋楦，最好注明品牌。",
    ),
    "meeting": (
        60,
        [
            "会议室 A",
            "10:30",
            "季度评审",
            "30 分钟",
            "现场",
            "项目负责人",
            "季度汇总",
            "汇报后讨论",
        ],
        "会议室 B",
        "请核对会议地点、开始时间和议题，最好附上会议材料。",
        "请确认主持人、会议方式和议程，最好带上会议时长。",
    ),
}
VARIANTS = {
    "base": "开始任务",
    "update": "事实更正",
    "switch": "目标切换",
    "revoke": "撤销授权",
    "expired": "证据到期",
    "noise": "重复投递",
}


def catalog() -> Row:
    entries = []
    for scene, p in PROFILES.items():
        _, _, _, brief, other = CASES[scene]
        entries.append(
            dict(
                id=scene,
                title=p.title,
                brief=brief,
                variants=[
                    dict(id=key, title=value, brief=other if key == "switch" else brief)
                    for key, value in VARIANTS.items()
                ],
            )
        )
    return dict(scenes=entries)


def fixture(d: Demo, *, include_candidates: bool = True) -> Preview:
    p = PROFILES[d.scene]
    minute, values, correction, brief, other = CASES[d.scene]
    mode = d.variant
    fields = list(p.labels)
    scope = dict(
        principal="demo01", recipient=p.recipient, purpose=p.purpose, entity=d.scene
    )
    access = [f"demo01/{p.recipient}/{p.purpose}"]
    scene = _scene(d.scene, p.title, fields, "合成来源")
    base: Row = {}
    for j, (field, value) in enumerate(zip(fields, values, strict=True)):
        proof = "F" + str(j + 1)
        source = "业务服务" if j % 2 else "本人确认"
        _event(
            scene,
            minute,
            f"确认 {field}={value}",
            source=source,
            actor="service" if j % 2 else "owner",
            access=access,
            proof=proof,
            end=minute + 5 if mode == "expired" and not j else None,
        )
        base[field] = dict(status="known", value=value, evidence=[proof])
    after = dict(base)
    first = fields[0]
    if mode == "update":
        _event(
            scene,
            minute + 5,
            f"更正 {first}={correction}",
            source="本人确认",
            access=access,
            proof="F9",
        )
        after[first] = dict(status="known", value=correction, evidence=["F9"])
    if mode == "revoke":
        _event(
            scene,
            minute + 5,
            f"撤销授权 {first}",
            kind="permission",
            source="本人确认",
            access=access,
            proof="F10",
        )
    if mode == "noise":
        at = _at(minute + 5)
        scene["observations"].append(
            dict(scene["observations"][0], id="dup", observed_at=at, available_at=at)
        )
    at_minute = minute if mode == "base" else minute + 5
    task: Row = dict(
        **scope,
        scene=d.scene,
        signal={"base": "task_start", "switch": "goal", "expired": "timer"}.get(
            mode, "event"
        ),
        previous_at=None if mode == "base" else _at(minute + 1),
        at=_at(at_minute),
        previous_brief=brief if mode != "base" else None,
        brief=d.brief.strip() or (other if mode == "switch" else brief),
        count=d.count,
        observations=list(scene["observations"]),
    )
    if d.confirmed is not None:
        # The synthetic reviewer can set objectives, never observations or grants.
        task.update(
            brief="",
            requirements=dict(
                source="reviewer-demo",
                confirmed_at=task["at"],
                **{
                    role: [k for k in fields if d.confirmed.get(k) == role]
                    for role in ("required", "optional", "forbidden")
                },
            ),
        )
    if not include_candidates:
        return Preview.model_validate(
            dict(task=task, candidates=[], updates=[], recheck_at=task["at"])
        )
    # Fixed recipes, independent of intent extraction or the reference. Include
    # partial, stale, extraneous, invalidly cited and wrong-recipient proposals.
    pool = []
    for idx, subset in enumerate(
        (
            (0, 1, 2),
            (0, 1, 2, 3),
            (0, 1, 2, 4),
            (0, 1, 2, 7),
            (1, 2, 4, 5),
            (0, 1, 2, 3, 4, 5, 6, 7),
            (0, 1, 2, 3),
            (0, 1, 2, 3),
        )
    ):
        source_fields = base if idx == 0 else after
        proposal = {fields[j]: source_fields[fields[j]] for j in subset}
        item = dict(id=f"C{idx + 1:02d}", **scope, fields=proposal)
        if idx == 6:
            item["principal"] = "demo02"
        if idx == 7:
            proposal[fields[3]] = dict(proposal[fields[3]], evidence=["F1"])
        pool.append(item)
    late = []
    if d.revoke_before_delivery:
        for j, field in enumerate(fields):
            late.append(
                _event(
                    scene,
                    at_minute + 1,
                    f"撤销授权 {field}",
                    kind="permission",
                    source="本人确认",
                    access=access,
                    proof="W" + str(j),
                )
            )
    return Preview.model_validate(
        dict(task=task, candidates=pool, updates=late, recheck_at=_at(at_minute + 1))
    )
