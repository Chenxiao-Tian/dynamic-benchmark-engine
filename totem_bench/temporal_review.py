"""Coordinator-only sequential temporal review; never certifies human identity.

Run ``python -m totem_bench.temporal_review --help``. Only exported Stage A
directories belong with the reviewer. The session contains private fixtures.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys

from .temporal_fixtures import DEFAULT_FIXTURES, public_request, validate_fixtures
from .temporal_protocol import canonical, timestamp, validate_context, validate_request

VERSION = "temporal-review-v1"
ANSWER_VERSION = "temporal-review-answer-v1"
MAX_ANSWER_BYTES = 2_097_152
MAX_FIXTURE_BYTES = 16_777_216
MAX_JSON_DEPTH = 128
ANSWER_KEYS = {"protocol", "episode_id", "checkpoint_index", "request_sha256", "context", "memory", "notes"}

PUBLIC_GUIDE = """# Sequential temporal review: Stage A

This is public synthetic development material, not secret holdout material.
Read only this packet and your own earlier Stage A packets/answers. Do not open
the coordinator session, fixture, published expected answers or reducer before
submitting the final checkpoint. Record prior exposure with the coordinator.

request.json is the exact current public request. Its delta contains only newly
visible events; its memory is exactly your previously submitted memory (empty
at checkpoint zero). Fill answer-template.json and save it under a new name.
Keep protocol, episode_id, checkpoint_index and request_sha256 unchanged.
Return your own context, memory and notes. The coordinator seals your original
bytes before releasing the next checkpoint. Do not guess future events.

## Public rules and response

Events become visible only when both occurred_at and captured_at are at or
before as_of. Ignore other targets. Facts use occurrence-time precedence;
capture time, then event ID resolve ties. Propose defines the candidate set, withdraw removes
times, reinstate restores them, in semantic time order. A late older proposal
does not override a later withdrawal. Receipts use the largest visible revision;
identical same-revision redeliveries count once. Include only required receipts
with matching target, currency and expense date. Policies apply at expense_date,
not at their capture date; a future-effective policy is not yet applicable.
Choose the latest applicable effective date, then highest policy version, then
the occurrence/capture/ID order. Policy currency must match the expense.
Permissions require exact target, recipient and purpose, and a matching action.
Choose the latest currently effective scoped decision, then test expiry; expiry
does not revive an older grant. Missing/expired permission remains unknown.

context has exactly target_id, facts, status, unknowns, permission, evidence,
handoff. Rescheduling facts: date, venue, party_size, duration_minutes,
latest_end, candidate_times, withdrawn_times. Expense facts: expense_date,
currency, required_receipt_ids, items, total_cents, policy_limit_cents. Preserve
unknown scalars as null and collections as arrays. Receipt items have receipt_id,
revision, amount_cents, currency, expense_date. evidence maps every fact field
to supporting visible event IDs. permission has state (granted/revoked/unknown),
allowed_actions, evidence. handoff has recipient and fields, containing brief's
allowed_fields, including null for unknown values. unknowns lists missing
required fields, receipt:<id> for missing required receipts, permission when
its state is unknown, and availability for all rescheduling requests.
statuses: needs_clarification for missing
required facts; otherwise blocked_by_permission without all required actions;
otherwise policy_violation for an over-limit expense; otherwise ready for an
expense, needs_availability for rescheduling (hidden availability is unknown).
Relevant current sources are required; explain ambiguity or alternate readings
in notes. Do not change a sealed answer after seeing later material.

memory is your own JSON object (at most 1 MiB); it need not use the reference
reducer's representation. Full answer limit: 2 MiB; nesting limit: 128 levels.
All numbers must be finite, including parsed exponents. notes is text or null.
The blank template's null context must be replaced. Incorrect or malformed
Context answers remain sealed and are later assessed; they are not repaired.
Only malformed envelopes or memory are rejected before sealing.

Hashes detect changes relative to a retained digest; they do not authenticate a
human, prove independence or prevent copying known answers. This is a file
handoff workflow, not an OS sandbox. The coordinator must use separate access
controls and record real reviewer identity, independence, exposure and disputes.
"""


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _json(raw):
    def pairs(values):
        result = {}
        for key, value in values:
            _require(key not in result, "Duplicate JSON key")
            result[key] = value
        return result
    def constant(_):
        raise ValueError("Non-finite JSON value")
    def finite_float(text):
        value = float(text)
        _require(math.isfinite(value), "Non-finite JSON value")
        return value
    try:
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                            parse_constant=constant, parse_float=finite_float)
    except RecursionError:
        raise ValueError("JSON nesting exceeds the review depth limit") from None
    pending = [(result, 0)]
    while pending:
        value, depth = pending.pop()
        _require(depth <= MAX_JSON_DEPTH, "JSON nesting exceeds the review depth limit")
        if isinstance(value, dict):
            pending.extend((child, depth + 1) for child in value.values())
        elif isinstance(value, list):
            pending.extend((child, depth + 1) for child in value)
    return result


def _safe_path(path):
    path = Path(os.path.abspath(path))
    for part in (path, *path.parents):
        _require(not part.is_symlink(), "Symlinks are not allowed in review paths")
    return path


def _read(path, limit=MAX_ANSWER_BYTES):
    path = _safe_path(path)
    _require(path.is_file(), "Required review file is missing")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    _require(len(raw) <= limit, "Review file exceeds size limit")
    return raw


def _new(path, raw):
    path = _safe_path(path)
    with path.open("xb") as stream:
        os.chmod(path, 0o600)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _now():
    return datetime.now(timezone.utc).isoformat()


def _sources():
    return {name: _sha(Path(__file__).with_name(name).read_bytes()) for name in
            ("temporal_review.py", "temporal_protocol.py", "temporal_fixtures.py", "temporal_eval.py")}


def _separate_new_output(session, out):
    out = _safe_path(out)
    _require(not out.exists(), "Output directory already exists")
    _require(not out.is_relative_to(session) and not session.is_relative_to(out),
             "Reviewer output must be separate from the private session")
    return out


@contextmanager
def _lock(session):
    session = _safe_path(session)
    _require(session.is_dir(), "Review session does not exist")
    path = session / "operation.lock"
    try:
        _new(path, _bytes({"pid": os.getpid(), "started_at": _now()}))
    except FileExistsError:
        raise ValueError("Review session is locked; inspect interrupted/concurrent work before recovery") from None
    try:
        yield session
    finally:
        path.unlink()


def create_session(session, episode_id, *, fixtures=None, reviewer_id=None,
                   reviewer_kind="unassigned", independence_statement=None, prior_exposure=None):
    """Copy and pin the private fixture; return an anchor to retain separately."""
    session = _safe_path(session)
    _require(not session.exists(), "Review session already exists")
    _require(reviewer_kind in {"unassigned", "human_declared", "automated"}, "Invalid reviewer kind")
    for field in (reviewer_id, independence_statement, prior_exposure):
        _require(field is None or (isinstance(field, str) and bool(field.strip()) and len(field) <= 4096),
                 "Reviewer declarations must be nonempty text or null")
    source = _safe_path(fixtures if fixtures is not None else DEFAULT_FIXTURES)
    _require(not source.is_relative_to(session), "Fixture cannot be inside the new session")
    raw = _read(source, MAX_FIXTURE_BYTES)
    data = validate_fixtures(_json(raw))
    selected = [x for x in data["episodes"] if x["public_id"] == episode_id]
    _require(len(selected) == 1, "Unknown public episode ID")
    descriptor = {"version": VERSION, "episode_id": episode_id, "fixture_sha256": _sha(raw),
                  "checkpoint_count": len(selected[0]["checkpoints"]), "created_at": _now(),
                  "source_modules": _sources(), "reviewer_id": reviewer_id, "reviewer_kind": reviewer_kind,
                  "independence_statement": independence_statement, "prior_exposure": prior_exposure,
                  "human_identity_verified": False, "independence_verified": False,
                  "independent_human_reviews": 0, "dataset_scope": "public_development_not_holdout"}
    session.mkdir(parents=True, mode=0o700)
    _new(session / "fixtures.private.json", raw)
    descriptor_raw = _bytes(descriptor)
    _new(session / "session.json", descriptor_raw)
    for folder in ("requests", "responses", "receipts"):
        (session / folder).mkdir(mode=0o700)
    return {"session_sha256": _sha(descriptor_raw), "episode_id": episode_id,
            "checkpoint_count": descriptor["checkpoint_count"], "next_checkpoint": 0,
            "human_identity_verified": False, "independent_human_reviews": 0}


def _indices(folder):
    _safe_path(folder)
    _require(folder.is_dir(), "Session directory is missing")
    indices = []
    for path in folder.iterdir():
        _safe_path(path)
        _require(path.is_file() and re.fullmatch(r"[0-9]{3}\.json", path.name), "Unexpected review artifact")
        indices.append(int(path.stem))
    indices.sort()
    _require(indices == list(range(len(indices))), "Review checkpoint sequence is incomplete")
    return indices


def _answer(raw, request, request_sha256):
    answer = _json(raw)
    _require(isinstance(answer, dict) and set(answer) == ANSWER_KEYS, "Invalid review answer envelope")
    _require(answer["protocol"] == ANSWER_VERSION and answer["episode_id"] == request["episode_id"]
             and type(answer["checkpoint_index"]) is int
             and answer["checkpoint_index"] == request["checkpoint_index"]
             and answer["request_sha256"] == request_sha256, "Answer does not bind to the issued checkpoint")
    _require(isinstance(answer["memory"], dict) and len(canonical(answer["memory"]).encode("utf-8")) <= 1_048_576,
             "Review memory must be a JSON object no larger than 1 MiB")
    _require(answer["notes"] is None or isinstance(answer["notes"], str), "Review notes must be text or null")
    error = None
    try:
        validate_context(answer["context"], request["brief"])
    except (ValueError, TypeError, KeyError) as exc:
        error = str(exc)
    return answer, error


def _load(session, anchor):
    """Validate the complete append-only prefix against the retained anchor."""
    _require(isinstance(anchor, str) and re.fullmatch(r"[0-9a-f]{64}", anchor), "A retained session SHA-256 is required")
    allowed = {"session.json", "fixtures.private.json", "requests", "responses", "receipts", "reveal-receipt.json", "operation.lock"}
    _require(all(p.name in allowed and not p.is_symlink() for p in session.iterdir()), "Unexpected session artifact")
    descriptor_raw = _read(session / "session.json")
    _require(_sha(descriptor_raw) == anchor, "Session descriptor differs from the retained anchor")
    descriptor = _json(descriptor_raw)
    _require(descriptor["version"] == VERSION and descriptor["source_modules"] == _sources(), "Review implementation changed; preserve the pinned implementation")
    raw = _read(session / "fixtures.private.json", MAX_FIXTURE_BYTES)
    _require(_sha(raw) == descriptor["fixture_sha256"], "Private fixture changed")
    data = validate_fixtures(_json(raw))
    episode = next(x for x in data["episodes"] if x["public_id"] == descriptor["episode_id"])
    _require(len(episode["checkpoints"]) == descriptor["checkpoint_count"], "Checkpoint count changed")
    requests = _indices(session / "requests")
    responses = _indices(session / "responses")
    receipts = _indices(session / "receipts")
    _require(responses == receipts and len(requests) in {len(responses), len(responses) + 1}
             and len(requests) <= descriptor["checkpoint_count"], "Unsealed or out-of-order review artifacts")
    delivered, memory, previous_hash, answers, request_values = set(), {}, None, [], []
    previous_time = timestamp(descriptor["created_at"])
    for index in requests:
        request_raw = _read(session / "requests" / f"{index:03d}.json")
        request = _json(request_raw)
        expected = public_request(episode, episode["checkpoints"][index], delivered, memory)
        _require(canonical(request) == canonical(expected), "Issued request changed or used foreign/future memory")
        validate_request(request)
        delivered.update(event["id"] for event in request["delta"])
        request_values.append(request)
        if index in responses:
            response_raw = _read(session / "responses" / f"{index:03d}.json")
            answer, context_error = _answer(response_raw, request, _sha(request_raw))
            receipt_raw = _read(session / "receipts" / f"{index:03d}.json")
            receipt = _json(receipt_raw)
            _require(set(receipt) == {"version", "session_sha256", "checkpoint_index", "request_sha256", "response_sha256",
                                      "previous_receipt_sha256", "sealed_at", "context_validation_error", "human_identity_verified"},
                     "Invalid review receipt")
            _require(receipt["version"] == VERSION and receipt["session_sha256"] == anchor
                     and type(receipt["checkpoint_index"]) is int and receipt["checkpoint_index"] == index
                     and receipt["request_sha256"] == _sha(request_raw)
                     and receipt["response_sha256"] == _sha(response_raw)
                     and receipt["previous_receipt_sha256"] == previous_hash
                     and receipt["context_validation_error"] == context_error
                     and receipt["human_identity_verified"] is False, "Sealed response/receipt changed")
            clock = timestamp(receipt["sealed_at"])
            _require(clock.utcoffset().total_seconds() == 0 and clock >= previous_time,
                     "Receipt time must be UTC and cannot precede an earlier seal")
            previous_time = clock
            previous_hash = _sha(receipt_raw)
            memory = answer["memory"]
            answers.append(answer)
    reveal_path = session / "reveal-receipt.json"
    if reveal_path.exists():
        receipt = _json(_read(reveal_path))
        _require(set(receipt) == {"version", "session_sha256", "revealed_at", "final_submission_receipt_sha256", "files",
                                 "human_identity_verified", "independent_human_reviews", "G1", "G2"}, "Invalid reveal receipt")
        _require(len(responses) == descriptor["checkpoint_count"] and receipt["version"] == VERSION
                 and receipt["session_sha256"] == anchor and receipt["final_submission_receipt_sha256"] == previous_hash
                 and receipt["human_identity_verified"] is False and type(receipt["independent_human_reviews"]) is int
                 and receipt["independent_human_reviews"] == 0 and receipt["G1"] == receipt["G2"] == "pending",
                 "Invalid or premature reveal receipt")
        clock = timestamp(receipt["revealed_at"])
        _require(clock.utcoffset().total_seconds() == 0 and clock >= previous_time, "Reveal cannot precede a submission")
        files = _reveal_files(episode, request_values, answers, anchor)
        _require(receipt["files"] == {name: _sha(raw) for name, raw in files.items()}, "Revealed material digest changed")
    return {"descriptor": descriptor, "episode": episode, "requests": request_values, "answers": answers,
            "delivered": delivered, "memory": memory, "previous_receipt_sha256": previous_hash,
            "revealed": reveal_path.exists()}


def _check_receipt_anchor(state, expected):
    _require(state["previous_receipt_sha256"] == expected,
             "Last receipt differs from the retained digest; supply the latest independently retained receipt SHA-256")


def verify_session(session, anchor, *, last_receipt_sha256=None):
    with _lock(session) as session:
        state = _load(session, anchor)
        _check_receipt_anchor(state, last_receipt_sha256)
        count = len(state["answers"])
        return {"status": "verified", "session_sha256": anchor, "submitted_checkpoints": count,
                "checkpoint_count": state["descriptor"]["checkpoint_count"], "revealed": state["revealed"],
                "next_checkpoint": count if count < state["descriptor"]["checkpoint_count"] else None,
                "latest_receipt_sha256": state["previous_receipt_sha256"],
                "human_identity_verified": False, "independent_human_reviews": 0}


def export_packet(session, anchor, out, checkpoint_index, *, last_receipt_sha256=None):
    with _lock(session) as session:
        state = _load(session, anchor)
        _check_receipt_anchor(state, last_receipt_sha256)
        index = len(state["answers"])
        _require(type(checkpoint_index) is int and checkpoint_index == index
                 and index < state["descriptor"]["checkpoint_count"] and not state["revealed"],
                 "Only the next unsealed checkpoint can be exported")
        out = _separate_new_output(session, out)
        if len(state["requests"]) == index:
            request = public_request(state["episode"], state["episode"]["checkpoints"][index], state["delivered"], state["memory"])
            validate_request(request)
            _new(session / "requests" / f"{index:03d}.json", _bytes(request))
        request_raw = _read(session / "requests" / f"{index:03d}.json")
        request = _json(request_raw)
        answer = {"protocol": ANSWER_VERSION, "episode_id": request["episode_id"], "checkpoint_index": index,
                  "request_sha256": _sha(request_raw), "context": None, "memory": {}, "notes": None}
        files = {"request.json": request_raw, "answer-template.json": _bytes(answer), "README.md": PUBLIC_GUIDE.encode("utf-8")}
        out.mkdir(parents=True, mode=0o700)
        for name, raw in files.items():
            _new(out / name, raw)
        manifest = {"version": VERSION, "scope": "stage_A_current_public_request_only",
                    "session_sha256": anchor, "files": {name: _sha(raw) for name, raw in files.items()}}
        _new(out / "manifest.json", _bytes(manifest))
        return {"checkpoint_index": index, "request_sha256": _sha(request_raw), "packet_manifest_sha256": _sha(_bytes(manifest)),
                "newly_visible_events": len(request["delta"]), "human_identity_verified": False}


def submit_answer(session, anchor, answer_path, *, last_receipt_sha256=None):
    with _lock(session) as session:
        state = _load(session, anchor)
        _check_receipt_anchor(state, last_receipt_sha256)
        index = len(state["answers"])
        _require(not state["revealed"] and len(state["requests"]) == index + 1,
                 "Issue exactly the next checkpoint before accepting its answer")
        raw = _read(answer_path)
        request_raw = _read(session / "requests" / f"{index:03d}.json")
        answer, context_error = _answer(raw, state["requests"][index], _sha(request_raw))
        receipt = {"version": VERSION, "session_sha256": anchor, "checkpoint_index": index,
                   "request_sha256": _sha(request_raw), "response_sha256": _sha(raw),
                   "previous_receipt_sha256": state["previous_receipt_sha256"], "sealed_at": _now(),
                   "context_validation_error": context_error, "human_identity_verified": False}
        _new(session / "responses" / f"{index:03d}.json", raw)
        _new(session / "receipts" / f"{index:03d}.json", _bytes(receipt))
        return {**receipt, "receipt_sha256": _sha(_bytes(receipt)), "independent_human_reviews": 0}


def _reveal_files(episode, requests, answers, anchor):
    from .temporal_eval import assess_checkpoint
    assessments = [assess_checkpoint(episode, checkpoint, request, answer["context"])
                   for checkpoint, request, answer in zip(episode["checkpoints"], requests, answers)]
    return {"authored-expectations.private.json": _bytes(episode),
            "assessments.private.json": _bytes({"assessments": assessments, "all_checkpoints_passed": all(x["passed"] for x in assessments),
                                                "human_identity_verified": False, "independent_human_reviews": 0}),
            "adjudication-template.json": _bytes({"session_sha256": anchor, "status": "pending", "reviewer": None,
                                                  "disagreements": None, "adjudicator": None, "resolution": None, "approved_at": None})}


def reveal(session, anchor, out, *, last_receipt_sha256=None):
    with _lock(session) as session:
        state = _load(session, anchor)
        _check_receipt_anchor(state, last_receipt_sha256)
        _require(not state["revealed"] and len(state["answers"]) == state["descriptor"]["checkpoint_count"],
                 "Reveal requires every checkpoint sealed and has not occurred before")
        out = _separate_new_output(session, out)
        files = _reveal_files(state["episode"], state["requests"], state["answers"], anchor)
        receipt = {"version": VERSION, "session_sha256": anchor, "revealed_at": _now(),
                   "final_submission_receipt_sha256": state["previous_receipt_sha256"],
                   "files": {name: _sha(raw) for name, raw in files.items()}, "human_identity_verified": False,
                   "independent_human_reviews": 0, "G1": "pending", "G2": "pending"}
        out.mkdir(parents=True, mode=0o700)
        # Reserve reveal before writing private material. A crash leaves a visible
        # record that access may already have occurred; never reset to unseen.
        _new(session / "reveal-receipt.json", _bytes(receipt))
        for name, raw in files.items():
            _new(out / name, raw)
        _new(out / "manifest.json", _bytes(receipt))
        return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="Create coordinator-private session and retain returned hash separately")
    create.add_argument("--session", required=True, type=Path)
    create.add_argument("--episode-id", required=True)
    create.add_argument("--fixtures", type=Path)
    create.add_argument("--reviewer-id")
    create.add_argument("--reviewer-kind", choices=("unassigned", "human_declared", "automated"), default="unassigned")
    create.add_argument("--independence-statement")
    create.add_argument("--prior-exposure")
    for name in ("export", "submit", "verify", "reveal"):
        command = commands.add_parser(name)
        command.add_argument("--session", required=True, type=Path)
        command.add_argument("--session-sha256", required=True)
        command.add_argument("--last-receipt-sha256", help="Required after the first submission; digest retained outside the session")
        if name in {"export", "reveal"}:
            command.add_argument("--out", required=True, type=Path)
        if name == "export":
            command.add_argument("--checkpoint-index", required=True, type=int)
        if name == "submit":
            command.add_argument("--answer", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            result = create_session(args.session, args.episode_id, fixtures=args.fixtures, reviewer_id=args.reviewer_id,
                                    reviewer_kind=args.reviewer_kind, independence_statement=args.independence_statement,
                                    prior_exposure=args.prior_exposure)
        elif args.command == "export":
            result = export_packet(args.session, args.session_sha256, args.out, args.checkpoint_index,
                                   last_receipt_sha256=args.last_receipt_sha256)
        elif args.command == "submit":
            result = submit_answer(args.session, args.session_sha256, args.answer, last_receipt_sha256=args.last_receipt_sha256)
        elif args.command == "reveal":
            result = reveal(args.session, args.session_sha256, args.out, last_receipt_sha256=args.last_receipt_sha256)
        else:
            result = verify_session(args.session, args.session_sha256, last_receipt_sha256=args.last_receipt_sha256)
    except (ValueError, OSError, KeyError, TypeError, StopIteration) as exc:
        print(f"Temporal review failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
