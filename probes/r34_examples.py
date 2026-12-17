"""Original R3.4 offline fixtures. Handwritten expectations never call the engine."""

from copy import deepcopy


def _at(hm: str) -> str:
    return f"2026-12-17T{hm}:00+08:00"


def _rule(field: str, minimum: int, target: str, why: str) -> dict:
    return {
        "id": f"{field}_ge_{minimum}",
        "when": {"field": field, "op": ">=", "value": str(minimum)},
        "require": [target],
        "why": why,
    }


def _version(purpose, required, optional=(), forbidden=(), rules=()):
    return {
        "purpose": purpose,
        "required": list(required),
        "optional": list(optional),
        "forbidden": list(forbidden),
        "rules": list(rules),
    }


class _Story:
    def __init__(self, name, title, summary, labels, versions):
        self.booking = "booking." + name
        self.name = name
        self.rows = []
        self.steps = []
        self.case = {
            "id": name,
            "title": title,
            "summary": summary,
            "booking": self.booking,
            "merchant": {
                "id": name,
                "name": title,
                "initial_version": "v1",
                "dbe_purpose": "reserve",
                "fields": {
                    key: {"label": label, "tier": tier}
                    for key, (label, tier) in labels.items()
                },
                "versions": versions,
            },
            "observations": self.rows,
            "steps": self.steps,
        }

    def add(
        self,
        hm,
        kind,
        text,
        *,
        entity=None,
        source=None,
        revision=0,
        until=None,
        arrived=None,
    ):
        stamp = _at(hm)
        number = len(self.rows) + 1
        actor = "owner"
        if kind == "policy":
            actor, entity, source = "merchant", "merchant." + self.name, "console"
        elif source == "scale":
            actor = "service"
        self.rows.append(
            {
                "id": f"{self.name}-obs-{number}",
                "event_id": f"{self.name}-event-{number}",
                "entity": entity or self.booking,
                "source": source or ("form" if kind == "fact" else "consent_page"),
                "actor": actor,
                "revision": revision,
                "kind": kind,
                "text": text,
                "occurred_at": stamp,
                "observed_at": stamp,
                "available_at": _at(arrived) if arrived else stamp,
                "valid_from": stamp,
                "valid_to": _at(until) if until else None,
                "access": [f"guest/{self.name}/reserve"],
            }
        )

    def check(self, hm, event, status, **eligible):
        self.steps.append(
            {"at": _at(hm), "event": event, "status": status, "eligible": eligible}
        )


def _gallery():
    story = _Story(
        "gallery",
        "展馆团体参观",
        "展馆把留电话的门槛从 7 人降到 5 人。原来的 6 人团首次落入新范围。",
        {
            "party": ("参观人数", "S1"),
            "slot": ("参观场次", "S1"),
            "guide": ("讲解语言", "S1"),
            "phone": ("联络电话", "S2"),
        },
        {
            v: _version(
                "安排团体参观",
                ["party", "slot"],
                ["guide"],
                rules=[_rule("party", n, "phone", f"{n} 人及以上须留联络电话")],
            )
            for v, n in (("v1", 7), ("v2", 5))
        },
    )
    story.add("08:50", "fact", "确认 party=6")
    story.add("08:51", "fact", "确认 slot=午场")
    story.add("08:52", "fact", "确认 guide=普通话")
    story.add("08:53", "fact", "确认 phone=模拟分机 063")
    story.add("08:55", "consent", "授权 v1")
    base = dict(party="6", slot="午场", guide="普通话")
    story.check("09:00", "6 人未达旧门槛，电话留在本地。", "ready", **base)
    story.add("09:05", "policy", "发布 v2")
    story.check("09:05", "门槛降到 5 人，电话需要重新授权。", "needs_consent", **base)
    story.add("09:10", "consent", "授权 v2", revision=1)
    story.check(
        "09:10", "领队同意新版，电话可用。", "ready", **base, phone="模拟分机 063"
    )
    story.add("09:15", "permission", "撤销授权 phone")
    story.check("09:15", "领队撤回电话授权，当前团体仍须留电话。", "abstain", **base)
    story.add("09:20", "fact", "更正 party=4", revision=1)
    story.check(
        "09:20",
        "改为 4 人，不再需要电话。",
        "ready",
        party="4",
        slot="午场",
        guide="普通话",
    )
    story.add("09:25", "fact", "更正 party=6", revision=2)
    story.check("09:25", "恢复为 6 人，电话授权仍未恢复。", "abstain", **base)
    return story.case


def _hall():
    story = _Story(
        "hall",
        "排练厅预订",
        "人数门槛上调，旧的布景图停止使用。新增的可选门牌文字单独等授权。",
        {
            "size": ("演职人数", "S1"),
            "hall": ("排练厅", "S1"),
            "mic": ("话筒数量", "S1"),
            "layout": ("布景图", "S2"),
            "sign": ("门牌文字", "S2"),
        },
        {
            "v1": _version(
                "准备排练场地",
                ["size", "hall"],
                ["layout"],
                rules=[_rule("size", 6, "mic", "6 人及以上须指定话筒数量")],
            ),
            "v2": _version(
                "准备排练场地",
                ["size", "hall"],
                ["sign"],
                ["layout"],
                [_rule("size", 10, "mic", "10 人及以上须指定话筒数量")],
            ),
        },
    )
    story.add("09:50", "fact", "确认 size=8")
    story.add("09:51", "fact", "确认 hall=北厅")
    story.add("09:52", "fact", "确认 layout=草图甲")
    story.add("09:53", "fact", "确认 sign=合唱排练")
    story.add("09:54", "consent", "授权 v1")
    base = dict(size="8", hall="北厅")
    story.check(
        "10:00", "8 人达到旧门槛，还缺话筒数量。", "clarify", **base, layout="草图甲"
    )
    story.add("10:05", "fact", "确认 mic=2")
    story.check(
        "10:05",
        "补充 2 支话筒，旧版要求已满足。",
        "ready",
        **base,
        mic="2",
        layout="草图甲",
    )
    story.add("10:10", "policy", "发布 v2")
    story.check("10:10", "门槛升至 10 人，禁用布景图。新门牌可选。", "ready", **base)
    story.add("10:15", "fact", "更正 size=12", revision=1)
    larger = dict(size="12", hall="北厅", mic="2")
    story.check("10:15", "改为 12 人，旧授权已覆盖话筒数量。", "ready", **larger)
    story.add("10:20", "consent", "授权 v2", revision=1)
    story.check(
        "10:20", "同意新版后，门牌文字也可用。", "ready", **larger, sign="合唱排练"
    )
    story.add("10:25", "fact", "更正 size=9", revision=2)
    story.check(
        "10:25",
        "改为 9 人，话筒数量退出清单。",
        "ready",
        size="9",
        hall="北厅",
        sign="合唱排练",
    )
    return story.case


def _studio():
    story = _Story(
        "studio",
        "运动课程预约",
        "适配器材来自个人档案。旧订单的确认、当前订单的确认和器材记录的有效期分别核验。",
        {
            "course": ("课程", "S1"),
            "slot": ("上课场次", "S1"),
            "aid": ("适配器材", "S3"),
            "locker": ("储物柜", "S1"),
        },
        {"v1": _version("准备适配课程", ["course", "slot", "aid"], ["locker"])},
    )
    story.add(
        "08:10", "fact", "确认 aid=前臂托架", entity="person.guest", source="profile"
    )
    story.add("08:15", "confirm", "本单确认 aid", entity="booking.prior")
    story.add("10:55", "fact", "确认 course=伸展课")
    story.add("10:56", "fact", "确认 slot=下午班")
    base = dict(course="伸展课", slot="下午班")
    story.check("11:00", "本单还没有任何版本授权。", "blocked")
    story.add("11:05", "consent", "授权 v1")
    story.check(
        "11:05", "同意本版，旧订单的器材确认不能沿用。", "needs_consent", **base
    )
    story.add("11:10", "confirm", "本单确认 aid")
    story.check("11:10", "学员为本单确认前臂托架。", "ready", **base, aid="前臂托架")
    story.add(
        "11:15",
        "fact",
        "更正 aid=坐姿支架",
        entity="person.guest",
        source="profile",
        revision=1,
        until="11:25",
    )
    story.check("11:15", "档案改为坐姿支架，需确认新的器材。", "needs_consent", **base)
    story.add("11:20", "confirm", "本单确认 aid", revision=1)
    story.check("11:20", "学员确认本次使用坐姿支架。", "ready", **base, aid="坐姿支架")
    story.check("11:25", "记录到期，重新询问学员，不回退到旧器材。", "clarify", **base)
    return story.case


def _dispatch():
    story = _Story(
        "dispatch",
        "展品配送",
        "重量决定是否安排搬运设备。撤回重量授权后，设备要求也要消失。迟到的旧读数不得改写结果。",
        {
            "zone": ("交接区", "S1"),
            "slot": ("交接时段", "S1"),
            "kg": ("重量（千克）", "S2"),
            "lift": ("搬运设备", "S2"),
        },
        {
            "v1": _version(
                "调度展品配送",
                ["zone", "slot"],
                ["kg"],
                rules=[_rule("kg", 30, "lift", "达到 30 千克须指定搬运设备")],
            )
        },
    )
    story.add("11:50", "fact", "确认 zone=东区")
    story.add("11:51", "fact", "确认 slot=傍晚")
    story.add("11:52", "fact", "确认 kg=24", source="scale")
    story.add("11:55", "consent", "授权 v1")
    base = dict(zone="东区", slot="傍晚")
    story.check("12:00", "称重 24 千克，无需设备。", "ready", **base, kg="24")
    story.add("12:05", "fact", "更正 kg=42", source="scale", revision=2)
    story.check("12:05", "更正为 42 千克，还缺设备选择。", "clarify", **base, kg="42")
    story.add("12:10", "fact", "确认 lift=手推车")
    story.check(
        "12:10", "选择手推车，设备要求已满足。", "ready", **base, kg="42", lift="手推车"
    )
    story.add("12:15", "permission", "撤销授权 kg")
    story.check("12:15", "撤回重量，设备要求同步消失。", "ready", **base)
    story.add("12:20", "permission", "恢复授权 kg", revision=1)
    story.check(
        "12:20",
        "恢复重量授权，重新核验设备要求。",
        "ready",
        **base,
        kg="42",
        lift="手推车",
    )
    story.add(
        "12:02", "fact", "更正 kg=26", source="scale", revision=1, arrived="12:25"
    )
    story.check(
        "12:25",
        "12:02 的旧读数迟到，仍以 42 千克为准。",
        "ready",
        **base,
        kg="42",
        lift="手推车",
    )
    return story.case


def cases() -> list[dict]:
    """Fresh mutable examples, with no shared expected answers or policy state."""
    return deepcopy([_gallery(), _hall(), _studio(), _dispatch()])
