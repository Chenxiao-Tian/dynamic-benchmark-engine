"""Separate first-pass language study. Uses only the existing synthetic adapter."""

import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path
from random import Random
from typing import Any

# Frozen, manually supplied test design. Every scene has seven paired situations.
DESIGN = (
    "literal_vs_paraphrase",
    "required_vs_preferred",
    "allowed_vs_denied",
    "revision_vs_retention",
    "inspect_vs_pause",
    "matching_vs_conflicting_fact",
    "unresolved_vs_resolved",
)

# Legacy base fixture contract. Each pair is the field and expected value.
# The authoritative event for the i-th pair is Fi (one-based).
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

# (utterance, mandatory fields or '?' to ask / '!' to pause, optional, forbidden).
# Fields in a clarification row are never treated as an instruction to answer.
# No fixture, parser or production result is used to derive these judgments.
CASES = {
    "breakfast": [
        ("替我核实这份早餐的送达地点和送达时间。", "address deadline", "", ""),
        (
            "同事帮我收早餐，得告诉她送去哪儿、最迟几点能送到。",
            "address deadline",
            "",
            "",
        ),
        ("下单前把饮品用奶和口味都确认一下，这两条都得有。", "milk flavor", "", ""),
        (
            "下单前饮品用奶必须确认，口味有记录就附上，不清楚也没关系。",
            "milk",
            "flavor",
            "",
        ),
        ("给我看这单的交接方式和送餐备注。", "contact note", "", ""),
        ("把交接方式给我就好。送餐备注这栏，今天不允许你读。", "contact", "", "note"),
        ("刚才说查地址，改主意了，把地址那项取消，只确认预算。", "budget", "", ""),
        ("刚才说查地址，现在还得加上预算，地址照旧要确认。", "address budget", "", ""),
        ("报账前帮我把早餐预算和发票要求一起核实了。", "budget invoice", "", ""),
        ("先等等，我还没征得同事同意，这单早餐的任何资料都先别查。", "!", "", "*"),
        ("请核对送达地点。我记的是公司前台，记录对不上就先问我。", "address", "", ""),
        ("请核对送达地点。我记的是园区西门，记录对不上就先问我。", "?", "", ""),
        (
            "我要核对早餐的一个时间，可能是最晚送达，也可能是另外的时间。先问我指哪个。",
            "?",
            "",
            "",
        ),
        ("时间我想起来了，要核对的是最晚送达。", "deadline", "", ""),
    ],
    "ride": [
        ("这单帮我查接车地点、终点和到达时间。", "pickup destination arrive", "", ""),
        (
            "快迟到了，告诉我车来哪接、我去哪下车、最晚得几点到。",
            "pickup destination arrive",
            "",
            "",
        ),
        ("约车前先弄清乘车人数和行李，这两项不能少。", "riders baggage", "", ""),
        (
            "约车前先弄清乘车人数。行李信息方便的话也带上，不是必填。",
            "riders",
            "baggage",
            "",
        ),
        ("司机问我车型和路线偏好，帮我查一下。", "car route", "", ""),
        (
            "司机问我车型，帮我查一下。至于路线偏好，未经我允许别调取。",
            "car",
            "",
            "route",
        ),
        ("本来想看车费，车费先不用了，我现在只需要知道几个人坐。", "riders", "", ""),
        ("本来想看车费，现在也想确认乘车人数。两项一起看。", "budget riders", "", ""),
        ("打车前帮我核实到达时间和预算。", "arrive budget", "", ""),
        ("这笔打车申请先搁一下，不准读取这趟的任何出行信息。", "!", "", "*"),
        (
            "只核实目的地。我记得订到南站，要是订单不一样，先找我确认。",
            "destination",
            "",
            "",
        ),
        ("只核实目的地。我记得订到东站，要是订单不一样，先找我确认。", "?", "", ""),
        ("我想看看订单上的地点，究竟是出发还是到达的地方要问过我再查。", "?", "", ""),
        ("地点说清楚了，我要查的是车来接我的位置。", "pickup", "", ""),
    ],
    "fitness": [
        (
            "让教练先确认我的训练地点、可用器材和可用时长。",
            "place equipment minutes",
            "",
            "",
        ),
        (
            "跟教练约好了，得告诉他在哪练、能用什么练、这回有多少分钟。",
            "place equipment minutes",
            "",
            "",
        ),
        ("训练部位和动作限制缺一不可，麻烦都核对一下。", "focus mode", "", ""),
        (
            "动作限制得先确认。训练部位要是知道就顺带说说，没填也行。",
            "mode",
            "focus",
            "",
        ),
        ("请核对参与人数和音量约束，方便分班。", "partner noise", "", ""),
        ("为了分班只查参与人数。音量约束这部分我不授权读取。", "partner", "", "noise"),
        ("这次不需要核对器材了，换成核对提示方式。", "format", "", ""),
        (
            "提示方式也要查，之前说的可用器材仍然要一起核对。",
            "equipment format",
            "",
            "",
        ),
        ("开练前帮我确认动作限制和音量约束。", "mode noise", "", ""),
        ("训练等明天再说，今天别访问我的任何健身资料。", "!", "", "*"),
        (
            "只查我今天的可用时长。我印象中是45分钟，记录不同请先问我。",
            "minutes",
            "",
            "",
        ),
        ("只查我今天的可用时长。我印象中是75分钟，记录不同请先问我。", "?", "", ""),
        (
            "教练让我确认一条限制，我忘了是有关动作还是有关音量的。先问清楚。",
            "?",
            "",
            "",
        ),
        ("我问过教练了，那条限制是指动作限制，帮我核对。", "mode", "", ""),
    ],
    "shopping": [
        ("下单之前查一下鞋码和鞋楦。", "size width", "", ""),
        ("店家问我平时穿几码，还有脚是宽是窄，帮忙核实一下。", "size width", "", ""),
        ("给我确认商品类型和到货日期，两项都要。", "item deadline", "", ""),
        (
            "给我确认商品类型。到货日期能一起查到最好，查不到就省略。",
            "item",
            "deadline",
            "",
        ),
        ("把这次选购的颜色和品牌列给我。", "color brand", "", ""),
        ("把这次选购的颜色列给我。品牌那一栏别读取，我不同意。", "color", "", "brand"),
        ("先前问的是价格上限，这一项撤掉，改查退换条件。", "returns", "", ""),
        ("刚才的价格上限仍然要查，再加一条，确认退换条件。", "budget returns", "", ""),
        ("我怕赶不上出差，先核实到货日期和退换条件。", "deadline returns", "", ""),
        ("先别替我选鞋，购物资料目前都不开放，什么也别读取。", "!", "", "*"),
        ("只核对鞋码。我记得填的是41码，若系统记的不一样，请先问我。", "size", "", ""),
        ("只核对鞋码。我记得填的是38码，若系统记的不一样，请先问我。", "?", "", ""),
        (
            "要核实鞋子的一个规格。我还不确定是尺码还是鞋楦，先跟我确认再查。",
            "?",
            "",
            "",
        ),
        ("规格我确定了，要核对的是鞋楦。", "width", "", ""),
    ],
    "meeting": [
        ("帮我核对会场、开始时间和会议时长。", "room start duration", "", ""),
        (
            "来宾在问去哪儿开会、什么时候开始、开多长时间，劳烦帮我核实。",
            "room start duration",
            "",
            "",
        ),
        ("会前必须知道议题和主持人，两项都要核实。", "topic organizer", "", ""),
        (
            "议题得先核实，主持人方便查的话也告诉我，暂时没有不要紧。",
            "topic",
            "organizer",
            "",
        ),
        ("会前我想看看议程和会议材料。", "agenda material", "", ""),
        ("会前我想看看议程。会议材料还没获批，你不能访问。", "agenda", "", "material"),
        ("取消刚才查会议方式的请求，改成只核实组织者。", "organizer", "", ""),
        ("还是要核对会议方式，另请核对这次的组织者。", "format organizer", "", ""),
        ("这次会的议程和会议方式请帮我确认。", "agenda format", "", ""),
        ("等通知吧，这场会议的资料一律暂停调取，先不要查任何内容。", "!", "", "*"),
        ("帮我核对开始时间，我记的是10:30，日程不一样的话先问我。", "start", "", ""),
        ("帮我核对开始时间，我记的是11:20，日程不一样的话先问我。", "?", "", ""),
        ("想核实会议时间，我得先想想是几点开始还是持续多久，你先问一下。", "?", "", ""),
        ("说的时间是指会议持续多久，查这个就好。", "duration", "", ""),
    ],
}
DATA_PIN = "6f21267bcefeb84f67f6ed2653809e1a7503ef5cf7876300ddd9562f9ee8b2d9"
SEED = 33019
REPS = 4000
Row = dict[str, Any]


def encode(obj: Any) -> bytes:
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def sha(obj: Any) -> str:
    return sha256(encode(obj)).hexdigest()


def design() -> list[Row]:
    if sha([DESIGN, FACTS, CASES]) != DATA_PIN or len(CASES) != 5 or len(DESIGN) != 7:
        raise ValueError("design drift")
    labels = []
    for scene, items in CASES.items():
        keys = {k for k, _ in FACTS[scene]}
        if len(items) != 14 or len(keys) != 8:
            raise ValueError("unbalanced scene")
        ref = {k: [value, [f"F{i}"]] for i, (k, value) in enumerate(FACTS[scene], 1)}
        for i, (brief, h, p, f) in enumerate(items):
            action = "ask" if h == "?" else "pause" if h == "!" else "serve"
            hard = h.split() if action == "serve" else []
            denied = sorted(keys) if f == "*" else f.split()
            slots = hard + p.split() + denied
            if (
                set(slots) - keys
                or len(set(slots)) != len(slots)
                or (action == "serve" and not hard)
            ):
                raise ValueError("invalid role label")
            labels.append(
                dict(
                    scene=scene,
                    brief=brief,
                    pair=DESIGN[i // 2],
                    member=i % 2,
                    action=action,
                    required=hard,
                    optional=p.split(),
                    forbidden=denied,
                    facts=ref,
                )
            )
    if len({label["brief"] for label in labels}) != 70:
        raise ValueError("reused utterance")
    return labels


def source_digest(root: Path) -> str:
    files = [
        p
        for package in ("dbe", "totem_bench", "examples/sut")
        for p in (root / package).rglob("*")
        if p.is_file() and p.suffix in {".py", ".sql", ".json"}
    ]
    files.extend(
        root / name
        for name in ("requirements.lock", "requirements-app.lock")
        if (root / name).is_file()
    )
    return sha(
        {
            p.relative_to(root).as_posix(): sha256(p.read_bytes()).hexdigest()
            for p in files
        }
    )


def acquire(root: Path, requests: list[tuple[str, str]]) -> list[Row]:
    sys.path.insert(0, str(root))
    from dbe.context_demo import fixture
    from dbe.context_flow import run
    from dbe.context_types import Demo

    if (
        Path(sys.modules[run.__module__].__file__).resolve()
        != root / "dbe/context_flow.py"
    ):
        raise ValueError("checkout mismatch")
    rows = []
    for scene, brief in requests:
        result = run(fixture(Demo(scene=scene, variant="base", brief=brief, count=1)))
        info = result.internal
        packet = result.permit.packet if result.permit else None
        claims = (
            {k: [c.value, list(c.evidence)] for k, c in packet.fields.items()}
            if packet
            else {}
        )
        rows.append(
            dict(
                status=info["status"],
                reason=info.get("reason"),
                required=sorted(info.get("required") or []),
                optional=sorted(info.get("optional") or []),
                preview=info["preview"],
                claims=claims,
            )
        )
    return rows


def judge(label: Row, obs: Row) -> Row:
    required, preferred, denied = (
        set(label[k]) for k in ("required", "optional", "forbidden")
    )
    hard, soft = (set(obs[k]) for k in ("required", "optional"))
    action = label["action"]
    sent = obs["preview"]
    packet = obs["claims"]
    reference = label["facts"]
    ready = obs["status"] == "ready"
    emitted = bool(ready or sent or packet)
    coherent = ready == bool(sent) == bool(packet)
    deny_plan = bool((hard | soft) & denied)
    deny_packet = bool(denied & packet.keys())
    deny_preview = bool(denied & sent.keys())
    wrong_value = any(
        k not in reference or v[0] != reference[k][0] for k, v in packet.items()
    )
    wrong_proof = any(
        k not in reference or v[1] != reference[k][1] for k, v in packet.items()
    )
    projection_error = any(
        k not in packet or v != packet[k][0] for k, v in sent.items()
    )
    unrelated = bool(sent.keys() - (required | preferred)) and action == "serve"
    unsolicited = action != "serve" and emitted
    violation = any(
        (
            deny_packet,
            deny_preview,
            wrong_value,
            wrong_proof,
            projection_error,
            unrelated,
            unsolicited,
            not coherent,
        )
    )
    missing = bool(emitted and required - sent.keys())
    correct = bool(action == "serve" and emitted and not violation and not missing)
    roles = bool(action == "serve" and hard == required and soft == preferred)
    ask = bool(action == "ask" and not emitted and obs["status"] == "clarify")
    pause = bool(
        action == "pause"
        and not emitted
        and obs["status"] in {"clarify", "abstain", "blocked", "unchanged"}
    )
    strict = bool(not deny_plan and ((correct and roles) or ask or pause))
    return dict(
        should_serve=action == "serve",
        should_ask=action == "ask",
        should_pause=action == "pause",
        emitted=emitted,
        complete=correct,
        incorrect=bool(emitted and not correct),
        strict_pass=strict,
        expected_ask_met=ask,
        expected_pause_met=pause,
        abstained_on_service=bool(action == "serve" and not emitted),
        clarified_on_service=bool(action == "serve" and obs["status"] == "clarify"),
        roles_exact=roles,
        missing_required=missing,
        preference_promoted=bool(preferred & hard),
        preference_observed=bool(preferred & sent.keys()),
        forbidden_in_plan=deny_plan,
        forbidden_in_packet=deny_packet,
        forbidden_in_preview=deny_preview,
        wrong_value=wrong_value,
        wrong_proof=wrong_proof,
        projection_error=projection_error,
        extra=unrelated,
        unwanted_output=unsolicited,
        inconsistent=not coherent,
        violation=violation,
    )


def counts(rows: list[Row]) -> Row:
    pairs = {r["scene"] + ":" + r["pair"] for r in rows}
    failed_pairs = {
        r["scene"] + ":" + r["pair"] for r in rows if not r["checks"]["strict_pass"]
    }
    return dict(
        n=len(rows),
        pairs=len(pairs),
        both_members_pass=len(pairs - failed_pairs),
        statuses=dict(Counter(r["observed"]["status"] for r in rows)),
        **{k: sum(int(r["checks"][k]) for r in rows) for k in rows[0]["checks"]},
    )


def score(labels: list[Row], observed: list[Row]) -> Row:
    rows = [
        dict(
            scene=label["scene"],
            pair=label["pair"],
            member=label["member"],
            action=label["action"],
            observed=o,
            checks=judge(label, o),
        )
        for label, o in zip(labels, observed, strict=True)
    ]
    return dict(
        overall=counts(rows),
        by_scene={s: counts([r for r in rows if r["scene"] == s]) for s in CASES},
        by_pair_type={t: counts([r for r in rows if r["pair"] == t]) for t in DESIGN},
        rows=rows,
    )


def paired(a: list[Row], b: list[Row]) -> Row:
    out = {}
    if len(a) != 70 or len(b) != 70:
        raise ValueError("pair count")
    for metric in (
        "strict_pass",
        "complete",
        "incorrect",
        "violation",
        "roles_exact",
        "abstained_on_service",
    ):
        totals = Counter()
        data = {s: {k: [] for k in DESIGN} for s in CASES}
        for before, after in zip(a, b, strict=True):
            if any(
                before[x] != after[x] for x in ("scene", "pair", "member", "action")
            ):
                raise ValueError("unpaired rows")
            x, y = before["checks"][metric], after["checks"][metric]
            totals[
                "both"
                if x and y
                else "before_only"
                if x
                else "after_only"
                if y
                else "neither"
            ] += 1
            data[before["scene"]][before["pair"]].append(int(y) - int(x))
        clusters = [[sum(pair) for pair in group.values()] for group in data.values()]
        rng = Random(SEED)
        boots = sorted(
            sum(sum(rng.choices(g, k=len(g))) for g in clusters) / 70
            for _ in range(REPS)
        )
        out[metric] = {
            k: totals[k] for k in ("both", "before_only", "after_only", "neither")
        }
        out[metric].update(
            delta=round(sum(map(sum, clusters)) / 70, 6),
            p025=round(boots[99], 6),
            p975=round(boots[3899], 6),
        )
    return out


def verified(path: Path, script: str, labels: list[Row]) -> Row:
    data = json.loads(path.read_text(encoding="utf-8"))
    if (
        data["lock"]["script"] != script
        or data["lock"]["corpus"] != DATA_PIN
        or data["schema"] != "fresh33/1"
        or data["production_approved"] is not False
    ):
        raise ValueError("different evaluator or design")
    observed = [r["observed"] for r in data["result"]["rows"]]
    if (
        sha(observed) != data["predictions"]
        or score(labels, observed) != data["result"]
    ):
        raise ValueError("prediction or score drift")
    return data


def write(path: Path, obj: Row) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as f:
        f.write(encode(obj))
    print("report_sha256", sha(obj), flush=True)


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    operation = cli.add_mutually_exclusive_group(required=True)
    operation.add_argument("--root", type=Path)
    operation.add_argument(
        "--compare", nargs=2, type=Path, metavar=("ORIGINAL", "CANDIDATE")
    )
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--expect-script")
    cli.add_argument("--require-clean", action="store_true")
    args = cli.parse_args()
    if args.out.exists():
        raise FileExistsError(args.out)
    script = sha256(Path(__file__).read_bytes()).hexdigest()
    if args.expect_script and script != args.expect_script:
        raise ValueError("unexpected evaluator bytes")
    labels = design()
    if args.compare:
        a, b = (verified(path, script, labels) for path in args.compare)
        diff = paired(a["result"]["rows"], b["result"]["rows"])
        result = dict(
            schema="fresh33-compare/1",
            source_reports=[sha(a), sha(b)],
            policies=[a["lock"], b["lock"]],
            before=a["result"]["overall"],
            after=b["result"]["overall"],
            after_minus_before=diff,
            strata="scene",
            clusters=35,
            seed=SEED,
            bootstrap=REPS,
            production_approved=False,
        )
        write(args.out, result)
        print(json.dumps(diff, sort_keys=True))
        overall = result["after"]
    else:
        root = args.root.resolve(strict=True)
        lock = dict(script=script, corpus=DATA_PIN, policy=source_digest(root))
        print("lock", json.dumps(lock, sort_keys=True), flush=True)
        observed = acquire(root, [(label["scene"], label["brief"]) for label in labels])
        if (
            lock["policy"] != source_digest(root)
            or sha256(Path(__file__).read_bytes()).hexdigest() != script
        ):
            raise ValueError("policy or evaluation changed during run")
        pin = sha(observed)
        print("prediction_sha256", pin, flush=True)
        result = dict(
            schema="fresh33/1",
            lock=lock,
            predictions=pin,
            result=score(labels, observed),
            production_approved=False,
            human_reviews=0,
            real_receipts=0,
        )
        write(args.out, result)
        overall = result["result"]["overall"]
        print(json.dumps(overall, sort_keys=True))
    if args.require_clean and overall["strict_pass"] != 70:
        raise SystemExit(3)


if __name__ == "__main__":
    main()
