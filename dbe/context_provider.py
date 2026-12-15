"""R3.2 local-only candidate builder over the authorized source projection.

Observation has no tenant identifier. Its trusted adapter must partition by
tenant before returning a ProviderRequest and include the complete applicable
withdrawal/authorization history. The entire response envelope is checked.
No cache, score, brief, paper, answer key, or outbound client is available.
"""

import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations
from time import monotonic_ns
from typing import Any, Protocol

from .context_profiles import PROFILES
from .context_types import Candidate, Claim
from .models import Observation
from .r3_contract import Binding, ProviderRequest
from .wire import digest

_AUTHORITY = {"owner": 3, "organizer": 3, "service": 2, "calendar": 1}
_RIGHTS = {"撤销授权", "恢复授权"}
_CLEAR = _RIGHTS | {"撤回", "澄清"}
_WRITE = {"确认", "更正", "待确认"}


class _BuildError(ValueError):
    """A valid source value cannot be encoded into the bounded wire claim."""


class Source(Protocol):
    """An explicit alternative to the fixture source. No implicit fallback.

    Read once, enforce deadline_ns using the same monotonic clock, and return
    a scoped response or raise TimeoutError / OSError. Do not log payloads.
    """

    def fetch(
        self, binding: Binding, at: str, allowed: tuple[str, ...], deadline_ns: int
    ) -> ProviderRequest: ...


@dataclass(frozen=True)
class Batch:
    binding: Binding
    candidates: list[Candidate]
    pool_id: str
    status: str
    missing: dict[str, int]
    elapsed_ns: int

    def metrics(self) -> dict[str, Any]:
        return dict(
            pool_id=self.pool_id,
            status=self.status,
            missing=dict(self.missing),
            count=len(self.candidates),
            elapsed_ns=self.elapsed_ns,
        )


@dataclass(frozen=True)
class _Fact:
    row: Observation
    op: str
    value: str
    record_fields: frozenset[str]


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate field")
    return dict(pairs)


def _decode(text: str) -> tuple[str, dict[str, str]]:
    raw = text.strip()
    if raw.startswith("{"):
        doc = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(doc, dict) or set(doc) != {"op", "values"}:
            raise ValueError("invalid source object")
        op, values = doc["op"], doc["values"]
    else:
        op, _, tail = raw.partition(" ")
        if op in _CLEAR:
            values = {tail.strip(): ""}
        elif op in _WRITE:
            values = {}
            for token in tail.split(";"):
                name, _, value = token.partition("=")
                key = name.strip()
                if key in values:
                    raise ValueError("duplicate assignment")
                values[key] = value.strip()
        else:
            values = {}
    if not isinstance(op, str):
        raise ValueError("invalid operation")
    if op in {"建议", "无关"}:
        return op, {}
    if (
        op not in _CLEAR | _WRITE
        or not isinstance(values, dict)
        or not values
        or any(
            not re.fullmatch(r"[\w.-]+", key)
            or not isinstance(value, str)
            or (op in _WRITE and not value.strip())
            or (op in _CLEAR and value)
            for key, value in values.items()
        )
    ):
        raise ValueError("unsupported source record")
    return op, values


def _latest(items: list[_Fact]) -> list[_Fact]:
    """Source revisions are local. Equal authority/time remain tied."""
    revision: dict[str, int] = {}
    for item in items:
        row = item.row
        revision[row.source] = max(revision.get(row.source, -1), row.revision)
    heads = [i for i in items if i.row.revision == revision[i.row.source]]

    def precedence(item: _Fact) -> tuple[int, str]:
        return _AUTHORITY[item.row.actor], item.row.occurred_at

    if not heads:
        return []
    best = max(map(precedence, heads))
    return [i for i in heads if precedence(i) == best]


def _collect(req: ProviderRequest) -> tuple[dict[str, Claim], dict[str, int]]:
    bind = req.binding
    audience = "/".join((bind.principal, bind.recipient, bind.purpose))
    facts: dict[str, list[_Fact]] = defaultdict(list)
    rules: dict[str, list[_Fact]] = defaultdict(list)
    events: dict[str, str] = {}
    deliveries: dict[str, str] = {}
    expired: set[str] = set()
    denied_rows = False
    for row in req.observations:
        if row.entity != bind.entity or row.available_at > req.at:
            continue
        if audience not in row.access or "*" in row.access:
            denied_rows = True
            continue
        payload = digest(row.model_dump(exclude={"id", "observed_at", "available_at"}))
        identity = digest(row.model_dump())
        if deliveries.setdefault(row.id, identity) != identity:
            raise ValueError("ambiguous delivery")
        if row.event_id in events:
            if events[row.event_id] != payload:
                raise ValueError("ambiguous event")
            continue
        events[row.event_id] = payload
        op, fields = _decode(row.text)
        if row.kind == "permission" and op not in _RIGHTS:
            raise ValueError("invalid policy")
        if row.actor not in _AUTHORITY or row.valid_from > req.at:
            continue
        if row.valid_to and row.valid_to <= req.at:
            if op in _WRITE:
                expired.update(fields)
            continue
        record_fields = frozenset(fields)
        for key, value in fields.items():
            item = _Fact(row, op, value, record_fields)
            if op in _RIGHTS:
                if _AUTHORITY[row.actor] == 3:
                    rules[key].append(item)
            elif key in req.allowed:
                facts[key].append(item)
    denied = {
        key
        for key, entries in rules.items()
        if any(i.op == "撤销授权" for i in _latest(entries))
    }
    permitted = set(req.allowed) - denied
    claims: dict[str, Claim] = {}
    missing: Counter[str] = Counter()
    for key in sorted(req.allowed):
        leaders = _latest(facts[key])
        if key in denied:
            missing["denied"] += 1
        elif not leaders:
            missing["expired" if key in expired else "absent"] += 1
        elif (
            len(
                {
                    ("known" if i.op in {"确认", "更正"} else i.op, i.value)
                    for i in leaders
                }
            )
            > 1
        ):
            missing["conflict"] += 1
        elif leaders[0].op not in {"确认", "更正"}:
            missing["withdrawn" if leaders[0].op == "撤回" else "unconfirmed"] += 1
        elif any(i.record_fields - permitted for i in leaders):
            missing["mixed_scope"] += 1
        else:
            if len(leaders[0].value) > 1000:
                raise _BuildError("claim limit exceeded")
            proof = min(i.row.event_id for i in leaders)
            claims[key] = Claim(
                status="known", value=leaders[0].value, evidence=[proof]
            )
    if denied_rows and not events:
        return {}, {"denied": len(req.allowed)}
    return claims, dict(missing)


# Coefficients for a finite covering problem, never a score for the exam.
# Fixed using all nonempty subsets of anonymous labels. See R32_DELIVERY.md.
_WIDTH_WEIGHTS = {
    6: (0, 4, 5, 6, 5, 1, 1),
    7: (0, 4, 4, 5, 1, 1, 1, 1),
    8: (0, 4, 4, 2, 3, 1, 1, 1, 1),
}


@lru_cache(maxsize=3)
def _cover(size: int) -> tuple[int, ...]:
    """Cache only anonymous bit masks, never fields, facts or identifiers.

    Start with the full set and its leave-one-out subsets. At each step
    maximize the weighted reduction of the smallest containing packet,
    divided by the number of copied claims. Ties prefer fewer fields and
    then the smaller mask. The default request has room for 24 packets.
    """
    weights = _WIDTH_WEIGHTS[size]
    all_bits = (1 << size) - 1
    widths = [i.bit_count() for i in range(all_bits + 1)]
    best = [size - 1] * all_bits + [size]
    children: dict[int, list[int]] = {}
    for mask in range(1, all_bits):
        if widths[mask] >= size - 1:
            continue
        contained = []
        child = mask
        while child:
            contained.append(child)
            child = (child - 1) & mask
        children[mask] = contained
    extra: list[int] = []
    for _ in range(24 - size - 1):

        def benefit(mask: int) -> tuple[float, int, int]:
            width = widths[mask]
            saving = sum(
                weights[widths[part]] * (best[part] - width)
                for part in children[mask]
                if best[part] > width
            )
            return (saving / width, -width, -mask)

        chosen = max(children, key=benefit)
        extra.append(chosen)
        for child in children.pop(chosen):
            best[child] = min(best[child], widths[chosen])
    return tuple(extra)


def _sets(fields: tuple[str, ...]) -> Iterator[tuple[str, ...]]:
    # Reserve one slot for a complete projection, even with a one-item cap.
    # Reserve all leave-one-out subsets before narrower packets. With an
    # eight-field scope, enumerating smallest first exhausted a 24-packet
    # budget before a second package could ever meet a three-field task.
    if not fields:
        return
    yield fields
    size = len(fields)
    if size > 1:
        yield from combinations(fields, size - 1)
    seen: set[tuple[str, ...]] = set()
    if size in _WIDTH_WEIGHTS:
        for mask in _cover(size):
            subset = tuple(k for i, k in enumerate(fields) if mask & (1 << i))
            seen.add(subset)
            yield subset
    # For larger budgets and smaller domains retain the deterministic
    # rotations and exhaustive fallback. Never pad a pool with duplicates.
    widths = sorted(range(1, size - 1), key=lambda n: (abs(2 * n - size), n))
    for width in widths:
        for start in range(size):
            subset = tuple(sorted((fields + fields)[start : start + width]))
            if subset not in seen:
                seen.add(subset)
                yield subset
    for width in widths:
        for subset in combinations(fields, width):
            if subset not in seen:
                yield subset


def provide(
    req: ProviderRequest,
    *,
    source: Source | None = None,
    timeout_ms: int = 1000,
    clock: Callable[[], int] = monotonic_ns,
) -> Batch:
    """Bounded, single-read acquisition. Late or invalid results are discarded."""
    started = clock()
    deadline = started + timeout_ms * 1_000_000
    bind = req.binding
    scope = bind.model_dump(exclude={"trace_id"})
    candidates: list[Candidate] = []
    missing: dict[str, int] = {}

    def finish(status: str) -> Batch:
        now = clock()
        if now >= deadline:
            status = "timeout"
        accepted = status in {"ok", "partial"}
        items = candidates if accepted else []
        return Batch(
            bind,
            items,
            digest([scope, [c.id for c in items]]),
            status,
            missing if accepted or status in {"no_facts", "denied"} else {},
            now - started,
        )

    profile = PROFILES[bind.scene]
    allowed = tuple(sorted(set(req.allowed)))
    if (
        not allowed
        or len(allowed) != len(req.allowed)
        or set(allowed) - profile.labels.keys()
        or (bind.recipient, bind.purpose) != (profile.recipient, profile.purpose)
    ):
        return finish("denied")
    if clock() >= deadline:
        return finish("timeout")
    try:
        reply = (
            req
            if source is None
            else source.fetch(bind.model_copy(deep=True), req.at, allowed, deadline)
        )
        if clock() >= deadline:
            return finish("timeout")
        if not isinstance(reply, ProviderRequest):
            return finish("invalid_source")
        if (
            reply.binding != bind
            or reply.at != req.at
            or tuple(sorted(reply.allowed)) != allowed
        ):
            return finish("denied")
        claims, missing = _collect(ProviderRequest.model_validate(reply.model_dump()))
        if not claims:
            return finish(
                "denied" if missing.get("denied") == len(allowed) else "no_facts"
            )
        for keys in _sets(tuple(sorted(claims))):
            if clock() >= deadline:
                return finish("timeout")
            fields = {k: claims[k].model_copy(deep=True) for k in keys}
            ident = digest([scope, {k: v.model_dump() for k, v in fields.items()}])
            candidates.append(
                Candidate(
                    id=ident,
                    principal=bind.principal,
                    recipient=bind.recipient,
                    purpose=bind.purpose,
                    entity=bind.entity,
                    fields=fields,
                )
            )
            if len(candidates) >= req.limit:
                break
        return finish("partial" if missing else "ok")
    except TimeoutError:
        return finish("timeout")
    except OSError:
        return finish("unavailable")
    except _BuildError:
        return finish("construction_failed")
    except (ValueError, TypeError, RecursionError):
        return finish("invalid_source")


def supply(request: ProviderRequest) -> list[Candidate]:
    """Local fixture-only entry point. This never resolves a connector by name."""
    return provide(request).candidates
