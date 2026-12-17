"""Scoped R3.4 fact snapshots for an order and its explicitly linked profile.

Only normalized Observation rows go in. Never re-label profile evidence as an
order fact. This is a reviewer projection, not a merchant delivery packet.
"""

from typing import Any

from . import oracle

Row = dict[str, Any]
_PROOF_KEYS = ("event_id", "id", "entity", "source", "available_at", "occurred_at")


def _entry(state: str, row: Row | None = None) -> Row:
    proof = {key: row[key] if row else None for key in _PROOF_KEYS}
    return dict(proof, state=state, value=row["value"] if row else None)


def _choose(claims: list[Row], at: str) -> Row:
    # Rank only already-effective assertions. Decide supersession BEFORE
    # expiry, so an expired correction cannot reveal its superseded value.
    winners = oracle._winners(claims)
    active = [row for row in winners if oracle._active(row, at)]
    if not active:
        return _entry("expired")
    if len({row["value"] for row in active}) != 1:
        return _entry("conflict")
    # A re-delivery must not replace the identity or clock of the first proof.
    proof = min(active, key=lambda r: (r["available_at"], r["event_id"], r["id"]))
    return _entry("known", proof)


def snapshot(
    rows: list[Row],
    at: str,
    booking: str,
    profile: str | None,
    audience: str,
    fields: list[str],
) -> dict[str, Row]:
    """Return exactly the requested fields, using normalized +08:00 timestamps.

    Within one entity the R3 oracle ranks revisions per source, then authority
    and event time. An effective booking assertion shadows profile evidence
    even on expiry or conflict. Revocation on either entity dominates both.
    Merchant fields are literal keys, including names used by derived tasks.
    """
    scope = audience.split("/")
    if len(scope) != 3 or not all(scope) or "*" in audience:
        raise ValueError("explicit principal, recipient and purpose required")
    if not booking or profile in ("", booking):
        raise ValueError("distinct booking and optional profile required")
    principal, recipient, purpose = scope
    entities = [booking] if profile is None else [booking, profile]
    streams: dict[str, list[Row]] = {entity: [] for entity in entities}
    seen: dict[str, Row] = {}
    deliveries: set[str] = set()
    for row in rows:
        if row["entity"] not in streams or oracle._tick(row) > at:
            continue
        if "*" in row["access"]:
            raise ValueError("wildcard access is not supported")
        if audience not in row["access"]:
            continue
        identity = {
            k: row[k]
            for k in oracle.OBS_KEYS
            if k not in ("id", "observed_at", "available_at")
        }
        if (
            row["id"] in deliveries
            or seen.setdefault(row["event_id"], identity) != identity
        ):
            raise ValueError("conflicting delivery or proof identity")
        deliveries.add(row["id"])
        op, values = oracle._read(row["text"])
        permission = row["kind"] == "permission" and op in oracle.ACL
        fact = row["kind"] == "fact" and op in ("确认", "更正")
        if len(values) != 1 or not (
            (permission and row["actor"] == "owner")
            or (fact and row["actor"] in {"owner", "service"})
        ):
            raise ValueError("invalid normalized assertion or permission")
        streams[row["entity"]].append(row)

    result: dict[str, Row] = {}
    denied: set[str] = set()
    for entity, stream in streams.items():
        scenario = dict(
            principal=principal,
            recipient=recipient,
            purpose=purpose,
            entity=entity,
            observations=stream,
        )
        visible, revoked, review = oracle._projection(scenario, at, at)
        if review:
            raise ValueError("native evidence requires review")
        denied.update(revoked)
        claims: dict[str, list[Row]] = {}
        for row in visible:
            if row["kind"] != "fact" or row["valid_from"] > at:
                continue
            _, values = oracle._read(row["text"])
            field, value = next(iter(values.items()))
            if field in fields and field not in result:
                claims.setdefault(field, []).append(dict(row, value=value))
        for field, group in claims.items():
            result[field] = _choose(group, at)

    for field in fields:
        if field in denied:
            result[field] = _entry("revoked")
        elif field not in result:
            result[field] = _entry("missing")
    return {field: result[field] for field in fields}
