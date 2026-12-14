"""Offline blind reference audit for synthetic v2 snapshots.

Only A.json, B.json and (when needed) C.json are reviewer packets, one per
person. Retain the printed plan and pair anchors independently. No claims about
human identity, independence or production readiness are inferred from files.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
from collections import Counter
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field

from . import oracle
from .models import ID, Closed
from .scenarios import FAMILIES, compile_scenario, recipes
from .wire import digest

Row = dict[str, Any]
PROTOCOL = "snapshot-panel/1"
MAX_BYTES = 16 * 1024 * 1024
MAX_ITEMS = 1000
Text = Annotated[str, Field(min_length=1, max_length=2048, pattern=r"\S")]


class Registration(Closed):
    study_id: ID
    selection: Text
    decision_rule: Text
    scenarios_sha256: str = Field(pattern="^[a-f0-9]{64}$")


class Reviewer(Closed):
    alias: str = Field(pattern="^[a-zA-Z0-9_-]{1,64}$")
    kind: Literal["automated", "human_declared"]
    independent: bool
    prior_exposure: bool
    seconds: int = Field(gt=0, le=31_536_000)


class Cell(Closed):
    status: Literal[
        "known", "unknown", "pending", "conflict", "clarify", "withheld", "unresolved"
    ]
    value: str | None = Field(max_length=8192)
    evidence: list[ID] = Field(max_length=128)
    note: str = Field(max_length=2048)


class ReviewError(ValueError):
    """CLI error with a controlled message that contains no submitted text."""


def _require(test: bool, why: str) -> None:
    if not test:
        raise ReviewError(why)


def _unique(pairs: list[tuple[str, Any]]) -> Row:
    data: Row = {}
    for key, value in pairs:
        _require(key not in data, "duplicate JSON key")
        data[key] = value
    return data


def _read(path: Path, anchor: str | None = None) -> tuple[Any, str]:
    _require(path.is_file() and not path.is_symlink(), "expected a regular file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    _require(len(raw) <= MAX_BYTES, "review file exceeds 16 MiB")
    actual = sha256(raw).hexdigest()
    if anchor is not None:
        _require(actual == anchor, "retained anchor differs")
    result = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    # Includes non-finite exponents and invalid Unicode surrogate escapes.
    json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
    return result, actual


def _write_new(out: Path, files: dict[str, Row]) -> dict[str, str]:
    raw = {
        name: (
            json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        ).encode()
        for name, data in files.items()
    }
    _require(
        all(len(b) <= MAX_BYTES for b in raw.values()),
        "split the panel into smaller batches",
    )
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, data in raw.items():
        with (out / name).open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    return {name: sha256(data).hexdigest() for name, data in raw.items()}


def _sources() -> Row:
    return {
        name: sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
        for name in ("review.py", "models.py", "oracle.py", "scenarios.py", "wire.py")
    }


def _population(streams: list[Row]) -> list[Row]:
    """Choose visible clocks before reading labels. One end-of-second view per tick."""
    items: list[Row] = []
    encoded_size = 0
    for index, s in enumerate(streams):
        edges: dict[str, set[str]] = {tick: set() for tick in s["fixed"]}
        for o in s["observations"]:
            for tick in (o["available_at"], o["valid_from"], o["valid_to"]):
                if tick and tick >= o["available_at"]:
                    edges.setdefault(tick, set()).add(o["id"])
        for tick, causes in sorted(edges.items()):
            task = dict(at=tick, valid_at=tick, question=s["question"], budget={})
            packet = oracle.packet(s, task)
            if tick not in s["fixed"] and causes.isdisjoint(
                o["id"] for o in packet["observations"]
            ):
                continue
            encoded_size += len(json.dumps(packet, ensure_ascii=False).encode())
            _require(encoded_size <= MAX_BYTES, "split the panel into smaller batches")
            items.append(dict(stream=index, packet=packet))
            _require(len(items) <= MAX_ITEMS, "too many snapshots")
    return items


def _assignment(plan: Row, slot: str, pair: str | None = None) -> str:
    return digest([PROTOCOL, plan["nonce"], slot, pair])


def _form(
    items: list[Row], token: str, disputed: set[tuple[int, str]] | None = None
) -> Row:
    rows: Row = {}
    for i, item in enumerate(items):
        q = item["packet"]
        blank: Row = {
            name: dict(status=None, value=None, evidence=[], note="")
            for name in q["fields"]
            if disputed is None or (i, name) in disputed
        }
        if blank:
            rows[digest([token, i])] = dict(packet=q, answers=blank)
    return dict(
        protocol=PROTOCOL,
        arbitration=disputed is not None,
        assignment=token,
        reviewer=dict(
            alias=None, kind=None, independent=None, prior_exposure=None, seconds=None
        ),
        items=dict(sorted(rows.items())),
    )


def prepare(
    out: Path, scenarios: Path | None = None, preregistration: Path | None = None
) -> Row:
    """Pin the scope and emit separate, independently ordered forms without reference fields."""
    _require(
        bool(scenarios) == bool(preregistration),
        "supply both scenarios and preregistration",
    )
    if scenarios and preregistration:
        raw, fingerprint = _read(scenarios)
        submission, reg_sha = _read(preregistration)
        reg = Registration.model_validate(submission)
        _require(
            reg.scenarios_sha256 == fingerprint,
            "registration does not bind this corpus",
        )
        scope = "submitted_synthetic_unverified"
    else:
        raw = recipes()
        reg = Registration(
            study_id="public-development-v1",
            selection="all ten public recipes, seed zero",
            decision_rule="investigate every disagreement and unresolved field",
            scenarios_sha256=digest(raw),
        )
        reg_sha = digest(reg.model_dump())
        scope = "public_synthetic_development"
    _require(
        isinstance(raw, list) and 0 < len(raw) <= 100,
        "expect 1 to 100 synthetic scenarios",
    )
    streams = [compile_scenario(s) for s in raw]
    _require(len({s["id"] for s in streams}) == len(streams), "duplicate scenario")
    items = _population(streams)
    plan = dict(
        protocol=PROTOCOL,
        created_at=datetime.now(UTC).isoformat(),
        nonce=secrets.token_hex(32),
        sources=_sources(),
        scope=scope,
        registration=reg.model_dump(),
        registration_sha256=reg_sha,
        development_family_overlap=sorted(
            {s["family"] for s in streams} & set(FAMILIES)
        ),
        scenarios=streams,
        population_sha256=digest(items),
        unit="end-of-second fixed and visible delivery/effective snapshots",
        primary="status, exact value and evidence-set agreement over all fields",
        resolution="blind third judgment on disagreements or abstentions; unresolved stays in denominator",
    )
    files = {"plan.private.json": plan}
    for slot in "AB":
        files[slot + ".json"] = _form(items, _assignment(plan, slot))
    hashes = _write_new(out, files)
    return dict(
        plan_sha256=hashes["plan.private.json"],
        files=hashes,
        scope=scope,
        snapshots=len(items),
        fields=sum(len(item["packet"]["fields"]) for item in items),
    )


def _load(path: Path, anchor: str) -> tuple[Row, list[Row]]:
    plan, _ = _read(path, anchor)
    _require(
        plan["protocol"] == PROTOCOL and plan["sources"] == _sources(),
        "pinned code changed",
    )
    items = _population(plan["scenarios"])
    _require(
        digest(items) == plan["population_sha256"], "checkpoint population changed"
    )
    return plan, items


def _cell(raw: Row, visible: set[str], arbitration: bool) -> Row:
    cell = Cell.model_validate(raw)
    known = cell.status == "known"
    _require(
        bool(cell.value and cell.value.strip()) if known else cell.value is None,
        "bad value",
    )
    evidence = set(cell.evidence)
    _require(
        len(cell.evidence) == len(evidence) and evidence <= visible, "bad citations"
    )
    _require(
        bool(evidence) == (cell.status in ("known", "pending", "conflict")),
        "missing or extra citations",
    )
    if arbitration or cell.status == "unresolved":
        _require(bool(cell.note.strip()), "explain the arbitration or abstention")
    return dict(cell.model_dump(), evidence=sorted(evidence))


def _receive(
    path: Path,
    items: list[Row],
    token: str,
    disputed: set[tuple[int, str]] | None = None,
) -> Row:
    raw, file_sha = _read(path)
    template = _form(items, token, disputed)
    _require(
        type(raw) is dict
        and set(raw) == set(template)
        and raw["protocol"] == PROTOCOL
        and raw["arbitration"] is template["arbitration"]
        and raw["assignment"] == token,
        "wrong assignment",
    )
    try:
        reviewer = Reviewer.model_validate(raw["reviewer"])
    except ValueError as exc:
        raise ReviewError(
            "incomplete reviewer declaration or invalid pseudonym"
        ) from exc
    _require(
        type(raw["items"]) is dict and raw["items"].keys() == template["items"].keys(),
        "incomplete batch",
    )
    answers: list[Row] = []
    for i, item in enumerate(items):
        key = digest([token, i])
        if key not in raw["items"]:
            answers.append({})
            continue
        row = raw["items"][key]
        _require(
            type(row) is dict
            and set(row) == {"packet", "answers"}
            and digest(row["packet"]) == digest(item["packet"]),
            "changed snapshot",
        )
        _require(
            type(row["answers"]) is dict
            and row["answers"].keys() == template["items"][key]["answers"].keys(),
            "changed fields",
        )
        visible = {o["event_id"] for o in item["packet"]["observations"]}
        try:
            answers.append(
                {
                    name: _cell(cell, visible, disputed is not None)
                    for name, cell in row["answers"].items()
                }
            )
        except ValueError as exc:
            raise ReviewError(
                f"invalid response or missing rationale at item {key[:12]}"
            ) from exc
    return dict(reviewer=reviewer.model_dump(), file_sha256=file_sha, answers=answers)


def _distinct(reviewers: list[Row]) -> None:
    aliases = [p["reviewer"]["alias"].lower() for p in reviewers]
    _require(len(set(aliases)) == len(aliases), "reviewer aliases must be distinct")


def _disputes(pair: Row) -> set[tuple[int, str]]:
    first, second = pair["reviews"]
    return {
        (i, name)
        for i, row in enumerate(first["answers"])
        for name, a in row.items()
        if a["status"] == "unresolved"
        or any(
            a[k] != second["answers"][i][name][k]
            for k in ("status", "value", "evidence")
        )
    }


def compare(plan: Path, anchor: str, first: Path, second: Path, out: Path) -> Row:
    """Seal the two judgments before issuing a third assignment without either answer."""
    data, items = _load(plan, anchor)
    reviews = [
        _receive(file, items, _assignment(data, role))
        for file, role in ((first, "A"), (second, "B"))
    ]
    _distinct(reviews)
    pair = dict(protocol=PROTOCOL, plan_sha256=anchor, reviews=reviews)
    disputes = _disputes(pair)
    files = {"pair.private.json": pair}
    if disputes:
        files["C.json"] = _form(items, _assignment(data, "C", digest(pair)), disputes)
    hashes = _write_new(out, files)
    return dict(
        pair_sha256=hashes["pair.private.json"], files=hashes, disputes=len(disputes)
    )


def _agreement(pair: Row, total: int, disputes: int) -> Row:
    first, second = pair["reviews"]
    statuses = [
        (cell["status"], second["answers"][i][name]["status"])
        for i, row in enumerate(first["answers"])
        for name, cell in row.items()
    ]
    comparable = [(a, b) for a, b in statuses if "unresolved" not in (a, b)]
    n = len(comparable)
    left = Counter(a for a, _ in comparable)
    right = Counter(b for _, b in comparable)
    same = sum(a == b for a, b in comparable)
    expected = sum(left[k] * right[k] for k in left)
    kappa = (same * n - expected) / (n * n - expected) if n * n != expected else None
    return dict(
        exact=total - disputes,
        exact_rate=(total - disputes) / total,
        disputes=disputes,
        status_comparable=n,
        status_matches=same,
        status_kappa=kappa,
    )


def _report(plan: Row, items: list[Row], pair: Row, arbiter: Row | None) -> Row:
    disputes = _disputes(pair)
    families: Row = {}
    details = []
    first, second = pair["reviews"]
    for i, item in enumerate(items):
        s = plan["scenarios"][item["stream"]]
        q = item["packet"]
        ref = oracle.reference(s, q["knowledge_as_of"], q["valid_at"])
        stats = families.setdefault(s["family"], Counter())
        for name in q["fields"]:
            disputed = (i, name) in disputes
            labels = arbiter if disputed else first
            assert labels is not None
            label = labels["answers"][i][name]
            gold = ref["fields"][name]
            errors = [k for k in ("status", "value") if label[k] != gold[k]]
            if label["evidence"] not in [sorted(path) for path in gold["proofs"]]:
                errors.append("evidence")
            if label["status"] == "unresolved":
                outcome = "unresolved"
            elif ref["review"]:
                outcome = "oracle_review"
            else:
                outcome = "mismatches" if errors else "matches"
            stats["fields"] += 1
            stats["disputes"] += int(disputed)
            stats[outcome] += 1
            details.append(
                dict(
                    scenario=s["id"],
                    at=q["knowledge_as_of"],
                    field=name,
                    disputed=disputed,
                    outcome=outcome,
                    decision=label,
                    reference=gold,
                    review=ref["review"],
                    differences=errors if outcome == "mismatches" else [],
                )
            )
    total = len(details)
    counts = Counter(row["outcome"] for row in details)
    reviewers = [first, second] + ([arbiter] if arbiter else [])
    return dict(
        protocol=PROTOCOL,
        scope=plan["scope"],
        registration=plan["registration"],
        development_family_overlap=plan["development_family_overlap"],
        snapshots=len(items),
        fields=total,
        families=families,
        agreement=_agreement(pair, total, len(disputes)),
        reference=dict(
            matches=counts["matches"],
            mismatches=counts["mismatches"],
            unresolved=counts["unresolved"],
            oracle_review=counts["oracle_review"],
            match_rate=counts["matches"] / total,
        ),
        submissions=[{k: p[k] for k in ("reviewer", "file_sha256")} for p in reviewers],
        reviewer_seconds_declared=sum(r["reviewer"]["seconds"] for r in reviewers),
        verified_human_reviews=0,
        independence_verified=False,
        holdout_verified=False,
        production_approved=False,
        details=details,
    )


def finalize(
    plan: Path,
    anchor: str,
    pair: Path,
    pair_anchor: str,
    out: Path,
    arbiter: Path | None = None,
) -> Row:
    """Compare adjudicated decisions with program references. Emit a private audit only."""
    data, items = _load(plan, anchor)
    sealed, _ = _read(pair, pair_anchor)
    _require(
        sealed["plan_sha256"] == anchor and sealed["protocol"] == PROTOCOL, "wrong pair"
    )
    disputed = _disputes(sealed)
    _require(
        bool(disputed) == bool(arbiter),
        "supply an arbiter form exactly when disputes exist",
    )
    third = (
        _receive(arbiter, items, _assignment(data, "C", digest(sealed)), disputed)
        if arbiter
        else None
    )
    _distinct([*sealed["reviews"], *([third] if third else [])])
    report = _report(data, items, sealed, third)
    report.update(plan_sha256=anchor, pair_sha256=pair_anchor)
    hashes = _write_new(out, {"report.private.json": report})
    return dict(
        report_sha256=hashes["report.private.json"],
        **{
            k: report[k]
            for k in (
                "scope",
                "fields",
                "agreement",
                "reference",
                "verified_human_reviews",
                "production_approved",
            )
        },
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    for operation in (prepare, compare, finalize):
        cmd = commands.add_parser(operation.__name__, help=operation.__doc__)
        cmd.set_defaults(operation=operation)
        cmd.add_argument(
            "--out", type=Path, required=True, help="New private directory"
        )
        if operation is prepare:
            cmd.add_argument("--scenarios", type=Path)
            cmd.add_argument("--preregistration", type=Path)
        else:
            cmd.add_argument("--plan", type=Path, required=True)
            cmd.add_argument("--anchor", required=True, help="Retained plan SHA-256")
            if operation is compare:
                cmd.add_argument("--first", type=Path, required=True)
                cmd.add_argument("--second", type=Path, required=True)
            else:
                cmd.add_argument("--pair", type=Path, required=True)
                cmd.add_argument(
                    "--pair-anchor", required=True, help="Retained pair SHA-256"
                )
                cmd.add_argument("--arbiter", type=Path)
    args = vars(parser.parse_args())
    operation = args.pop("operation")
    try:
        print(json.dumps(operation(**args), ensure_ascii=False))
    except ReviewError as exc:
        parser.error(str(exc))
    except (ValueError, OSError, KeyError, TypeError, RecursionError) as exc:
        # Pydantic messages may contain raw records. Keep them off shared logs.
        parser.error(
            f"Review rejected ({type(exc).__name__}). Check anchors, response schema and output paths."
        )


if __name__ == "__main__":
    main()
