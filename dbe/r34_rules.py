"""One-pass rules over authorized, fresh inputs and per-field policy inclusion.

A field's request set includes both required and optional use. Comparing two
versions quantifies over possible inputs, including independent absences. This
makes a previously unobserved expansion visible before a guest hits the new
threshold. No runtime values, historical answers or order identifiers enter
the comparison.
"""

from __future__ import annotations

import itertools
import math
import operator
import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

_OPS = {
    "==": operator.eq,
    "!=": operator.ne,
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
}
_BASE = ("required", "optional", "forbidden")
_ACTION = ("require", "optional", "forbid")
_MAX_CELLS = 4096


def _check(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def _identifier(key: Any) -> bool:
    return isinstance(key, str) and re.fullmatch(r"[\w.-]{1,96}", key) is not None


def _parse(s: str) -> tuple[str, Any]:
    _check(isinstance(s, str) and 1 <= len(s) <= 500, "invalid rule value")
    if re.fullmatch(r"-?[0-9]{1,32}(?:\.[0-9]{1,32})?", s):
        return "number", Fraction(s)
    if re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", s):
        return "clock", int(s[:2]) * 60 + int(s[3:])
    return "text", s


@dataclass(frozen=True)
class _Test:
    key: str
    op: str
    kind: str
    value: Any


@dataclass(frozen=True)
class _Group:
    union: bool
    parts: tuple[_Group | _Test, ...]


def _compile(node: dict, atoms: list[_Test], depth: int = 0) -> _Test | _Group:
    _check(isinstance(node, dict) and depth <= 8, "invalid or deep predicate")
    if set(node) in ({"all"}, {"any"}):
        children = next(iter(node.values()))
        _check(
            isinstance(children, list) and 1 <= len(children) <= 64,
            "empty or large group",
        )
        return _Group(
            "any" in node, tuple(_compile(c, atoms, depth + 1) for c in children)
        )
    _check(
        set(node) == {"field", "op", "value"} and _identifier(node["field"]),
        "invalid predicate",
    )
    kind, literal = _parse(node["value"])
    op = node["op"]
    _check(
        isinstance(op, str) and op in _OPS and (kind != "text" or op in ("==", "!=")),
        "invalid comparison",
    )
    test = _Test(node["field"], op, kind, literal)
    atoms.append(test)
    _check(len(atoms) <= 128, "predicate budget exceeded")
    return test


def _holds(node: _Test | _Group, inputs: dict) -> bool:
    if isinstance(node, _Group):
        return (any if node.union else all)(_holds(c, inputs) for c in node.parts)
    val = inputs.get(node.key)
    return val is not None and _OPS[node.op](val, node.value)


@dataclass
class _Rule:
    name: str
    condition: _Test | _Group
    atoms: list[_Test]
    effects: dict[str, int]


@dataclass
class _Policy:
    purpose: str
    base: dict[str, int]
    rules: list[_Rule]
    types: dict[str, str]


def _effects(spec: dict, keys: tuple[str, ...], fields: dict) -> dict[str, int]:
    effects: dict[str, int] = {}
    # The order is deny > required > optional > absent.
    for name, rank in zip(keys, (2, 1, 3), strict=True):
        group = spec.get(name, [])
        _check(isinstance(group, list) and len(group) <= len(fields), "bad field list")
        for key in group:
            _check(
                _identifier(key) and key in fields and key not in effects,
                "conflicting or unknown field",
            )
            effects[key] = rank
    return effects


def _policy(spec: dict, fields: dict) -> _Policy:
    _check(
        isinstance(spec, dict) and set(spec) <= {*_BASE, "purpose", "rules", "note"},
        "invalid version",
    )
    purpose = spec.get("purpose", "")
    _check(
        isinstance(purpose, str) and 1 <= len(purpose.strip()) <= 500, "invalid purpose"
    )
    base = _effects(spec, _BASE, fields)
    rules = spec.get("rules", [])
    _check(isinstance(rules, list) and len(rules) <= 32, "rule budget exceeded")
    compiled: list[_Rule] = []
    types: dict[str, str] = {}
    denied: set[str] = set()
    atom_count = 0
    for r in rules:
        _check(
            isinstance(r, dict)
            and set(r) <= {*_ACTION, "id", "when", "why"}
            and _identifier(r.get("id")),
            "invalid rule",
        )
        _check(all(prev.name != r["id"] for prev in compiled), "duplicate rule")
        effects = _effects(r, _ACTION, fields)
        _check(bool(effects), "empty rule")
        denied.update(k for k, rank in effects.items() if rank == 3)
        atoms: list[_Test] = []
        cond = _compile(r.get("when"), atoms)
        atom_count += len(atoms)
        _check(atom_count <= 128, "version predicate budget exceeded")
        for a in atoms:
            _check(
                types.setdefault(a.key, a.kind) == a.kind,
                "incompatible comparison types",
            )
        compiled.append(_Rule(r["id"], cond, atoms, effects))
    # Reading only unconditional, non-sensitive inputs eliminates recursive
    # dependencies. An optional input can still promote itself to required.
    for k in types:
        _check(
            base.get(k) in (1, 2)
            and k not in denied
            and fields[k]["tier"] in ("S0", "S1", "S2"),
            "ineligible predicate source",
        )
    return _Policy(purpose, base, compiled, types)


def _catalog(merchant: dict) -> dict[str, _Policy]:
    _check(
        isinstance(merchant, dict) and _identifier(merchant.get("id")),
        "invalid merchant",
    )
    fields = merchant.get("fields", {})
    versions = merchant.get("versions", {})
    _check(isinstance(fields, dict) and 1 <= len(fields) <= 8, "invalid field catalog")
    for key, meta in fields.items():
        _check(
            _identifier(key)
            and isinstance(meta, dict)
            and meta.get("tier") in ("S0", "S1", "S2", "S3"),
            "unknown field or tier",
        )
    _check(
        isinstance(versions, dict)
        and 1 <= len(versions) <= 32
        and all(map(_identifier, versions)),
        "invalid versions",
    )
    first = merchant.get("initial_version")
    _check(_identifier(first) and first in versions, "unknown initial version")
    return {v: _policy(s, fields) for v, s in versions.items()}


def validate(merchant: dict) -> None:
    """Validate every version before replay. Invalid input raises ValueError."""
    _catalog(merchant)


def _get(catalog: dict[str, _Policy], version: str) -> _Policy:
    _check(_identifier(version) and version in catalog, "unknown policy version")
    return catalog[version]


def scope(merchant: dict, version: str) -> set[str]:
    """Syntactic upper bound on possibly requested fields, never a grant."""
    p = _get(_catalog(merchant), version)
    return {
        k
        for group in [p.base, *(r.effects for r in p.rules)]
        for k, rank in group.items()
        if rank != 3 and p.base.get(k) != 3
    }


def resolve(merchant: dict, version: str, visible: dict[str, str]) -> dict:
    """Use only caller-filtered inputs. Never pass raw facts as visible."""
    p = _get(_catalog(merchant), version)
    _check(isinstance(visible, dict), "visible inputs must be a mapping")
    inputs = {}
    for k in p.types.keys() & visible.keys():
        kind, val = _parse(visible[k])
        _check(kind == p.types[k], "predicate input type mismatch")
        inputs[k] = val
    ranks = p.base.copy()
    fired = []
    for r in p.rules:
        if _holds(r.condition, inputs):
            fired.append(r.name)
            for key, rank in r.effects.items():
                if rank > ranks.get(key, 0):
                    ranks.pop(key, None)
                    ranks[key] = rank
    return {
        "required": [k for k, v in ranks.items() if v == 2],
        "optional": [k for k, v in ranks.items() if v == 1],
        "forbidden": [k for k, v in ranks.items() if v == 3],
        "fired_rules": fired,
    }


def _partition(kind: str, cuts: set) -> list:
    """One witness per cell on which every comparison has constant truth."""
    points = sorted(cuts)
    if kind == "text":
        # Only equality and disequality are defined on text.
        return [None, *points, object()]
    if kind == "clock":
        return [
            None,
            *sorted({t + d for t in points for d in (-1, 0, 1) if 0 <= t + d < 1440}),
        ]
    # Exact rational midpoints conservatively include even tiny open intervals.
    gaps = [(a + b) / 2 for a, b in itertools.pairwise(points)]
    return [None, points[0] - 1, *points, *gaps, points[-1] + 1]


def _delta(left: _Policy, right: _Policy, field: str) -> str:
    rules = [[r for r in p.rules if field in r.effects] for p in (left, right)]
    cuts: dict[str, set] = {}
    types: dict[str, str] = {}
    for group in rules:
        for r in group:
            for a in r.atoms:
                if types.setdefault(a.key, a.kind) != a.kind:
                    return "unknown"
                cuts.setdefault(a.key, set()).add(a.value)
    cells = [_partition(types[k], c) for k, c in cuts.items()]
    if math.prod(map(len, cells)) > _MAX_CELLS:
        return "unknown"

    def requested(p: _Policy, active: list[_Rule], values: dict) -> bool:
        rank = p.base.get(field, 0)
        for r in active:
            if _holds(r.condition, values):
                rank = max(rank, r.effects[field])
        return rank in (1, 2)

    gained = lost = False
    for combo in itertools.product(*cells):
        values = dict(zip(cuts, combo, strict=True))
        was = requested(left, rules[0], values)
        now = requested(right, rules[1], values)
        gained |= now and not was
        lost |= was and not now
        if gained and lost:
            return "changed"
    return "expanded" if gained else "narrowed" if lost else "unchanged"


def compare(merchant: dict, old: str, new: str) -> dict[str, str]:
    """Only unchanged/narrowed are eligible for carryover within one purpose."""
    catalog = _catalog(merchant)
    a, b = _get(catalog, old), _get(catalog, new)
    if a.purpose != b.purpose:
        return dict.fromkeys(merchant["fields"], "changed")
    if a == b:
        return dict.fromkeys(merchant["fields"], "unchanged")
    return {k: _delta(a, b, k) for k in merchant["fields"]}
