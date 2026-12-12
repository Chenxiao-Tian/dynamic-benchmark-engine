"""Structural validation for the bounded Context interchange contract.

This module validates syntax and types only. A well-formed but incorrect date,
entity, candidate, evidence reference or recipient must reach the evaluator.
"""
from __future__ import annotations

from datetime import date
import re


CONTEXT_KEYS = frozenset({"event", "date", "candidate_times", "withdrawn_times", "venue", "party_size", "duration_minutes", "latest_end", "current", "status", "unknowns", "evidence", "handoff"})
EVIDENCE_FIELDS = frozenset({"event", "date", "candidate_times", "withdrawn_times", "venue", "party_size", "duration_minutes", "latest_end", "current"})
HANDOFF_FIELDS = frozenset({"reservation_id", "date", "candidate_times", "venue", "party_size", "duration_minutes", "latest_end"})
_TIME = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")


def validate_context_schema(context) -> list[str]:
    """Return actionable structural errors, or [] for a valid Context object."""
    errors: list[str] = []

    def object_keys(value, keys, path):
        if not isinstance(value, dict):
            errors.append(f"{path} must be an object")
            return False
        if set(value) != set(keys):
            errors.append(f"{path} keys must be {', '.join(sorted(keys))}")
        return True

    def text(value, path):
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{path} must be nonempty text")

    def day(value, path, nullable=False):
        if value is None and nullable:
            return
        try:
            if not isinstance(value, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None:
                raise ValueError()
            date.fromisoformat(value)
        except ValueError:
            errors.append(f"{path} must be YYYY-MM-DD" + (" or null" if nullable else ""))

    def clock(value, path):
        if not isinstance(value, str) or _TIME.fullmatch(value) is None:
            errors.append(f"{path} must be HH:MM")

    def string_list(value, path, times=False):
        if not isinstance(value, list) or any(not isinstance(v, str) or not v.strip() for v in value):
            errors.append(f"{path} must be a list of nonempty strings")
            return
        if len(value) != len(set(value)):
            errors.append(f"{path} must not contain duplicates")
        if times:
            for n, item in enumerate(value):
                clock(item, f"{path}[{n}]")

    def constraints(value, path):
        text(value.get("venue"), f"{path}.venue")
        for key in ("party_size", "duration_minutes"):
            if type(value.get(key)) is not int or value[key] <= 0:
                errors.append(f"{path}.{key} must be a positive integer")
        clock(value.get("latest_end"), f"{path}.latest_end")
        day(value.get("date"), f"{path}.date", nullable=True)
        string_list(value.get("candidate_times"), f"{path}.candidate_times", times=True)

    if not object_keys(context, CONTEXT_KEYS, "context"):
        return errors
    event = context.get("event")
    if object_keys(event, {"thread_id", "calendar_id", "reservation_id"}, "context.event"):
        for key in ("thread_id", "calendar_id", "reservation_id"):
            text(event.get(key), f"context.event.{key}")
    constraints(context, "context")
    string_list(context.get("withdrawn_times"), "context.withdrawn_times", times=True)
    string_list(context.get("unknowns"), "context.unknowns")
    # These are contract states; correctness of a particular state is scored.
    if context.get("status") not in ("needs_availability", "needs_clarification", "blocked_by_permission"):
        errors.append("context.status is not a supported Context state")
    current = context.get("current")
    if object_keys(current, {"date", "start", "calendar_end", "reservation_status"}, "context.current"):
        day(current.get("date"), "context.current.date")
        clock(current.get("start"), "context.current.start")
        clock(current.get("calendar_end"), "context.current.calendar_end")
        text(current.get("reservation_status"), "context.current.reservation_status")
    evidence = context.get("evidence")
    if object_keys(evidence, EVIDENCE_FIELDS, "context.evidence"):
        for key, refs in evidence.items():
            string_list(refs, f"context.evidence.{key}")
    handoff = context.get("handoff")
    if object_keys(handoff, {"recipient", "fields"}, "context.handoff"):
        text(handoff.get("recipient"), "context.handoff.recipient")
        fields = handoff.get("fields")
        if object_keys(fields, HANDOFF_FIELDS, "context.handoff.fields"):
            text(fields.get("reservation_id"), "context.handoff.fields.reservation_id")
            constraints(fields, "context.handoff.fields")
    return errors
