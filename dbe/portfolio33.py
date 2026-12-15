"""Optional synthetic first-wheel experiment. No task text, answer or release path."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import combinations
from typing import Annotated, Any

from pydantic import Field, model_validator

from .context_profiles import PROFILES, SceneName
from .models import ID, Closed
from .wire import digest

Row = dict[str, Any]
Fields = frozenset[str]


class Pair(Closed):
    left: ID
    right: ID
    delta: int = Field(ge=-100, le=100)


class Prior(Closed):
    """available is an upstream intersection, never a grant from this experiment."""

    scene: SceneName
    required: list[ID] = Field(min_length=1, max_length=8)
    optional: list[ID] = Field(default_factory=list, max_length=8)
    forbidden: list[ID] = Field(default_factory=list, max_length=8)
    available: list[ID] = Field(max_length=8)
    units: dict[ID, Annotated[int, Field(ge=1, le=20)]] = Field(
        default_factory=dict, max_length=8
    )
    values: dict[ID, Annotated[int, Field(ge=0, le=100)]] = Field(
        default_factory=dict, max_length=8
    )
    max_units: int = Field(ge=1, le=160)
    interactions: list[Pair] = Field(default_factory=list, max_length=28)

    @model_validator(mode="after")
    def validate_input(self) -> Prior:
        asked = self.required + self.optional
        if len(set(asked)) != len(asked) or any(
            len(set(xs)) != len(xs) for xs in (self.available, self.forbidden)
        ):
            raise ValueError("duplicate or inconsistent roles")
        known = set(PROFILES[self.scene].labels)
        if (
            set(asked + self.forbidden + self.available)
            | self.units.keys()
            | self.values.keys()
        ) - known:
            raise ValueError("unregistered field")
        edges = set()
        for p in self.interactions:
            edge = frozenset((p.left, p.right))
            if len(edge) != 2 or not edge <= known or edge in edges or not p.delta:
                raise ValueError("invalid or repeated interaction")
            edges.add(edge)
        return self

    def cost(self, key: str) -> int:
        return self.units.get(key, 1)

    def value(self, key: str) -> int:
        return self.values.get(key, 10 if key in self.required else 2)


@dataclass(frozen=True, slots=True)
class FrozenSelection:
    _raw: bytes = field(repr=False)

    @property
    def ticket_id(self) -> str:
        return digest(json.loads(self._raw))

    def inspect(self) -> Row:
        return dict(ticket_id=self.ticket_id, **json.loads(self._raw))


def _scope(p: Prior) -> tuple[Fields, list[str], str]:
    required = frozenset(p.required)
    safe = set(p.available) - set(p.forbidden)
    allowed = sorted(set(p.optional) & safe)
    if required.intersection(p.forbidden):
        return required, allowed, "required_forbidden"
    if not required <= safe:
        return required, allowed, "required_unavailable"
    if sum(p.cost(k) for k in required) > p.max_units:
        return required, allowed, "required_over_budget"
    return required, allowed, "ok"


def _additive(p: Prior, fixed: Fields, keys: list[str]) -> Fields | None:
    """Exact additive knapsack, one best partial solution per verification cost."""
    base = sum(p.cost(k) for k in fixed)
    if base > p.max_units:
        return None
    states = {base: (0, ())}  # type: dict[int,tuple[int,tuple[str,...]]]
    for k in sorted(set(keys) - fixed):
        for cost, (value, extra) in list(states.items()):
            new = cost + p.cost(k)
            if new > p.max_units:
                continue
            proposal = (value + p.value(k) - p.cost(k), (*extra, k))
            old = states.get(new)
            if old is None or (-proposal[0], proposal[1]) < (-old[0], old[1]):
                states[new] = proposal
    winner = min(states, key=lambda c: (-states[c][0], c, states[c][1]))
    return fixed.union(states[winner][1])


def _greedy(p: Prior, hard: Fields, keys: list[str]) -> Fields:
    chosen = set(hard)
    left = p.max_units - sum(p.cost(k) for k in chosen)
    while True:
        moves = []
        for k in set(keys) - chosen:
            cost = p.cost(k)
            gain = (
                p.value(k)
                - cost
                + sum(
                    pair.delta
                    for pair in p.interactions
                    if (pair.left == k and pair.right in chosen)
                    or (pair.right == k and pair.left in chosen)
                )
            )
            if gain > 0 and cost <= left:
                moves.append((-Fraction(gain, cost), -gain, cost, k))
        if not moves:
            return frozenset(chosen)
        _, _, cost, k = min(moves)
        chosen.add(k)
        left -= cost


def _proposals(p: Prior, hard: Fields, keys: list[str]) -> Iterator[Fields]:
    """Additive seed, interaction counterproposals, then smaller feasible subsets."""
    initial = _additive(p, hard, keys)
    if initial is None:
        return
    yield initial
    live = hard.union(keys)
    pairs = [
        x
        for x in p.interactions
        if {x.left, x.right} <= live and not {x.left, x.right} <= hard
    ]
    if not pairs:
        return
    for pair in sorted(pairs, key=lambda x: (-abs(x.delta), sorted((x.left, x.right)))):
        endpoints = sorted((pair.left, pair.right))
        if pair.delta > 0:
            bundle = hard.union(endpoints)
            fill = _additive(p, bundle, keys)
            if fill is not None:
                yield fill
                yield bundle
        else:
            for drop in endpoints:
                if drop not in hard:
                    alternative = _additive(p, hard, [k for k in keys if k != drop])
                    if alternative is not None:
                        yield alternative
    for size in range(len(keys) + 1):
        for group in combinations(keys, size):
            selected = hard.union(group)
            if sum(p.cost(k) for k in selected) <= p.max_units:
                yield selected


def _rate(p: Prior, selected: Fields) -> Row:
    hard = frozenset(p.required)
    cost = sum(p.cost(k) for k in selected)
    if (
        not hard <= selected
        or not selected <= set(p.available) & set(p.required + p.optional)
        or selected.intersection(p.forbidden)
        or cost > p.max_units
    ):
        raise ValueError("ineligible proposal")
    active = [x for x in p.interactions if {x.left, x.right} <= selected]
    pairs = [
        dict(fields=sorted([x.left, x.right]), delta=x.delta)
        for x in sorted(active, key=lambda x: sorted([x.left, x.right]))
    ]
    parts = dict(
        hard=sum(p.value(k) for k in hard),
        optional=sum(p.value(k) for k in selected - hard),
        interaction=sum(x.delta for x in active),
        verification=-cost,
    )
    return dict(
        required=sorted(hard),
        optional=sorted(selected - hard),
        cost=cost,
        score=sum(parts.values()),
        breakdown=parts,
        active_pairs=pairs,
    )


def _rank(row: Row) -> tuple[Any, ...]:
    return (-row["score"], row["cost"], row["optional"])


def freeze(prior: Prior, *, limit: int = 50) -> FrozenSelection:
    """Seal one review proposal. Limit counts distinct, fully rated feasible rubrics."""
    if type(limit) is not int or not 1 <= limit <= 128:
        raise ValueError("limit must be an integer from 1 to 128")
    p = Prior.model_validate(prior.model_dump())
    hard, keys, reason = _scope(p)
    rated: dict[Fields, Row] = {}
    if reason == "ok":
        for proposal in _proposals(p, hard, keys):
            if proposal not in rated:
                rated[proposal] = _rate(p, proposal)
            if len(rated) == limit:
                break
    ranking = sorted(rated.values(), key=_rank)
    best = ranking[0] if ranking else None
    record = dict(
        version="portfolio/3.3",
        scene=p.scene,
        prior=p.model_dump(),
        prior_id=digest(p.model_dump()),
        limit=limit,
        rated=len(ranking),
        selected=best,
        alternatives=ranking[1:],
        reason=reason if not ranking else "highest_prior_net_value",
        status="selected" if ranking else "abstain",
        dispatch_allowed=False,
        margin=ranking[0]["score"] - ranking[1]["score"] if len(ranking) > 1 else None,
        tie_break=["score_desc", "cost_asc", "optional_lex"],
    )
    return FrozenSelection(
        json.dumps(
            record, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    )


def _oracle(p: Prior) -> Row:
    """Independent exhaustive reference: integer masks, no generator or rating calls."""
    hard = set(p.required)
    options = sorted(set(p.optional).intersection(p.available).difference(p.forbidden))
    feasible = []
    for mask in range(1 << len(options)):
        extra = [k for i, k in enumerate(options) if (mask >> i) & 1]
        chosen = hard.union(extra)
        cost = sum(p.units.get(k, 1) for k in chosen)
        if (
            chosen.intersection(p.forbidden)
            or chosen.difference(p.available)
            or cost > p.max_units
        ):
            continue
        score = sum(p.values.get(k, 10 if k in hard else 2) for k in chosen) - cost
        for pair in p.interactions:
            if pair.left in chosen and pair.right in chosen:
                score += pair.delta
        feasible.append((-score, cost, extra))
    if not feasible:
        return dict(score=None, cost=None, optional=[], rated=0)
    best, units, bonus = min(feasible)
    return dict(score=-best, cost=units, optional=bonus, rated=len(feasible))


def compare(prior: Prior) -> Row:
    """Offline comparison. Only the two precommitted portfolios use freeze."""
    p = Prior.model_validate(prior.model_dump())
    hard, keys, reason = _scope(p)
    one = freeze(p, limit=1).inspect()
    many = freeze(p, limit=50).inspect()
    result: Row = {}
    if reason == "ok":
        direct = _additive(p, hard, keys)
        assert direct is not None
        result["direct"] = dict(_rate(p, direct), rated=1)
        result["greedy"] = dict(_rate(p, _greedy(p, hard, keys)), rated=1)
    else:
        for name in ("direct", "greedy"):
            result[name] = dict(score=None, cost=None, optional=[], rated=0)
    for name, source in [("limit_1", one), ("limit_50", many)]:
        result[name] = dict(
            source["selected"] or dict(score=None, cost=None, optional=[]),
            rated=source["rated"],
            ticket_id=source["ticket_id"],
        )
    result["oracle"] = _oracle(p)
    best = result["oracle"]["score"]
    for record in result.values():
        if (record["score"] is None) != (best is None):
            raise AssertionError("feasibility disagreement")
        record["regret"] = None if best is None else best - record["score"]
        if record["regret"] is not None and record["regret"] < 0:
            raise AssertionError("exceeded exhaustive optimum")
    return result


def component_direct(prior: Prior) -> Row:
    """Exact direct solver of the stated objective, independent of the portfolio.

    Factor the optional interaction graph. Evaluate each component locally,
    then merge by cost. The score of all mandatory fields is constant here.
    """
    p = Prior.model_validate(prior.model_dump())
    hard, keys, reason = _scope(p)
    if reason != "ok":
        return dict(
            score=None, cost=None, optional=[], rated=0, partial=0, transitions=0
        )
    remaining = set(keys)
    groups = []
    while remaining:
        group = {min(remaining)}
        while True:
            neighbors = set(group)
            for x in p.interactions:
                if x.left in group and x.right in remaining:
                    neighbors.add(x.right)
                if x.right in group and x.left in remaining:
                    neighbors.add(x.left)
            if group == neighbors:
                break
            group = neighbors
        groups.append(sorted(group))
        remaining -= group
    Table = dict[int, tuple[int, tuple[str, ...]]]
    states: Table = {sum(p.cost(k) for k in hard): (0, ())}
    partial = 0
    transitions = 0
    for fields in groups:
        after: Table = {}
        for size in range(len(fields) + 1):
            for extra in combinations(fields, size):
                partial += 1
                activated = hard.union(extra)
                units = sum(p.cost(k) for k in extra)
                gain = (
                    sum(p.value(k) for k in extra)
                    - units
                    + sum(
                        x.delta
                        for x in p.interactions
                        if x.left in activated
                        and x.right in activated
                        and (x.left in extra or x.right in extra)
                    )
                )
                for cost, (value, old) in states.items():
                    transitions += 1
                    at = units + cost
                    if at > p.max_units:
                        continue
                    winner = (value + gain, tuple(sorted((*old, *extra))))
                    if at not in after or (-winner[0], winner[1]) < (
                        -after[at][0],
                        after[at][1],
                    ):
                        after[at] = winner
        states = after
    chosen = min(states, key=lambda k: (-states[k][0], k, states[k][1]))
    return dict(
        _rate(p, hard.union(states[chosen][1])),
        rated=1,
        partial=partial,
        transitions=transitions,
        largest_component=max((len(g) for g in groups), default=0),
    )
