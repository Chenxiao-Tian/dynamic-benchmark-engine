"""Check proof scope against the original source record, not just its claim."""

from .context_types import Candidate, Task
from .oracle import _read


def scoped_prefix(task: Task, through: str) -> Task:
    """Keep delivery identifiers local to their authorized, observed stream.

    Compile only the known prefix. Do not let a later or unrelated principal's
    delivery affect the identity checks for this decision.
    """
    audience = "/".join((task.principal, task.recipient, task.purpose))
    return task.model_copy(
        update={
            "observations": [
                row
                for row in task.observations
                if row.entity == task.entity
                and audience in row.access
                and row.available_at <= through
            ],
        }
    )


def mixed_evidence(task: Task, allowed: set[str]) -> set[str]:
    """A receipt for an indivisible record cannot prove just its permitted half.

    Only source events visible at decision time can be cited. Fresh evidence
    later in the window requires re-evaluation rather than a replacement claim.
    """
    audience = "/".join((task.principal, task.recipient, task.purpose))
    blocked: set[str] = set()
    for row in task.observations:
        if (
            row.entity != task.entity
            or audience not in row.access
            or row.available_at > task.at
            or row.valid_from > task.at
            or (row.valid_to and row.valid_to <= task.at)
        ):
            continue
        _, keys = _read(row.text)
        if keys.keys() - allowed:
            blocked.add(row.event_id)
    return blocked


def cites_mixed(packet: Candidate, blocked: set[str]) -> bool:
    return bool(blocked) and any(
        blocked.intersection(c.evidence) for c in packet.fields.values()
    )
