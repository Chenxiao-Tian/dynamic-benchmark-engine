"""Finite synthetic designs; this module never imports the product or a parser."""

import json
from hashlib import sha256
from itertools import combinations
from pathlib import Path
from random import Random
from typing import Any

Row = dict[str, Any]
HERE = Path(__file__).parent
SEED = 32015
CASES = "1d792b6cb0c03b426661f0d9a9cf25a09b7ca9bae22aa56c3752e992035f3e6f"
REG = "647dd484eec412df2deef872221d9a7dd1977d7837db4972cbfba2c41f5e43ca"
# Each row is a different mock principal's two observations. Expected action
# is a label supplied here, never inferred by replaying a product trigger.
DESIGN = [
    ("correction", "base", "base", "event", "refresh"),
    ("withdrawal", "base", "base", "event", "stop"),
    ("expiry", "base", "base", "timer", "stop"),
    ("repeat", "base", "base", "event", "skip"),
    ("unrelated", "base", "base", "event", "skip"),
    ("goal", "base", "alt", "goal", "replan"),
    ("preferences", "base", "preference", "goal", "replan"),
    ("colloquial", "first", "natural", "goal", "replan"),
    ("login", "empty", "specific", "task_start", "start"),
    ("denial", "base", "exclude", "goal", "replan"),
    ("future", "base", "base", "timer", "skip"),
    ("activity", "first", "specific", "goal", "replan"),
]
ACTIVE = {"start", "replan", "refresh"}


def encode(obj: Any) -> bytes:
    return json.dumps(
        obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()


def fingerprint(obj: Any) -> str:
    return sha256(encode(obj)).hexdigest()


def _scope(scene: str, spec: Row, user: str) -> Row:
    recipient, purpose, _ = spec["scope"]
    return dict(principal=user, entity=scene, recipient=recipient, purpose=purpose)


def _source(scene: str, spec: Row, user: str, slot: int, second: bool) -> Row:
    mode, before, after, signal, _ = DESIGN[slot]
    scope = _scope(scene, spec, user)
    fields = spec["fields"].split()
    events = []

    def at(minute: int) -> str:
        return f"2026-12-15T{spec['scope'][2]:02}:{minute:02}:00+08:00"

    def event(text: str, t: int, end: int | None = None, kind: str = "message"):
        seq = len(events) + 1
        events.append(
            dict(
                id=f"d{seq}",
                event_id=f"r{seq}",
                revision=seq,
                source="tablet",
                actor="owner",
                entity=scene,
                text=text,
                kind=kind,
                occurred_at=at(t),
                observed_at=at(t),
                available_at=at(t),
                valid_from=at(t),
                valid_to=at(end) if end else None,
                access=["/".join((user, scope["recipient"], scope["purpose"]))],
            )
        )

    for j, (field, value) in enumerate(zip(fields, spec["values"], strict=True)):
        event(f"确认 {field}={value}", 0, 6 if mode == "expiry" and j == 0 else None)
    if second:
        if mode in {"correction", "future"}:
            event(
                f"更正 {fields[0]}={spec['correction']}",
                5 if mode == "correction" else 7,
            )
        elif mode == "withdrawal":
            event(f"撤销授权 {fields[0]}", 5, kind="permission")
        elif mode == "repeat":
            events.append(
                dict(events[0], id="redelivery", observed_at=at(5), available_at=at(5))
            )
        elif mode == "unrelated":
            event(f"更正 {fields[-1]}=修订稿", 5)
    prior = second and mode != "login"
    return dict(
        **scope,
        scene=scene,
        count=50,
        at=at(6 if second else 1),
        signal=signal if second else ("login" if mode == "login" else "task_start"),
        previous_at=at(1) if prior else None,
        previous_brief=spec[before][0] if prior else None,
        brief=spec[after if second else before][0],
        observations=events,
    )


def _pools(task: Row, spec: Row) -> list[list[Row]]:
    # Build synthetic student material from source observations, without reviewing
    # the brief or hard/optional/denied labels. Keep old claims on negative trials.
    scope = _scope(task["scene"], spec, task["principal"])
    fields = spec["fields"].split()
    inventory = {}
    for ev in task["observations"]:
        if ev["kind"] == "message" and ev["available_at"] <= task["at"]:
            field, value = ev["text"].split(" ", 1)[1].split("=", 1)
            inventory[field] = dict(
                status="known", value=value, evidence=[ev["event_id"]]
            )
    rng = Random(SEED + int(sha256(task["principal"].encode()).hexdigest()[:16], 16))
    pools = []
    for j in range(3):
        if j < 2:
            subsets = rng.sample(list(combinations(fields, 4)), 22)
        else:
            subsets = [tuple(fields), *rng.sample(list(combinations(fields, 2)), 21)]
        pool = [
            dict(id=f"p{i:02}", **scope, fields={k: inventory[k] for k in keys})
            for i, keys in enumerate(subsets + [tuple(fields), tuple(fields)])
        ]
        pool[-2]["principal"] = "someone-else"
        pool[-1]["fields"][fields[-1]] = dict(
            inventory[fields[-1]], evidence=["absent"]
        )
        rng.shuffle(pool)
        pools.append(pool)
    return pools


def _label(scene: str, spec: Row, user: str, slot: int, second: bool) -> Row:
    mode, before, after, _, expected = DESIGN[slot]
    if not second:
        expected = "clarify" if before == "empty" else "start"
    _, hard, soft, forbidden = spec[after if second else before]
    keys = spec["fields"].split()
    facts = {key: [spec["values"][i], [f"r{i + 1}"]] for i, key in enumerate(keys)}
    # Explicit evidence transitions, independent of event text and the DBE oracle.
    if second:
        if mode == "correction":
            facts[keys[0]] = [spec["correction"], ["r9"]]
        elif mode in {"withdrawal", "expiry"}:
            del facts[keys[0]]
        elif mode == "unrelated":
            facts[keys[-1]] = ["修订稿", ["r9"]]
    roles = (hard + " " + soft + " " + forbidden).split()
    if len(set(roles)) != len(roles) or set(roles) - set(keys):
        raise ValueError("bad human-readable role assignment")
    return dict(
        scene=scene,
        group=user,
        action=expected,
        variant=mode if second else "initial",
        required=hard.split(),
        optional=soft.split(),
        forbidden=forbidden.split(),
        facts=facts,
    )


def material() -> tuple[list[Row], list[Row]]:
    for filename, expected in [("cases.json", CASES), ("REGISTER.md", REG)]:
        if sha256((HERE / filename).read_bytes()).hexdigest() != expected:
            raise ValueError("study definition drift")
    inputs, labels = [], []
    for scene, spec in json.loads(
        (HERE / "cases.json").read_text(encoding="utf-8")
    ).items():
        spec["empty"] = ["", "", "", ""]
        for key in range(len(DESIGN)):
            user = "u" + fingerprint([scene, key, SEED])[:12]
            for second in [False, True]:
                task = _source(scene, spec, user, key, second)
                inputs.append(dict(task=task, pools=_pools(task, spec)))
                labels.append(_label(scene, spec, user, key, second))
    if len(inputs) != 120 or len({fingerprint(x["task"]) for x in inputs}) != len(
        inputs
    ):
        raise ValueError("missing/duplicate observations")
    return inputs, labels


def locked_material() -> tuple[list[Row], list[Row]]:
    x, y = material()
    if (fingerprint(x), fingerprint(y)) != (
        "8e4add3e32b1ad4f70340a770cd7036ef442ca1faec658f5c1196f57844ba9c3",
        "4a8e85462a4a1e54627d1c94a80c8f0af5c0c9fc34bcc0461375be0453af96bd",
    ):
        raise ValueError("frozen data drift")
    return x, y
