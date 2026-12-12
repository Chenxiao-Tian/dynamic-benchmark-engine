"""Evaluator-owned, independently authored frozen temporal fixtures.

Candidates must not import this module. The runner projects only the public
brief and currently visible event delta; author labels and expected outputs
remain with the evaluator. These published examples are not a held-out set.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re

from .temporal_protocol import (CHECK_IDS, CORE_CHECKS, FIXTURE_VERSION, PROTOCOL_VERSION,
                                SCORE_PROFILE, timestamp, validate_brief, validate_context,
                                validate_event, validate_permission_consistency, visible)

DEFAULT_FIXTURES = Path(__file__).with_name("data") / "temporal_context_v0.1.json"


def validate_fixtures(data):
    if not isinstance(data, dict) or set(data) != {"fixture_version", "protocol", "score_profile", "authorship", "episodes"}:
        raise ValueError("Invalid temporal fixture envelope")
    if (data["fixture_version"], data["protocol"], data["score_profile"]) != (FIXTURE_VERSION, PROTOCOL_VERSION, SCORE_PROFILE):
        raise ValueError("Unsupported temporal fixture version/profile")
    if data["authorship"] != "independently_authored_public_simulation_not_holdout":
        raise ValueError("Unknown fixture provenance")
    if not isinstance(data["episodes"], list) or not data["episodes"]:
        raise ValueError("Empty temporal dataset")
    episode_ids = set()
    for episode in data["episodes"]:
        if not isinstance(episode, dict) or set(episode) != {"public_id", "author_case_id", "label", "brief", "events", "checkpoints"}:
            raise ValueError("Invalid temporal episode")
        if not isinstance(episode["public_id"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", episode["public_id"]):
            raise ValueError("Public episode ID must be a path-safe opaque identifier")
        if any(not isinstance(episode[field], str) or not episode[field] for field in ("author_case_id", "label")):
            raise ValueError("Missing authored case ID/label")
        if episode["public_id"] in episode_ids:
            raise ValueError("Duplicate episode ID")
        episode_ids.add(episode["public_id"])
        validate_brief(episode["brief"])
        if not isinstance(episode["events"], list) or not episode["events"]:
            raise ValueError("Episode must have public source events")
        source_ids, revisions = set(), {}
        for event in episode["events"]:
            validate_event(event)
            if event["id"] in source_ids:
                raise ValueError("Duplicate immutable event ID")
            source_ids.add(event["id"])
            if event["kind"] == "receipt":
                key = (event["target_id"], event["payload"]["receipt_id"], event["payload"]["revision"])
                if key in revisions and revisions[key] != event["payload"]:
                    raise ValueError("Conflicting same-revision receipts are outside this profile")
                revisions[key] = deepcopy(event["payload"])
        validate_permission_consistency(episode["events"])
        checkpoints = episode["checkpoints"]
        if not isinstance(checkpoints, list) or not 2 <= len(checkpoints) <= 4:
            raise ValueError("Temporal episodes require 2 to 4 checkpoints")
        prior_clock, previous_expected = None, None
        for index, checkpoint in enumerate(checkpoints):
            if not isinstance(checkpoint, dict) or set(checkpoint) != {"index", "as_of", "expected", "applicable_checks", "stable_fields", "focus_fields"}:
                raise ValueError("Invalid checkpoint")
            clock = timestamp(checkpoint["as_of"])
            if type(checkpoint["index"]) is not int or checkpoint["index"] != index or (prior_clock is not None and clock <= prior_clock):
                raise ValueError("Checkpoints require contiguous indices and increasing clocks")
            prior_clock = clock
            expected = checkpoint["expected"]
            validate_context(expected, episode["brief"])
            checks = checkpoint["applicable_checks"]
            if not isinstance(checks, list) or len(checks) != len(set(checks)) or not CORE_CHECKS <= set(checks) <= set(CHECK_IDS):
                raise ValueError("Checkpoint must include all mandatory critical checks")
            for key in ("stable_fields", "focus_fields"):
                fields = checkpoint[key]
                if not isinstance(fields, list) or len(fields) != len(set(fields)) or not set(fields) <= set(expected["facts"]):
                    raise ValueError("Unknown checkpoint field selector")
            if "TC04" in checks:
                if previous_expected is None or not checkpoint["stable_fields"]:
                    raise ValueError("Stability check requires an earlier expected state")
                if any(expected["facts"][field] != previous_expected["facts"][field] for field in checkpoint["stable_fields"]):
                    raise ValueError("Authored stable field actually changed")
            if {"TC05", "TC06"} & set(checks) and not checkpoint["focus_fields"]:
                raise ValueError("Temporal/idempotence check requires focus fields")
            if "TC06" in checks and (previous_expected is None or any(expected["facts"][field] != previous_expected["facts"][field] for field in checkpoint["focus_fields"])):
                raise ValueError("Idempotence check requires an unchanged authored value")
            available_ids = {event["id"] for event in episode["events"] if visible(event, checkpoint["as_of"])}
            expected_ids = {source for refs in expected["evidence"].values() for source in refs} | set(expected["permission"]["evidence"])
            if not expected_ids <= available_ids:
                raise ValueError("Authored expected evidence is unavailable at its checkpoint")
            previous_expected = expected
    return data


def load_fixtures(path=None):
    source = Path(path) if path is not None else DEFAULT_FIXTURES
    return validate_fixtures(json.loads(source.read_text(encoding="utf-8")))


def public_request(episode, checkpoint, delivered_ids, memory):
    """A strict projection: neither expected values nor future events are returned."""
    delta = [deepcopy(event) for event in episode["events"]
             if event["id"] not in delivered_ids and visible(event, checkpoint["as_of"])]
    return {"protocol": PROTOCOL_VERSION, "episode_id": episode["public_id"],
            "checkpoint_index": checkpoint["index"], "as_of": checkpoint["as_of"],
            "brief": deepcopy(episode["brief"]), "delta": delta, "memory": deepcopy(memory)}
