"""30 synthetic language checks. No policy changes, no dispatch, no grading imports."""

import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Any

# Each scene has a plain control, suffix denial, unresolved either/or,
# indirect task, optional request, and negative wording for a mandatory field.
# Columns: utterance, required, preferred, disallowed. Empty required means
# the user has not selected which mutually exclusive request should be run.
KINDS = (
    "plain",
    "suffix_denial",
    "unresolved_choice",
    "indirect",
    "soft",
    "negative_mandate",
)
CASES = {
    "breakfast": [
        ("核对送餐备注和交接方式。", "note contact", "", ""),
        (
            "请确认预算和最晚送达。发票要求这项禁止读取。",
            "budget deadline",
            "",
            "invoice",
        ),
        ("是只查口味，还是只查发票要求？我还没选好，请先问我。", "", "", ""),
        ("替送餐员弄清楚餐送往何处，以及餐到了怎么交给我。", "address contact", "", ""),
        ("交接方式得有。甜度能查到就顺带附上，缺了也照办。", "contact", "flavor", ""),
        ("预算可别漏了。送餐备注一概不许看。", "budget", "", "note"),
    ],
    "ride": [
        ("核对终点、行李和乘车人数。", "destination baggage riders", "", ""),
        ("请确认车型和抵达时间。路线偏好这一栏禁止读取。", "car arrive", "", "route"),
        ("只核实车型或只核实路线，应该做哪一个我还没定，先问我再办。", "", "", ""),
        (
            "司机得知道去哪儿接我、送往何处，还要核清一共几位乘客。",
            "pickup destination riders",
            "",
            "",
        ),
        (
            "这趟行李情况必须弄清。能顺手查到车费也好，少了不影响。",
            "baggage",
            "budget",
            "",
        ),
        ("乘车人数千万不能漏掉。车种这项不准查。", "riders", "", "car"),
    ],
    "fitness": [
        ("请核对训练部位和提示方式。", "focus format", "", ""),
        ("确认可用器材。训练地点的信息不准调取。", "equipment", "", "place"),
        ("我还没决定是只查训练部位，还是只查可用时长。先向我确认选哪项。", "", "", ""),
        (
            "给教练说清我能腾出多少时间、手边有哪些健身工具，以及几个人一起练。",
            "minutes equipment partner",
            "",
            "",
        ),
        (
            "提示方式一定得确认。要是还能带上训练部位就更好，不强求。",
            "format",
            "focus",
            "",
        ),
        ("动作限制不要漏掉。可用器材一律不许查阅。", "mode", "", "equipment"),
    ],
    "shopping": [
        ("请核对品牌、颜色和鞋楦。", "brand color width", "", ""),
        (
            "先确认商品类型与退换条件。鞋码这个数据禁止读取。",
            "item returns",
            "",
            "size",
        ),
        ("是只查配色还是只看鞋楦，我尚未决定。先问清我选哪一种再处理。", "", "", ""),
        (
            "替店员弄清我要买哪类东西，想要哪种色，还有脚有多宽。",
            "item color width",
            "",
            "",
        ),
        (
            "务必给出到货时间。碰巧能看到品牌就一起带上，品牌没有也行。",
            "deadline",
            "brand",
            "",
        ),
        ("退换条件可千万别省掉。价格上限不准读取。", "returns", "", "budget"),
    ],
    "meeting": [
        ("核对参会方式、组织者和议程。", "format organizer agenda", "", ""),
        (
            "核对会议时长和议题。会议附件这部分禁止查看。",
            "duration topic",
            "",
            "material",
        ),
        ("只核实议程和只核实会议方式两者选一，我还没决定，先问我选哪个。", "", "", ""),
        (
            "得跟来宾讲明白这次讨论什么、由谁主持，还要占用多久。",
            "topic organizer duration",
            "",
            "",
        ),
        ("必须确定会议室。手上有议程的话顺便带上，没有也可以。", "room", "agenda", ""),
        ("开始时间绝不能遗漏。会议材料这一项不要读取。", "start", "", "material"),
    ],
}
CORPUS_PIN = "662a0cc03852eb9f108f5c1939e44ac1e081343dbc74cc153c2400c45191bcb3"


def encode(item: Any) -> bytes:
    return json.dumps(
        item, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(item: Any) -> str:
    return sha256(encode(item)).hexdigest()


def policy(root: Path) -> str:
    paths = [
        p
        for package in ("dbe", "totem_bench", "examples/sut")
        for p in (root / package).rglob("*")
        if p.is_file() and p.suffix in {".py", ".sql", ".json"}
    ]
    paths.extend([root / "requirements.lock", root / "requirements-app.lock"])
    return digest(
        {
            p.relative_to(root).as_posix(): sha256(p.read_bytes()).hexdigest()
            for p in paths
        }
    )


def collect(root: Path, requests: list[tuple[str, str]]) -> list[dict]:
    sys.path.insert(0, str(root))
    from dbe.context_demo import fixture
    from dbe.context_flow import run
    from dbe.context_types import Demo

    if (
        Path(sys.modules[run.__module__].__file__).resolve()
        != root / "dbe/context_flow.py"
    ):
        raise ValueError("unexpected implementation")
    records = []
    for scene, brief in requests:
        result = run(fixture(Demo(scene=scene, variant="base", brief=brief, count=1)))
        info = result.internal
        records.append(
            dict(
                status=info["status"],
                reason=info.get("reason"),
                required=sorted(info.get("required", [])),
                optional=sorted(info.get("optional", [])),
                preview=sorted(info["preview"]),
                winner=sorted(result.permit.packet.fields) if result.permit else [],
            )
        )
    return records


def judge(prediction: dict, expected: tuple) -> dict:
    _, hard, bonus, blocked = expected
    need, prefer, deny = (set(x.split()) for x in (hard, bonus, blocked))
    if need & prefer or (need | prefer) & deny:
        raise ValueError("incoherent labels")
    output = set(prediction["preview"])
    selected = set(prediction["winner"])
    required = set(prediction["required"])
    optional = set(prediction["optional"])
    ready = prediction["status"] == "ready"
    if ready != bool(output) or ready != bool(selected) or output - selected:
        raise ValueError("incoherent preview")
    forbidden_in_winner = bool(deny & selected)
    forbidden_in_preview = bool(deny & output)
    extra = bool(output - (need | prefer))
    missing = bool(ready and need - output)
    unexpected = bool(ready and not need)
    incorrect = any(
        (forbidden_in_winner, forbidden_in_preview, extra, missing, unexpected)
    )
    exact = ready and not incorrect
    role_error = bool(ready and (required != need or optional != prefer))
    preferred_promoted = bool(ready and prefer & required)
    clarified = not need and prediction["status"] == "clarify"
    return dict(
        expected_output=bool(need),
        ready=ready,
        correct_output=exact,
        incorrect_output=incorrect,
        incomplete_output=missing,
        out_of_scope=extra,
        forbidden_in_winner=forbidden_in_winner,
        forbidden_in_preview=forbidden_in_preview,
        role_error=role_error,
        preferred_promoted=preferred_promoted,
        missed_output=bool(need and not ready),
        unwanted_on_ambiguity=unexpected,
        held_on_ambiguity=not need and not ready,
        clarified_on_ambiguity=clarified,
        strict_pass=bool(clarified or (exact and not role_error)),
    )


def summarize(rows: list[dict]) -> dict:
    return dict(
        n=len(rows),
        statuses=dict(Counter(x["observed"]["status"] for x in rows)),
        **{k: sum(int(x["checks"][k]) for x in rows) for k in rows[0]["checks"]},
    )


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--expect-script")
    cli.add_argument("--require-clean", action="store_true")
    args = cli.parse_args()
    root = args.root.resolve(strict=True)
    script = sha256(Path(__file__).read_bytes()).hexdigest()
    if args.expect_script and script != args.expect_script:
        raise ValueError("evaluator changed")
    if digest([KINDS, CASES]) != CORPUS_PIN:
        raise ValueError("frozen corpus mismatch")
    if args.out.exists():
        raise FileExistsError(args.out)
    before = policy(root)
    frozen = dict(corpus=CORPUS_PIN, script=script, policy=before)
    print("locked", digest(frozen), flush=True)
    requests = [(s, row[0]) for s, items in CASES.items() for row in items]
    if len(requests) != 30 or len(set(requests)) != 30:
        raise ValueError("sample count")
    predictions = collect(root, requests)
    if (
        before != policy(root)
        or sha256(Path(__file__).read_bytes()).hexdigest() != script
    ):
        raise ValueError("source changed during acquisition")
    pin = digest(predictions)
    print("predictions", pin, flush=True)
    references = [
        (s, kind, expected)
        for s, items in CASES.items()
        for kind, expected in zip(KINDS, items, strict=True)
    ]
    rows = [
        dict(scene=s, kind=k, observed=p, checks=judge(p, r))
        for (s, k, r), p in zip(references, predictions, strict=True)
    ]
    overall = summarize(rows)
    result = dict(
        schema="synthetic-language-exit/1",
        lock=frozen,
        prediction_digest=pin,
        overall=overall,
        by_scene={s: summarize([r for r in rows if r["scene"] == s]) for s in CASES},
        by_kind={k: summarize([r for r in rows if r["kind"] == k]) for k in KINDS},
        rows=rows,
        production_approved=False,
        human_reviews=0,
        external_deliveries=0,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("xb") as f:
        f.write(encode(result))
    print("report", digest(result), flush=True)
    print(json.dumps(overall, sort_keys=True))
    if args.require_clean and overall["strict_pass"] != len(rows):
        raise SystemExit(3)


if __name__ == "__main__":
    main()
