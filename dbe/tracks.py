"""Optional downstream diagnostics. Never read or rewrite a Data & Context verdict."""

from typing import Literal

from pydantic import Field

from .models import ID, Closed
from .wire import digest


class Check(Closed):
    track: Literal["execution", "response", "outcome"]
    item: ID
    expected: list[str] = Field(min_length=1, max_length=32)
    actual: str | None
    evidence: list[ID]
    evaluator: ID


def evaluate(rows: list[Check]) -> dict:
    groups: dict = {}
    for row in rows:
        track = groups.setdefault(row.track, {})
        if row.item in track:
            raise ValueError("duplicate downstream result")
        track[row.item] = {
            "status": "pending"
            if not row.evidence or row.actual is None
            else ("pass" if row.actual in row.expected else "fail"),
            "record": row.model_dump(),
            "digest": digest(row.model_dump()),
        }
    return groups
