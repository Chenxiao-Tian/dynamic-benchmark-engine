"""Closed, non-dispatching integration for a trusted synthetic host.

This wrapper is the supported merchant-to-provider integration. Authentication,
fresh permission history and human confirmation are supplied by trusted host
callbacks. No HTTP payload may choose either callback or set its own grant.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from pydantic import Field

from .context import _scenario, _snapshot
from .context_flow import Provider, run
from .context_profiles import PROFILES, SceneName
from .context_provider import Batch as SupplyBatch
from .context_types import Candidate, Preview
from .d32_evidence import scoped_prefix
from .exam import freeze
from .models import ID, Closed, Time, local_time
from .oracle import _read
from .r3_contract import Batch, ProviderRequest, snapshot, visible
from .task_coordinator import changes_due
from .wire import digest


class Approval(Closed):
    mode: Literal["synthetic_only"]
    scene: SceneName
    version: ID
    purpose: ID
    allowed: list[ID] = Field(min_length=1, max_length=8)


class Confirmation(Closed):
    tenant_id: ID
    task_id: ID
    snapshot_id: ID
    policy_digest: ID
    expires_at: Time
    # Independently supplied by the host. This is NOT inferred from the text.
    allowed: list[ID] = Field(min_length=1, max_length=8)


@dataclass(frozen=True, slots=True)
class AuditResult:
    status: str
    reason: str
    preview_size: int = 0
    dispatch_allowed: Literal[False] = field(default=False, init=False)


class SourceGrant(Closed):
    source: ID
    actor: Literal["owner", "organizer", "calendar", "service"]
    fields: list[ID] = Field(min_length=1, max_length=8)


class AuthorityEvent(Closed):
    """One entry after the trusted confirmation. Sequence starts at one."""

    seq: int = Field(ge=1, le=512)
    event_id: ID
    observed_at: Time
    effective_at: Time
    kind: Literal[
        "withdraw", "restore", "policy", "consent", "source", "correction", "heartbeat"
    ]


class AuthorityHistory(Closed):
    """Host attestation bound to the exact confirmation and its source projection."""

    confirmation_digest: ID
    reviewer: ID
    since: Time
    through: Time
    policy_expires_at: Time
    sources: list[SourceGrant] = Field(min_length=1, max_length=16)
    high_water: int = Field(ge=0, le=512)
    events: list[AuthorityEvent] = Field(max_length=512)


def _stable_window(x: Preview, scope: set[str], until: str) -> bool:
    t = x.task
    merged = t.model_copy(update={"observations": t.observations + x.updates})
    current = scoped_prefix(merged, until)
    scenario = _scenario(current)
    base = _snapshot(scenario, t.at)
    if base["review"]:
        return False
    audience = "/".join((t.principal, t.recipient, t.purpose))
    for tick, _ in changes_due(current.observations, t.entity, audience, t.at, until):
        snap = _snapshot(scenario, tick)
        if snap["review"] or any(
            snap["fields"][key] != base["fields"][key] for key in scope
        ):
            return False
    return True


def _valid_log(
    h: AuthorityHistory,
    t: Preview,
    c: Confirmation,
    scope: set[str],
    now: str,
    prior: AuthorityHistory | None,
) -> bool:
    req = t.task.requirements
    if (
        req is None
        or h.reviewer != req.source
        or h.confirmation_digest != digest(c.model_dump())
        or h.since != req.confirmed_at
        or not t.recheck_at <= now == h.through < min(c.expires_at, h.policy_expires_at)
        or len(h.events) != h.high_water
        or len({e.event_id for e in h.events}) != h.high_water
    ):
        return False
    if prior:
        mutable = {"through", "high_water", "events"}
        if (
            h.through < prior.through
            or h.events[: prior.high_water] != prior.events
            or h.model_dump(exclude=mutable) != prior.model_dump(exclude=mutable)
        ):
            return False
    previous = h.since
    for seq, event in enumerate(h.events, 1):
        if (
            event.seq != seq
            or not previous <= event.observed_at <= now
            or (event.kind != "heartbeat" and event.effective_at <= now)
        ):
            return False
        previous = event.observed_at
    sources: dict[tuple[str, str], set[str]] = {
        (g.source, g.actor): set(g.fields) for g in h.sources
    }
    if (
        len(sources) != len(h.sources)
        or set().union(*sources.values()) != scope
        or any(
            len(set(g.fields)) != len(g.fields) or not set(g.fields) <= scope
            for g in h.sources
        )
    ):
        return False
    # The strict route accepts one current, indivisible source fact per field.
    # A trusted host resolves historical revisions before handing off this view.
    seen: set[str] = set()
    for row in visible(t.task):
        if row.valid_from > t.task.at or (row.valid_to and row.valid_to <= t.task.at):
            continue
        op, fields = _read(row.text)
        keys = set(fields)
        if not keys & scope:
            continue
        if (
            op not in {"确认", "更正"}
            or len(keys) != 1
            or seen & keys
            or not keys <= sources.get((row.source, row.actor), set())
            or (row.valid_to and row.valid_to <= now)
        ):
            return False
        seen.update(keys)
    return set(req.required) <= seen


def assess(
    x: Preview,
    *,
    tenant_id: str,
    task_id: str,
    approval: Callable[[], Approval],
    confirmation: Callable[[], Confirmation | None],
    provider: Provider,
    history: Callable[[], AuthorityHistory] | None = None,
    clock: Callable[[], str] | None = None,
) -> AuditResult:
    """Read authority twice. The receiver gets no raw values or reusable Permit."""
    original = x
    try:
        x = Preview.model_validate(x.model_dump())
    except Exception:
        return AuditResult("blocked", "invalid_input")
    if (history is None) != (clock is None):
        return AuditResult("blocked", "incomplete_history_mode")
    t = x.task
    r = t.requirements
    if (
        r is None
        or t.brief
        or t.proposals
        or t.previous_brief
        or x.expected_plan_id is not None
        or t.count != 1
        or x.candidates
    ):
        return AuditResult("clarify", "explicit_confirmation_required")

    def authority() -> tuple[Approval, Confirmation] | None:
        a = Approval.model_validate(approval().model_dump())
        source = confirmation()
        if source is None:
            return None
        c = Confirmation.model_validate(source.model_dump())
        if (
            a.scene != t.scene
            or a.purpose != t.purpose
            or a.version == "default"
            or c.tenant_id != tenant_id
            or c.task_id != task_id
            or c.snapshot_id != snapshot(t)
            or c.policy_digest != digest(a.model_dump())
            or c.expires_at <= x.recheck_at
            or any(
                len(keys) != len(set(keys))
                or set(keys) - PROFILES[t.scene].labels.keys()
                for keys in (a.allowed, c.allowed)
            )
        ):
            return None
        return a, c

    try:
        start = authority()
        if not start:
            return AuditResult("blocked", "unconfirmed_scope")
        a, c = start
        scope = set(a.allowed) & set(c.allowed) & set(r.required + r.optional)
        if not set(r.required) <= scope:
            return AuditResult("blocked", "policy_denied")

        def capture() -> AuthorityHistory | None:
            if history is None or clock is None:
                return None
            record = AuthorityHistory.model_validate(history().model_dump())
            now = local_time(clock())
            if now != record.through:
                raise ValueError("stale journal")
            return record

        first = capture()
        if first and not _valid_log(first, x, c, scope, first.through, None):
            return AuditResult("blocked", "invalid_history")
        if original != x or not _stable_window(
            x, scope, first.through if first else x.recheck_at
        ):
            return AuditResult("blocked", "source_changed")
        config = dict(
            scene=t.scene, purpose=t.purpose, version=a.version, allowed=sorted(scope)
        )
        exam = freeze(t, policy=config)
        if exam.rubric()["status"] != "waiting":
            return AuditResult(exam.rubric()["status"], exam.rubric()["reason"])
        # Strict integration repeats the barrier after planning, immediately
        # before any host-supplied code can observe the authorized subset.
        sent_log = first

        def guarded(request: ProviderRequest) -> list[Candidate] | Batch | SupplyBatch:
            nonlocal sent_log
            if first is not None:
                if start != authority():
                    raise RuntimeError("authority changed before supply")
                fence = capture()
                if (
                    not fence
                    or not _valid_log(fence, x, c, scope, fence.through, first)
                    or original != x
                    or not _stable_window(x, scope, fence.through)
                    or not set(request.allowed) <= scope
                ):
                    raise RuntimeError("stale projection")
                sent_log = fence
            return provider(request)

        result = run(
            x,
            tenant=tenant_id,
            task_id=task_id,
            policy=config,
            expected_exam=exam,
            provider=guarded,
        )
        if start != authority():
            return AuditResult("blocked", "authority_changed")
        last = capture()
        if original != x:
            return AuditResult("blocked", "source_changed")
        if first and (
            last is None
            or not _valid_log(last, x, c, scope, last.through, sent_log)
            or not _stable_window(x, scope, last.through)
        ):
            return AuditResult("blocked", "history_changed")
        if result.permit is None:
            return AuditResult(result.internal["status"], result.internal["reason"])
        if not set(r.required) <= set(result.permit.projection) <= scope:
            return AuditResult("blocked", "projection_mismatch")
        return AuditResult("shadow", "verified_preview", len(result.permit.projection))
    except Exception:
        # Host callbacks are a trust boundary. Never echo host data or exception text.
        return AuditResult("blocked", "authority_or_provider_unavailable")


def assess_strict(
    x: Preview,
    *,
    tenant_id: str,
    task_id: str,
    approval: Callable[[], Approval],
    confirmation: Callable[[], Confirmation | None],
    provider: Provider,
    history: Callable[[], AuthorityHistory],
    clock: Callable[[], str],
) -> AuditResult:
    """Strict path. Missing host callbacks must never select legacy mode."""
    if not callable(history) or not callable(clock):
        return AuditResult("blocked", "incomplete_history_mode")
    return assess(
        x,
        tenant_id=tenant_id,
        task_id=task_id,
        approval=approval,
        confirmation=confirmation,
        provider=provider,
        history=history,
        clock=clock,
    )
