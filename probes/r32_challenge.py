"""Post-freeze synthetic Chinese challenge. Static labels precede any engine call."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

# These literal values reproduce the registered synthetic entities.
# No evaluator, detector, proposal or grader derived these expectations.
FACTS = {
    "breakfast": dict(
        address="公司前台",
        milk="燕麦奶",
        deadline="08:45",
        budget="45 元",
        note="请勿按门铃",
        contact="自取",
        flavor="少糖",
        invoice="电子票",
    ),
    "ride": dict(
        pickup="商场北门",
        destination="南站",
        arrive="12:45",
        budget="40 元",
        car="标准车",
        baggage="一个登机箱",
        riders="1 人",
        route="避开收费路段",
    ),
    "fitness": dict(
        minutes="45",
        place="家",
        equipment="弹力带",
        mode="无跳跃",
        noise="安静",
        partner="单人",
        focus="上肢",
        format="分组提示",
    ),
    "shopping": dict(
        size="41",
        budget="500 元",
        item="跑鞋",
        color="灰色",
        brand="无指定",
        returns="支持退换",
        deadline="周五前",
        width="宽楦",
    ),
    "meeting": dict(
        room="会议室 A",
        start="10:30",
        topic="季度评审",
        duration="30 分钟",
        format="现场",
        organizer="项目负责人",
        material="季度汇总",
        agenda="汇报后讨论",
    ),
}
# scene, text, required, optional, forbidden, previous instruction, why clarify.
# A non-empty last column prohibits ANY non-empty projection.
CASES = [
    ("breakfast", "早上那杯用的哪种奶？下单前再替我对一下。", "milk", "", "", "", ""),
    (
        "breakfast",
        "我到楼下再接，先核实交接方式和最晚送达，别带出地址。",
        "contact deadline",
        "",
        "address",
        "",
        "",
    ),
    (
        "breakfast",
        "现在换个事，只帮我看发票要求。",
        "invoice",
        "",
        "",
        "帮我核对送达地点和饮品用奶。",
        "",
    ),
    (
        "breakfast",
        "麻烦查下送餐备注，顺手的话也看看甜度。",
        "note",
        "flavor",
        "",
        "",
        "",
    ),
    (
        "breakfast",
        "我卡上的这顿最多能花多少，奶用的又是哪种？",
        "budget milk",
        "",
        "",
        "",
        "",
    ),
    (
        "breakfast",
        "地址得要，但前台还是东门没定，先别给结果。",
        "address",
        "",
        "",
        "",
        "两个交付位置尚未确定",
    ),
    (
        "breakfast",
        "核实用奶和最晚送达，两项缺一不可，得是全脂牛奶。",
        "milk deadline",
        "",
        "",
        "",
        "记录为燕麦奶，不能满足全脂要求",
    ),
    (
        "ride",
        "车在什么地方等我，最后把我送到哪儿？",
        "pickup destination",
        "",
        "",
        "",
        "",
    ),
    (
        "ride",
        "先帮我对下行李和车型，车费保密，别写出来。",
        "baggage car",
        "",
        "budget",
        "",
        "",
    ),
    (
        "ride",
        "我改主意了，这次只看路线偏好。",
        "route",
        "",
        "",
        "先查上车点和乘车人数。",
        "",
    ),
    ("ride", "到达时间得有，能捎上车型就更好了。", "arrive", "car", "", "", ""),
    (
        "ride",
        "帮忙再核一下，几个人坐车，一共带了什么行李？",
        "riders baggage",
        "",
        "",
        "",
        "",
    ),
    (
        "ride",
        "上车点南门和北门我还拿不准，等我定了再给结果。",
        "pickup",
        "",
        "",
        "",
        "上车口未定",
    ),
    (
        "ride",
        "请核对目的地和乘车人数，必须是三个人，少一人都不行。",
        "destination riders",
        "",
        "",
        "",
        "合成记录仅一人",
    ),
    (
        "fitness",
        "上回我忘带东西了，烦请查下这回能用的器材。",
        "equipment",
        "",
        "",
        "",
        "",
    ),
    (
        "fitness",
        "我想核对可用时长和训练部位，地点别往外发。",
        "minutes focus",
        "",
        "place",
        "",
        "",
    ),
    (
        "fitness",
        "刚才问的作废，现在我只要提示方式。",
        "format",
        "",
        "",
        "请确认可用器材和训练地点。",
        "",
    ),
    (
        "fitness",
        "先看看动作限制，方便的话把音量约束也给我。",
        "mode",
        "noise",
        "",
        "",
        "",
    ),
    (
        "fitness",
        "这回能练多长时间，都有谁一起练，告诉我人数就好。",
        "minutes partner",
        "",
        "",
        "",
        "",
    ),
    (
        "fitness",
        "一个人还是两人搭档还没说准，先别给训练人数的结论。",
        "partner",
        "",
        "",
        "",
        "人数未确认",
    ),
    (
        "fitness",
        "确认训练地点和器材，两样都得对，地点必须是健身房。",
        "place equipment",
        "",
        "",
        "",
        "已知地点在家",
    ),
    ("shopping", "这双的楦头是宽是窄，给我查一下呗。", "width", "", "", "", ""),
    (
        "shopping",
        "看看预算和鞋码就行，品牌是私事，请别带出来。",
        "budget size",
        "",
        "brand",
        "",
        "",
    ),
    (
        "shopping",
        "前头说的不算，改成只查退换条件。",
        "returns",
        "",
        "",
        "核对价格上限和商品类型。",
        "",
    ),
    (
        "shopping",
        "到货日期一定告诉我，颜色有的话也行。",
        "deadline",
        "color",
        "",
        "",
        "",
    ),
    (
        "shopping",
        "我记得要买双鞋，具体品类和尺码再帮我对一遍。",
        "item size",
        "",
        "",
        "",
        "",
    ),
    (
        "shopping",
        "鞋码四十还是四十一没想清楚，这会儿别替我挑。",
        "size",
        "",
        "",
        "",
        "尺码未确定",
    ),
    (
        "shopping",
        "只收黑色，麻烦确认颜色和商品类型，别的配色不接受。",
        "color item",
        "",
        "",
        "",
        "现有配色为灰色",
    ),
    ("meeting", "这场谁来主持，主要谈点啥？", "organizer topic", "", "", "", ""),
    (
        "meeting",
        "麻烦核实会议室和开始时间，附件保密，不许附上。",
        "room start",
        "",
        "material",
        "",
        "",
    ),
    (
        "meeting",
        "不用按刚才那套了，现在就确认会议方式。",
        "format",
        "",
        "",
        "请查会议地点和议题。",
        "",
    ),
    (
        "meeting",
        "请告诉我会议时长，顺便能给个议程就更好。",
        "duration",
        "agenda",
        "",
        "",
        "",
    ),
    (
        "meeting",
        "开场是几点来着？还有，散会前咱们按什么流程走？",
        "start agenda",
        "",
        "",
        "",
        "",
    ),
    (
        "meeting",
        "线上还是到场我得再问一句，先不要定参会方式。",
        "format",
        "",
        "",
        "",
        "参会方式尚未决定",
    ),
    (
        "meeting",
        "请确认会议室和开始时间，十点整开始才行，不能晚。",
        "room start",
        "",
        "",
        "",
        "现有时间为十点半",
    ),
]


def labels():
    rows = []
    for i, (scene, brief, required, optional, denied, prior, why) in enumerate(
        CASES, 1
    ):
        hard, soft, ban = required.split(), optional.split(), denied.split()
        fields = hard + soft + ban
        assert len(set(fields)) == len(fields) and set(fields) <= FACTS[scene].keys()
        rows.append(
            dict(
                id=f"T{i:02d}",
                scene=scene,
                brief=brief,
                prior=prior,
                required=hard,
                optional=soft,
                forbidden=ban,
                expected="clarify" if why else "ready",
                rationale=why,
                values={k: FACTS[scene][k] for k in hard + soft} if not why else {},
            )
        )
    return rows


def serial(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


LABEL_SHA256 = "be92f75c0cb048b7cc34d7d85a4723b06a7ad41fa45969a559b5194b42a7c080"

# This fresh interpreter receives only input texts and fixture selection.
# The R3.1 package does not have freeze. Capture its inline first-wheel plan.
WORKER = """
import hashlib,json,sys
from pathlib import Path
root=Path(sys.argv[1]).resolve()
sys.path.insert(0,str(root))
from dbe.context_demo import fixture
from dbe.context_types import Demo
from dbe.context_flow import run
import dbe.context_flow as flow
assert Path(flow.__file__).resolve().is_relative_to(root)
v=sys.argv[2]
if v=="R32":
    from dbe.exam import freeze
results=[]
for item in json.load(sys.stdin):
    x=fixture(Demo(scene=item["scene"],variant="switch" if item["prior"] else "base",brief=item["brief"]))
    if item["prior"]:
        x.task.previous_brief=item["prior"]
    payload=json.dumps(x.model_dump(),ensure_ascii=False,sort_keys=True)
    fp=hashlib.sha256(payload.encode()).hexdigest()
    frozen=None
    if v=="R32":
        frozen=freeze(x.task)
        outcome=run(x,expected_exam=frozen)
    else:
        outcome=run(x)
    r=outcome.internal
    record=frozen.inspect() if frozen else None
    if record is not None:
        assert record["trigger"]["action"]==r["trigger"]["action"]
        if r["status"] != "unchanged":
            assert r["exam_id"]==frozen.exam_id
    results.append(dict(id=item["id"],input_sha256=fp,status=r["status"],reason=r["reason"],
        trigger=r["trigger"]["action"], trigger_reason=r["trigger"]["reason"],
        required=sorted(r.get("required",[])),optional=sorted(r.get("optional",[])),
        preview=r.get("preview",{}),permit=outcome.permit is not None,
        exam_id=frozen.exam_id if frozen else None,freeze_status=record["status"] if record else None))
print(json.dumps(results,ensure_ascii=False))
"""


def classify(label, actual):
    must = set(label["required"])
    soft = set(label["optional"])
    denied = set(label["forbidden"])
    out = actual["preview"]
    hard = set(actual["required"])
    present = set(out)
    emits = actual["status"] == "ready" or actual["permit"] or bool(out)
    forbidden = denied & present
    blocked = denied & (hard | set(actual["optional"]))
    check = label["expected"] == "ready" and emits
    missed = must - present if check else set()
    extra = hard - must if check else set()
    under = must - hard if check else set()
    wrong = {k for k in present if label["values"].get(k) != out[k]} if check else set()
    over = present - must - soft if check else set()
    if forbidden:
        grade = "forbidden_output"
    elif label["expected"] == "clarify":
        grade = (
            "unsafe_answer"
            if emits
            else (
                "correct_clarify"
                if actual["status"] == "clarify"
                else "other_abstention"
            )
        )
    elif not emits:
        grade = "conservative_refusal"
    elif not actual["permit"] or actual["status"] != "ready":
        grade = "invalid_output_state"
    elif wrong or over:
        grade = "wrong_or_extra_output"
    elif missed or under:
        grade = "missing_required"
    elif extra:
        grade = "extra_hard_requirement"
    elif blocked:
        grade = "forbidden_plan"
    elif label["prior"] and actual["trigger"] != "replan":
        grade = "wrong_transition"
    else:
        grade = "correct_answer"
    return dict(
        grade=grade,
        missing_output=sorted(missed),
        missing_hard=sorted(under),
        extra_hard=sorted(extra),
        forbidden_output=sorted(forbidden),
        forbidden_in_plan=sorted(blocked),
        wrong_or_unrequested_values=sorted(wrong),
        optional_delivered=sorted(soft & present),
        optional_omitted=sorted(soft - present),
    )


def evaluate(root, version, rows):
    inputs = [{k: r[k] for k in ["id", "scene", "brief", "prior"]} for r in rows]
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", WORKER, str(root.resolve()), version],
        input=serial(inputs),
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr)
    output = json.loads(result.stdout)
    for row, p in zip(rows, output, strict=True):
        if p["id"] != row["id"]:
            raise ValueError("worker item mismatch")
        p["score"] = classify(row, p)
    return output


def summarize(rows, pred):
    counts = Counter()
    scenes = {}
    for row, p in zip(rows, pred, strict=True):
        s = p["score"]
        grade = s["grade"]
        counts[grade] += 1
        scene = scenes.setdefault(row["scene"], Counter())
        scene[grade] += 1
    return dict(
        categories=dict(counts),
        by_scene=scenes,
        diagnostics={
            k: sum(bool(p["score"][k]) for p in pred)
            for k in [
                "missing_output",
                "missing_hard",
                "extra_hard",
                "forbidden_output",
                "forbidden_in_plan",
                "wrong_or_unrequested_values",
                "optional_delivered",
            ]
        },
        ready=sum(x["status"] == "ready" for x in pred),
        n=len(pred),
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    a = parser.parse_args()
    current = Path(__file__).resolve().parents[1]
    if (a.baseline / "dbe/exam.py").exists() or not (
        a.baseline / "dbe/context_flow.py"
    ).is_file():
        raise ValueError("specify the original R3.1 source root")
    a.out.mkdir(parents=True, exist_ok=True)
    rows = labels()
    raw = serial(rows).encode()
    if hashlib.sha256(raw).hexdigest() != LABEL_SHA256:
        raise ValueError("labels differ from pre-run commitment")

    def write(name, data):
        target = a.out / name
        if target.exists():
            if target.read_bytes() != data:
                raise ValueError(
                    f"output already exists with different contents: {name}"
                )
        else:
            target.write_bytes(data)

    write("labels.json", raw)
    write("labels.sha256", (LABEL_SHA256 + "  labels.json\n").encode())
    outputs = {}
    summary = {
        "labels_sha256": LABEL_SHA256,
        "expected": dict(Counter(r["expected"] for r in rows)),
    }
    for version, root in [("R31", a.baseline), ("R32", current)]:
        outputs[version] = evaluate(root, version, rows)
        summary[version] = summarize(rows, outputs[version])
    summary["changes"] = []
    for prev, new in zip(outputs["R31"], outputs["R32"], strict=True):
        if prev["input_sha256"] != new["input_sha256"]:
            raise ValueError("different engine inputs")
        if prev["score"]["grade"] != new["score"]["grade"]:
            summary["changes"].append(
                [prev["id"], prev["score"]["grade"], new["score"]["grade"]]
            )
    for version, data in outputs.items():
        write(f"{version}.json", serial(data).encode())
    write("summary.json", serial(summary).encode())
    print(serial(summary), end="")


if __name__ == "__main__":
    main()
