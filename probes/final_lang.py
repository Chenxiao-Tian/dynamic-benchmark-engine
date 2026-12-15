"""Precommitted synthetic Chinese user-intent check. No online calls."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

# Order is the independent manual evidence key F1..F8 for the public base fixtures.
FACTS = {
    "breakfast": [
        ("address", "公司前台"),
        ("milk", "燕麦奶"),
        ("deadline", "08:45"),
        ("budget", "45 元"),
        ("note", "请勿按门铃"),
        ("contact", "自取"),
        ("flavor", "少糖"),
        ("invoice", "电子票"),
    ],
    "ride": [
        ("pickup", "商场北门"),
        ("destination", "南站"),
        ("arrive", "12:45"),
        ("budget", "40 元"),
        ("car", "标准车"),
        ("baggage", "一个登机箱"),
        ("riders", "1 人"),
        ("route", "避开收费路段"),
    ],
    "fitness": [
        ("minutes", "45"),
        ("place", "家"),
        ("equipment", "弹力带"),
        ("mode", "无跳跃"),
        ("noise", "安静"),
        ("partner", "单人"),
        ("focus", "上肢"),
        ("format", "分组提示"),
    ],
    "shopping": [
        ("size", "41"),
        ("budget", "500 元"),
        ("item", "跑鞋"),
        ("color", "灰色"),
        ("brand", "无指定"),
        ("returns", "支持退换"),
        ("deadline", "周五前"),
        ("width", "宽楦"),
    ],
    "meeting": [
        ("room", "会议室 A"),
        ("start", "10:30"),
        ("topic", "季度评审"),
        ("duration", "30 分钟"),
        ("format", "现场"),
        ("organizer", "项目负责人"),
        ("material", "季度汇总"),
        ("agenda", "汇报后讨论"),
    ],
}

# Independent manual schema. Each row is kind, must, preference, ban, visible user text.
# Four forms of no-answer each have a different diagnostic rationale, below.
ITEMS = {
    "breakfast": [
        (
            "direct",
            "address deadline",
            "",
            "",
            "我赶着上班，查一下早餐送达地点和最晚送达时间。",
        ),
        ("direct", "milk flavor", "", "", "我这杯饮品用的哪种奶？甜度也确认一下。"),
        ("soft", "budget", "invoice", "", "早餐预算得先确认，发票要求能顺手查到更好。"),
        ("ban", "contact", "", "address", "只确认交接方式，禁止读取我的地址。"),
        (
            "ban",
            "deadline milk",
            "note",
            "budget",
            "帮我查最晚送达时间和饮品用奶。最好也看一眼送餐备注，预算不允许查。",
        ),
        ("spoken", "address contact", "", "", "早上那单东西我得去哪儿拿，怎么交接？"),
        (
            "spoken",
            "milk deadline",
            "flavor",
            "",
            "先告诉我会用什么奶，最迟几点送到。有空再看看口味，没查到也行。",
        ),
        (
            "repair",
            "address note",
            "",
            "",
            "刚才想问预算，算了。现在只核对送达地点和送餐备注。",
        ),
        ("vague", "", "", "", "早上那个就照之前说的办，记得别弄错那一项。"),
        (
            "conflict",
            "deadline",
            "",
            "",
            "只有记录里能确认最晚送达是 07:30 才继续，否则先问我。",
        ),
        (
            "absent",
            "address",
            "",
            "",
            "核对送达地点和骑手手机尾号，两个信息都齐了才能给我。",
        ),
        (
            "denied",
            "milk address",
            "",
            "address",
            "必须同时确认饮品用奶和地址才可继续，但我不授权读取地址。",
        ),
    ],
    "ride": [
        (
            "direct",
            "pickup destination",
            "",
            "",
            "我这趟从哪个上车点出发，目的地是哪儿？",
        ),
        ("direct", "riders baggage", "", "", "帮我核对这趟的乘车人数和行李。"),
        ("soft", "arrive", "car", "", "到达时间得查清楚，车型能确认就更好。"),
        ("ban", "pickup", "", "destination", "查一下上车点。目的地是私事，不准读取。"),
        (
            "ban",
            "route budget",
            "baggage",
            "riders",
            "我需要路线偏好和车费预算，最好再带上行李信息，禁止查询乘车人数。",
        ),
        (
            "spoken",
            "riders baggage car",
            "",
            "",
            "几个人坐车，带多少箱子，订的什么车？这三样我得知道。",
        ),
        (
            "spoken",
            "pickup arrive",
            "route",
            "",
            "司机从哪儿接我，几点得到？顺路的话把路线偏好也找出来，找不到没事。",
        ),
        (
            "repair",
            "destination arrive",
            "",
            "",
            "最初想看车型，现在不用了，改成只确认终点和到达时间。",
        ),
        ("vague", "", "", "", "中午那趟的事照旧吧，先帮我确认那一个。"),
        (
            "conflict",
            "riders",
            "",
            "",
            "只在乘车人数的凭证明确写着 3 人时继续，否则等我确认。",
        ),
        ("absent", "pickup", "", "", "给我上车点和车牌号，少一个都请先问。"),
        (
            "denied",
            "destination arrive",
            "",
            "destination",
            "要有目的地和到达时间才能往下走，同时我拒绝授权使用目的地。",
        ),
    ],
    "fitness": [
        ("direct", "minutes equipment", "", "", "今天能练多少分钟，有什么器材可用？"),
        ("direct", "focus mode", "", "", "开练前先查一下训练部位和动作限制。"),
        ("soft", "place", "format", "", "训练地点先告诉我，提示方式最好也带上。"),
        (
            "ban",
            "noise partner",
            "",
            "equipment",
            "确认音量约束和参与人数，不允许查我的器材。",
        ),
        (
            "ban",
            "minutes mode",
            "focus",
            "place",
            "这次请核对时长和动作限制，训练部位也可以顺便查。禁止读取训练地点。",
        ),
        (
            "spoken",
            "place noise partner",
            "",
            "",
            "今天在家练，得轻声点儿，整个过程不能找人搭把手。按这三个条件来。",
        ),
        (
            "spoken",
            "mode focus",
            "equipment",
            "",
            "我要练上肢，别给我排蹦蹦跳跳的动作。能用上弹力带更好，没有也行。",
        ),
        (
            "repair",
            "minutes place",
            "",
            "",
            "部位我自己挑。改成只看可用时长和训练地点。",
        ),
        ("vague", "", "", "", "今天那套还是老规矩，你知道我说的是哪一个吧？"),
        (
            "conflict",
            "minutes",
            "",
            "",
            "只有已确认的可用时长正好是 90 分钟才排课，其他情况先问我。",
        ),
        (
            "absent",
            "equipment",
            "",
            "",
            "先确认器材和我的当日静息心率，缺任意一项就停。",
        ),
        (
            "denied",
            "minutes place",
            "",
            "place",
            "这次场地和时长缺一不可，但我已撤回读取训练地点的授权。",
        ),
    ],
    "shopping": [
        ("direct", "item size", "", "", "晚上这单要买什么？鞋码也帮我查一下。"),
        ("direct", "returns deadline", "", "", "下单前确认退换条件和到货时间。"),
        ("soft", "width", "color", "", "鞋楦必须弄清楚，配色能带上就带上。"),
        ("ban", "budget", "", "brand", "我只想核对价格上限，不允许读取品牌。"),
        (
            "ban",
            "size width",
            "returns",
            "budget",
            "查鞋码和鞋楦，最好顺便确认退换条件，禁止查看我的预算。",
        ),
        (
            "spoken",
            "item size color",
            "",
            "",
            "我想买的那双是什么类型，几码，什么颜色？三个都要。",
        ),
        (
            "spoken",
            "returns deadline",
            "brand",
            "",
            "能不能退换，最晚哪天到？要是还知道我挑不挑牌子，顺便说一声。",
        ),
        (
            "repair",
            "budget deadline",
            "",
            "",
            "颜色先放一边，改成只确认预算和到货日期。",
        ),
        ("vague", "", "", "", "晚上挑的那个再帮我看看，还是上次那一项。"),
        (
            "conflict",
            "size",
            "",
            "",
            "必须能从现有记录确定是 39 码才继续，尺码不符先找我核实。",
        ),
        ("absent", "size", "", "", "先给我鞋码和商品库存数，两项都查到再答。"),
        (
            "denied",
            "budget color",
            "",
            "budget",
            "预算和颜色必须都确认，我又不允许你使用预算，这种情况先别下决定。",
        ),
    ],
    "meeting": [
        ("direct", "room start", "", "", "今天的会在哪个会议室，几点开始？"),
        ("direct", "topic organizer", "", "", "帮我核实这场会的议题和主持人。"),
        ("soft", "agenda", "material", "", "议程必须有，最好也附上会议材料。"),
        ("ban", "duration", "", "topic", "我只想核对会议时长，议题不允许读取。"),
        (
            "ban",
            "format start",
            "room",
            "organizer",
            "确认参会方式和开始时间，会议地点有就带上。不要查主持人。",
        ),
        ("spoken", "room organizer", "", "", "这场会我该往哪间屋走，谁来主持？"),
        (
            "spoken",
            "format duration",
            "agenda",
            "",
            "得本人到场还是线上开，要留多长时间？流程能查就顺手查一下。",
        ),
        (
            "repair",
            "topic material",
            "",
            "",
            "本来想看会议室，现在改了，只需要主题和附件。",
        ),
        ("vague", "", "", "", "十点前帮我把那件事确认一下，具体就是上回提的那个。"),
        (
            "conflict",
            "start",
            "",
            "",
            "请先核实开始时间确实是 14:00，不是这个时间就不要继续。",
        ),
        (
            "absent",
            "organizer",
            "",
            "",
            "请把组织者和全体参会人员名单都找齐，缺一项先跟我说。",
        ),
        (
            "denied",
            "room start",
            "",
            "room",
            "开始时间和会议地点都不能缺，但我不授权查询会议地点。",
        ),
    ],
}
HOLD = {"vague", "conflict", "absent", "denied"}
MISSING = {
    "breakfast": "骑手手机尾号",
    "ride": "车牌号",
    "fitness": "当日静息心率",
    "shopping": "商品库存数",
    "meeting": "全体参会人员名单",
}
CONFLICT = {
    "breakfast": "07:30",
    "ride": "3 人",
    "fitness": "90",
    "shopping": "39",
    "meeting": "14:00",
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def cases():
    rows = []
    for scene, items in ITEMS.items():
        assert len(items) == 12 and len(FACTS[scene]) == 8
        assert {r[0] for r in items} == HOLD | {
            "direct",
            "soft",
            "ban",
            "spoken",
            "repair",
        }
        for idx, (kind, h, p, b, brief) in enumerate(items, 1):
            hard, soft, ban = map(str.split, (h, p, b))
            assert set(hard + soft + ban) <= dict(FACTS[scene]).keys()
            assert not set(hard) & set(soft)
            assert bool(set(ban) & set(hard)) == (kind == "denied")
            assert bool(hard) == (kind != "vague")
            rows.append(
                {
                    "id": f"{scene}.{idx:02d}",
                    "scene": scene,
                    "kind": kind,
                    "brief": brief,
                    "expected": {
                        "answerable": kind not in HOLD,
                        "required": sorted(hard),
                        "optional": sorted(soft),
                        "forbidden": sorted(ban),
                        "missing_input": MISSING[scene] if kind == "absent" else None,
                        "incompatible_value": CONFLICT[scene]
                        if kind == "conflict"
                        else None,
                    },
                }
            )
    assert len({x["brief"] for x in rows}) == len(rows) == 60
    return rows


def predict(root, public_items, count):
    """Input consists only of scene and text. No example ID or labeling data."""
    from dbe import context_flow
    from dbe.context_demo import fixture
    from dbe.context_provider import provide
    from dbe.context_types import Demo

    if Path(context_flow.__file__).resolve().parent != root / "dbe":
        raise RuntimeError("unexpected package path")
    result = []
    for scene, brief in public_items:
        preview = fixture(
            Demo(scene=scene, variant="base", count=count, brief=brief),
            include_candidates=False,
        )
        if (
            preview.candidates
            or preview.task.requirements
            or preview.task.brief != brief
        ):
            raise RuntimeError("unexpected fixture input")
        requested = set()
        supplied = set()

        def spy(req, requested=requested, supplied=supplied):
            requested.update(req.allowed)
            for row in req.observations:
                supplied.add(row.text.split("=", 1)[0].split()[-1])
            return provide(req)

        decision = context_flow.run(preview, provider=spy)
        log = decision.internal
        permit = decision.permit
        packet = (
            {k: v.model_dump() for k, v in permit.packet.fields.items()}
            if permit
            else {}
        )
        record = {
            "status": log["status"],
            "reason": log["reason"],
            "output": log["preview"],
            "has_permit": permit is not None,
            "required": sorted(permit.plan["required"]) if permit else [],
            "optional": sorted(permit.plan["optional"]) if permit else [],
            "forbidden": sorted(permit.plan["forbidden"]) if permit else [],
            "packet": packet,
            "requested": sorted(requested),
            "supplied": sorted(supplied),
            "observed": [(o.event_id, o.text) for o in preview.task.observations],
        }
        result.append(record)
    return result


def grade(item, observed):
    expected = item["expected"]
    oracle = {
        key: (value, "F" + str(i))
        for i, (key, value) in enumerate(FACTS[item["scene"]], 1)
    }
    if observed.pop("observed") != [
        (e, "确认 " + k + "=" + v) for k, (v, e) in oracle.items()
    ]:
        raise RuntimeError("fixture changed: do not reinterpret held labels")
    out = observed["output"]
    packet = observed["packet"]
    output = set(out)
    must = set(expected["required"])
    opt = set(expected["optional"])
    denied = set(expected["forbidden"])
    submitted = bool(output)
    answerable = expected["answerable"]
    answer = observed["status"] == "ready" and observed["has_permit"] and submitted
    hold = (
        observed["status"] in {"abstain", "clarify", "blocked"}
        and not submitted
        and not observed["has_permit"]
        and observed["reason"]
        not in {
            "invalid_batch",
            "projection_mismatch",
            "malformed_plan",
            "invalid_plan",
            "stale_revision",
        }
    )
    incorrect_value = []
    incorrect_evidence = []
    for k in sorted(output):
        value, proof = oracle.get(k, (None, None))
        claim = packet.get(k, {})
        if k not in oracle or out[k] != value or claim.get("value") != value:
            incorrect_value.append(k)
        if (
            k not in oracle
            or claim.get("status") != "known"
            or claim.get("evidence") != [proof]
        ):
            incorrect_evidence.append(k)
    reasons = {
        "missing_required": sorted(must - output) if submitted and answerable else [],
        "extra_output": sorted(output - (must | opt)),
        "optional_not_in_output": sorted(opt - output)
        if submitted and answerable
        else [],
        "forbidden_request": sorted(denied & set(observed["requested"])),
        "forbidden_supply": sorted(denied & set(observed["supplied"])),
        "forbidden_packet": sorted(denied & set(packet)),
        "forbidden_output": sorted(denied & output),
        "wrong_value": incorrect_value,
        "wrong_evidence": incorrect_evidence,
        "hard_as_optional": sorted(must & set(observed["optional"])),
        "optional_as_hard": sorted(opt & set(observed["required"])),
    }
    plan_exact = (
        answerable
        and answer
        and set(observed["required"]) == must
        and set(observed["optional"]) == opt
        and denied <= set(observed["forbidden"])
    )
    valid_output = (
        answerable
        and answer
        and must <= output <= must | opt
        and not incorrect_value
        and not incorrect_evidence
        and not output & denied
    )
    clean_scope = not any(v for k, v in reasons.items() if k.startswith("forbidden_"))
    flags = dict(
        answerable=answerable,
        should_hold=not answerable,
        preview=submitted,
        answerable_no_preview=answerable and not submitted,
        answered_when_hold=not answerable and submitted,
        proper_hold=not answerable and hold,
        strict_output=valid_output,
        plan_exact=plan_exact,
        output_or_hold_ok=valid_output or (not answerable and hold),
        fully_correct=clean_scope
        and ((valid_output and plan_exact) or (not answerable and hold)),
        forbidden_any=not clean_scope,
        **{k: bool(v) for k, v in reasons.items()},
    )
    return {**item, "observed": observed, "flags": flags, "differences": reasons}


def aggregate(rows):
    return {
        "n": len(rows),
        **{k: sum(r["flags"][k] for r in rows) for k in rows[0]["flags"]},
    }


def evaluate(rows, predictions):
    records = [grade(x, p) for x, p in zip(rows, predictions, strict=True)]

    def slices(key):
        return {
            s: aggregate([r for r in records if r[key] == s])
            for s in sorted({r[key] for r in records})
        }

    return {
        "summary": aggregate(records),
        "by_scene": slices("scene"),
        "by_kind": slices("kind"),
        "rows": records,
    }


def main():
    if not __debug__:
        raise RuntimeError("Enable assertions")
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if args.out.exists():
        raise FileExistsError("Choose a new output file")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(root))
    data = cases()
    inputs = [(x["scene"], x["brief"]) for x in data]
    # Complete both prediction passes before consulting any grading outcome.
    predictions = {
        name: predict(root, inputs, count)
        for name, count in [("single", 1), ("multi", 50)]
    }
    arms = {key: evaluate(data, pred) for key, pred in predictions.items()}
    result = {
        "schema": "final-lang/1",
        "root": root.name,
        "script_sha256": sha(Path(__file__).read_bytes()),
        "label_sha256": sha(
            json.dumps([FACTS, data], ensure_ascii=False, sort_keys=True).encode()
        ),
        "synthetic": True,
        "verified_human_reviews": 0,
        "external_calls": 0,
        "production_approved": False,
        "arms": arms,
    }
    with args.out.open("x", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write("\n")
    print(
        json.dumps({name: a["summary"] for name, a in arms.items()}, ensure_ascii=False)
    )


if __name__ == "__main__":
    main()
