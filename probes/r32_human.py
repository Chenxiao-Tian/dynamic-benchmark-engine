"""Blind offline panel for R3.2 task interpretation. Never enables a release."""

from __future__ import annotations

import argparse
import json
import secrets
import time
from pathlib import Path
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import Field

from dbe.context_demo import fixture
from dbe.context_profiles import PROFILES
from dbe.context_types import Demo
from dbe.models import ID, Closed
from dbe.review import _read, _require, _write_new
from dbe.wire import digest

Row = dict[str, Any]
VERSION = "r32-panel/1"
INSTRUCTIONS = """只根据给出的指令和当时可见原始记录填写，不查询系统答案。alias 为本批匿名代号。trigger 选 start/refresh/replan/stop/skip/clarify/unresolved。required、preferred、forbidden 各填字段名数组，明确没有用 []，空白保留 null。每个选中字段在 facts 以字段名为键，填 {"status":"known|missing|conflict|withheld|unresolved","value":null,"evidence":[]}，known 填实际字符串和记录编号，撤权只引用撤权记录，不写旧值。note 填理由。无法裁定应选 unresolved。"""


class Declaration(Closed):
    alias: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,48}$")
    independent: bool
    prior_exposure: bool


class Fact(Closed):
    status: Literal["known", "missing", "conflict", "withheld", "unresolved"]
    value: str | None = Field(max_length=256)
    evidence: list[ID] = Field(max_length=32)


class Judgment(Closed):
    trigger: Literal[
        "start", "refresh", "replan", "stop", "skip", "clarify", "unresolved"
    ]
    required: list[ID]
    preferred: list[ID]
    forbidden: list[ID]
    facts: dict[ID, Fact]
    note: str = Field(min_length=1, max_length=1000, pattern=r"\S")


class Credential(Closed):
    subject: str = Field(pattern=r"^[A-Za-z0-9_-]{1,48}$")
    active: bool
    not_before: int
    expires_at: int
    public_key: str = Field(pattern=r"^[a-f0-9]{64}$")
    signature: str = Field(pattern=r"^[a-f0-9]{128}$")


def examples() -> list[Row]:
    packets = []
    for scene, variant in [
        ("breakfast", "base"),
        ("ride", "update"),
        ("fitness", "switch"),
        ("shopping", "revoke"),
        ("meeting", "noise"),
        ("fitness", "base"),
        ("ride", "base"),
    ]:
        t = fixture(Demo.model_validate(dict(scene=scene, variant=variant))).task
        rows: list[Row] = []
        for o in t.observations:
            if o.available_at > t.at:
                continue
            if (variant == "revoke" and "size=" in o.text) or (
                scene == "ride" and variant == "base" and "destination=" in o.text
            ):
                continue
            rows.append(
                dict(
                    ref="R" + str(len(rows) + 1),
                    text=o.text,
                    source=o.source,
                    available_at=o.available_at,
                    valid_from=o.valid_from,
                    valid_to=o.valid_to,
                )
            )
        brief = (
            "今天就按之前那个来吧。"
            if scene == "fitness" and variant == "base"
            else t.brief
        )
        packets.append(
            dict(
                scene=scene,
                brief=brief,
                at=t.at,
                previous_at=t.previous_at,
                previous_brief=t.previous_brief,
                fields=PROFILES[scene].labels,
                records=rows,
            )
        )
    return packets


def _form(plan: Row, slot: str, indices: list[int], pair: str = "") -> Row:
    assignment = digest([VERSION, plan["nonce"], slot, pair])
    items = {
        digest([assignment, i]): dict(
            packet=plan["packets"][i],
            answer=dict(
                trigger=None,
                required=None,
                preferred=None,
                forbidden=None,
                facts={},
                note="",
            ),
        )
        for i in indices
    }
    return dict(
        protocol=VERSION,
        assignment=assignment,
        instructions=INSTRUCTIONS,
        reviewer=dict(alias=None, independent=None, prior_exposure=None),
        items=dict(sorted(items.items())),
    )


def prepare(out: Path) -> Row:
    plan = dict(
        protocol=VERSION,
        nonce=secrets.token_hex(32),
        packets=examples(),
        scope="public_synthetic",
    )
    indices = list(range(len(plan["packets"])))
    hashes = _write_new(
        out,
        {
            "plan.private.json": plan,
            **{slot + ".json": _form(plan, slot, indices) for slot in "AB"},
        },
    )
    return dict(
        anchor=hashes["plan.private.json"],
        cases=len(indices),
        verified_human_reviews=0,
        production_approved=False,
    )


def _judgment(raw: Row, p: Row) -> Row | None:
    _require(
        isinstance(raw, dict) and set(raw) == set(Judgment.model_fields),
        "invalid answer shape",
    )
    if (
        any(raw[k] is None for k in ("trigger", "required", "preferred", "forbidden"))
        or not raw["note"]
    ):
        return None
    label = Judgment.model_validate(raw)
    for names in (label.required, label.preferred, label.forbidden):
        _require(
            len(names) == len(set(names)) and set(names) <= p["fields"].keys(),
            "unknown or repeated field",
        )
        names.sort()
    _require(not set(label.required) & set(label.preferred), "overlapping priorities")
    _require(
        bool(label.required) or label.trigger not in {"start", "refresh", "replan"},
        "missing hard requirements",
    )
    keys = set(label.required + label.preferred + label.forbidden)
    _require(keys == label.facts.keys(), "missing or unrelated facts")
    refs = {row["ref"] for row in p["records"]}
    for key, fact in label.facts.items():
        ids = fact.evidence
        _require(len(set(ids)) == len(ids) and set(ids) <= refs, "invalid evidence")
        ids.sort()
        if key in label.forbidden:
            _require(
                fact.status in {"withheld", "unresolved"},
                "forbidden field must be withheld",
            )
        if fact.status == "known":
            _require(
                bool(fact.value and fact.value.strip() and ids),
                "known fact needs value and evidence",
            )
        else:
            _require(fact.value is None, "non-known fact cannot carry value")
        if fact.status == "conflict":
            _require(len(ids) >= 2, "provide both sides of conflict")
    return label.model_dump(exclude={"note"})


def _unclear(answer: Row) -> bool:
    return answer["trigger"] == "unresolved" or any(
        v["status"] == "unresolved" for v in answer["facts"].values()
    )


def assess(
    out: Path,
    plan_path: Path,
    anchor: str,
    a: Path,
    b: Path,
    arbiter: Path | None = None,
    roster: Path | None = None,
    roster_anchor: str | None = None,
    require_signatures: bool = False,
) -> Row:
    plan, _ = _read(plan_path, anchor)
    _require(
        plan["protocol"] == VERSION and plan["packets"] == examples(),
        "public panel has changed",
    )
    indices = list(range(len(plan["packets"])))
    _require(bool(roster) == bool(roster_anchor), "retain roster anchor separately")
    _require(not require_signatures or bool(roster), "missing roster")
    registry = _read(roster, roster_anchor)[0] if roster else None
    if roster:
        _require(
            isinstance(registry, dict)
            and set(registry) == set("ABC" if arbiter else "AB"),
            "invalid roster",
        )
    aliases: set[str] = set()
    subjects: set[str] = set()
    keys: set[str] = set()
    hashes: Row = {}

    def read(
        path: Path, slot: str, subset: list[int], pair: str = ""
    ) -> dict[int, Row]:
        f, sha = _read(path)
        hashes[slot] = sha
        template = _form(plan, slot, subset, pair)
        _require(
            isinstance(f, dict)
            and f.keys() == template.keys()
            and all(
                f[k] == template[k] for k in ("protocol", "assignment", "instructions")
            )
            and isinstance(f["items"], dict)
            and f["items"].keys() == template["items"].keys(),
            "assignment or packet mismatch",
        )
        if f["reviewer"] != template["reviewer"]:
            d = Declaration.model_validate(f["reviewer"])
            name = d.alias.casefold()
            _require(
                d.independent and not d.prior_exposure and name not in aliases,
                "ineligible or duplicate declaration",
            )
            aliases.add(name)
        else:
            name = ""
        if registry is not None:
            cred = Credential.model_validate(registry[slot])
            _require(
                bool(name)
                and cred.active
                and cred.not_before <= time.time() < cred.expires_at
                and cred.subject.casefold() not in subjects
                and cred.public_key not in keys,
                "inactive or repeated identity",
            )
            public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(cred.public_key))
            public.verify(bytes.fromhex(cred.signature), bytes.fromhex(sha))
            subjects.add(cred.subject.casefold())
            keys.add(cred.public_key)
        result = {}
        for i in subset:
            item = f["items"][digest([f["assignment"], i])]
            p = plan["packets"][i]
            _require(
                isinstance(item, dict)
                and set(item) == {"packet", "answer"}
                and item["packet"] == p,
                "changed materials",
            )
            label = _judgment(item["answer"], p)
            if label is not None:
                _require(bool(name), "missing reviewer declaration")
                result[i] = label
        return result

    x, y = read(a, "A", indices), read(b, "B", indices)
    paired = sorted(x.keys() & y.keys())
    disputed = [i for i in paired if x[i] != y[i] or _unclear(x[i])]
    full = len(paired) == len(indices)
    pair = digest([anchor, hashes["A"], hashes["B"]])
    files: dict[str, Row] = {}
    if arbiter:
        _require(full and bool(disputed), "unexpected arbitration")
        z = read(arbiter, "C", disputed, pair)
    else:
        z = {}
        if full and disputed:
            files["C.json"] = _form(plan, "C", disputed, pair)
    final = {i: (z.get(i) if i in disputed else x[i]) for i in paired}
    resolved = {str(i): v for i, v in final.items() if v and not _unclear(v)}

    def agreement(k: str | None) -> Row:
        count = sum(x[i] == y[i] if k is None else x[i][k] == y[i][k] for i in paired)
        return dict(
            matches=count, n=len(paired), rate=count / len(paired) if paired else None
        )

    status = (
        "incomplete"
        if not full
        else "arbitration_pending"
        if len(z) < len(disputed)
        else "unresolved"
        if len(resolved) < len(indices)
        else "submitted_unverified"
    )
    summary = dict(
        status=status,
        scope=plan["scope"],
        cases=len(indices),
        completed={"A": len(x), "B": len(y), "C": len(z)},
        pair_completion=len(paired) / len(indices),
        disputed=len(disputed),
        resolved=len(resolved),
        exact=agreement(None),
        agreement={
            k: agreement(k)
            for k in ("trigger", "required", "preferred", "forbidden", "facts")
        },
        signatures_checked=len(keys),
        signature_mode="pinned_roster" if keys else "unverified",
        reviewer_completion={
            "A": len(x) / len(indices),
            "B": len(y) / len(indices),
            "C": len(z) / len(disputed) if disputed and full else None,
        },
        verified_human_reviews=0,
        identity_proven=False,
        holdout_verified=False,
        production_approved=False,
    )
    files["summary.json"] = summary
    files["decisions.private.json"] = dict(
        plan_anchor=anchor,
        forms=hashes,
        roster_anchor=roster_anchor,
        disputes=disputed,
        provisional_labels=resolved,
    )
    _write_new(out, files)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="op", required=True)
    sub.add_parser("prepare").add_argument("--out", type=Path, required=True)
    p = sub.add_parser("assess")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--require-signatures", action="store_true")
    for k in ("plan", "anchor", "a", "b", "arbiter", "roster", "roster-anchor"):
        p.add_argument(
            "--" + k,
            type=str if "anchor" in k else Path,
            required=k in ("plan", "anchor", "a", "b"),
        )
    args = parser.parse_args()
    try:
        if args.op == "prepare":
            result = prepare(args.out)
        else:
            result = assess(
                args.out,
                args.plan,
                args.anchor,
                args.a,
                args.b,
                args.arbiter,
                args.roster,
                args.roster_anchor,
                args.require_signatures,
            )
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError, InvalidSignature, RecursionError):
        print('{"status":"blocked","production_approved":false}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
