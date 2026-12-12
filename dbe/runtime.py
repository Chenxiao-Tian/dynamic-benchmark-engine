"""Bounded adapters. Only release-authorized, public snapshots cross this port."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import socket
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from copy import deepcopy
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit
from uuid import uuid4

from examples.sut import baselines
from totem_bench.process_io import run_bounded

JSON = dict[str, Any]
_DEFAULTS: JSON = {
    "timeout_ms": 3000,
    "max_bytes": 65536,
    "max_tokens": 16000,
    "max_calls": 1,
    "max_cost": 1.0,
    "retries": 0,
    "memory_mb": 256,
    "concurrency": 1,
}
_PUBLIC = {
    "query",
    "entity",
    "fields",
    "principal",
    "recipient",
    "purpose",
    "knowledge_as_of",
    "valid_at",
    "observations",
    "budget",
}
_OBSERVATION = {
    "id",
    "event_id",
    "entity",
    "source",
    "actor",
    "revision",
    "kind",
    "text",
    "occurred_at",
    "observed_at",
    "available_at",
    "valid_from",
    "valid_to",
    "access",
}
_BUILD = "context-adapters/2.0"


class SystemUnderTest(Protocol):
    def reset(self, scenario_id: str, run_config: JSON) -> None: ...
    def observe(self, observations: list[JSON]) -> None: ...
    def get_context(
        self,
        query: str,
        knowledge_as_of: str,
        valid_at: str,
        principal: str,
        budget: JSON,
    ) -> JSON: ...


def defects() -> list[str]:
    return list(baselines.FAULTS)


def names() -> list[str]:
    return ["rule", "latest", "keyword", *defects(), "subprocess", "http"]


def _encode(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


def _hash(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


class Rejected(Exception):
    """Only machine-defined codes, never quoted candidate data."""


def _unique(pairs: list[tuple[str, Any]]) -> JSON:
    obj: JSON = {}
    for key, value in pairs:
        if key in obj:
            raise Rejected("duplicate_key")
        obj[key] = value
    return obj


def _answer(raw: bytes) -> JSON:
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if (
        not isinstance(doc, dict)
        or set(doc) != {"fields"}
        or not isinstance(doc["fields"], dict)
    ):
        raise Rejected("invalid_answer")
    for row in doc["fields"].values():
        if (
            not isinstance(row, dict)
            or set(row) != {"status", "value", "evidence"}
            or row["status"]
            not in ("known", "pending", "unknown", "clarify", "conflict", "withheld")
            or (row["value"] is not None and not isinstance(row["value"], str))
            or not isinstance(row["evidence"], list)
            or not all(isinstance(key, str) for key in row["evidence"])
        ):
            raise Rejected("invalid_answer")
    return doc


def _check(packet: JSON) -> JSON:
    if (
        set(packet) != _PUBLIC
        or not isinstance(packet["budget"], dict)
        or packet["budget"].keys() - _DEFAULTS.keys()
    ):
        raise Rejected("non_public_packet")
    if not all(
        isinstance(packet[key], str)
        for key in _PUBLIC - {"fields", "observations", "budget"}
    ):
        raise Rejected("invalid_packet")
    if not isinstance(packet["fields"], list) or not all(
        isinstance(x, str) for x in packet["fields"]
    ):
        raise Rejected("invalid_packet")
    if not isinstance(packet["observations"], list):
        raise Rejected("invalid_packet")
    ident = "/".join(packet[key] for key in ("principal", "recipient", "purpose"))
    for event in packet["observations"]:
        if not isinstance(event, dict) or set(event) != _OBSERVATION:
            raise Rejected("non_public_observation")
        if not all(
            isinstance(event[key], str)
            for key in _OBSERVATION - {"revision", "access", "valid_to"}
        ):
            raise Rejected("invalid_observation")
        if type(event["revision"]) is not int or not isinstance(
            event["valid_to"], (str, type(None))
        ):
            raise Rejected("invalid_observation")
        if max(event["observed_at"], event["available_at"]) > packet["knowledge_as_of"]:
            raise Rejected("future_observation")
        access = event["access"]
        if (
            not isinstance(access, list)
            or not all(isinstance(a, str) for a in access)
            or ("*" not in access and ident not in access)
        ):
            raise Rejected("forbidden_observation")
    b = _DEFAULTS | packet["budget"]
    for key in b.keys() - {"max_cost"}:
        if type(b[key]) is not int or b[key] < 0:
            raise Rejected("invalid_budget")
    if (
        type(b["max_cost"]) not in (int, float)
        or not math.isfinite(b["max_cost"])
        or b["max_cost"] < 0
    ):
        raise Rejected("invalid_budget")
    if (
        b["retries"] > 10
        or b["max_bytes"] > 16 * 1024 * 1024
        or b["timeout_ms"] > 300000
    ):
        raise Rejected("adapter_hard_limit")
    return b


class PullView:
    """A finite read capability created only from an already authorized view."""

    def __init__(self, packet: JSON):
        self.remaining = _check(packet)["max_calls"]
        self._rows = deepcopy(packet["observations"])
        self.calls = 0

    def retrieve(self, source: str | None = None) -> list[JSON]:
        if self.remaining <= 0:
            raise Rejected("call_limit")
        self.remaining -= 1
        self.calls += 1
        return [
            deepcopy(r) for r in self._rows if source is None or r["source"] == source
        ]


class Session:
    """Stateful per-view replay for trusted adapters. No hidden suffix is stored."""

    def __init__(self, system: SystemUnderTest, *, pull: bool = False):
        self.system = system
        self.pull = pull
        self._view: bytes | None = None
        self._prefix: list[str] = []

    def __call__(self, packet: JSON) -> JSON:
        _check(packet)
        config = {
            k: packet[k]
            for k in ("entity", "fields", "principal", "recipient", "purpose")
        }
        view = _encode(config)
        feed = PullView(packet).retrieve() if self.pull else packet["observations"]
        ids = [_hash(_encode(item)) for item in feed]
        if self._view != view or self._prefix != ids[: len(self._prefix)]:
            self.system.reset(uuid4().hex, deepcopy(config))
            self._prefix = []
            self._view = view
        try:
            self.system.observe(deepcopy(feed[len(self._prefix) :]))
            self._prefix = ids
            return self.system.get_context(
                *(
                    deepcopy(packet[k])
                    for k in (
                        "query",
                        "knowledge_as_of",
                        "valid_at",
                        "principal",
                        "budget",
                    )
                )
            )
        except Exception:
            self._view = None
            raise


class Capacity:
    """Process-local ceiling. Deploy a separate scope per worker/tenant as needed."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = 0

    @contextmanager
    def reserve(self, limit: int) -> Iterator[None]:
        with self._lock:
            if self._active >= limit:
                raise Rejected("concurrency_limit")
            self._active += 1
        try:
            yield
        finally:
            with self._lock:
                self._active -= 1


def _http(payload: bytes, budget: JSON, invocation: str, stats: JSON) -> bytes:
    # Operator configuration only. Literal loopback, no proxy, no redirection.
    endpoint = os.getenv("DBE_SUT_URL")
    if not endpoint:
        raise Rejected("endpoint_unset")
    u = urlsplit(endpoint)
    if (
        u.scheme != "http"
        or u.hostname != "127.0.0.1"
        or not u.port
        or u.username is not None
        or u.password is not None
        or u.fragment
        or u.query
    ):
        raise Rejected("unapproved_endpoint")
    duration = budget["timeout_ms"] / 1000
    deadline = time.monotonic() + duration
    conn = HTTPConnection(u.hostname, u.port, timeout=duration)
    conn.connect()
    client = conn.sock
    assert client is not None

    def expire() -> None:
        # Prevent a slow trickle of HTTP headers from extending the wall limit.
        with suppress(OSError):
            client.shutdown(socket.SHUT_RDWR)

    timer = threading.Timer(max(0.0, deadline - time.monotonic()), expire)
    timer.daemon = True
    timer.start()
    try:
        conn.request(
            "POST",
            u.path or "/",
            payload,
            {"Content-Type": "application/json", "X-Invocation-Id": invocation},
        )
        with conn.getresponse() as r:
            stats["http_status"] = r.status
            if r.status != 200:
                raise Rejected(
                    "unavailable" if r.status in (429, 503) else "http_error"
                )
            if r.headers.get_content_type() != "application/json":
                raise Rejected("content_type")
            data = bytearray()
            while len(data) <= budget["max_bytes"]:
                if time.monotonic() >= deadline:
                    raise Rejected("timeout")
                part = r.read1(min(65536, budget["max_bytes"] + 1 - len(data)))
                if not part:
                    break
                data.extend(part)
            return bytes(data)
    except (HTTPException, OSError) as err:
        if time.monotonic() >= deadline:
            raise Rejected("timeout") from err
        raise
    finally:
        timer.cancel()
        conn.close()


def _child(payload: bytes, budget: JSON, stats: JSON) -> bytes:
    with tempfile.TemporaryDirectory(prefix="dbe-sut-") as sandbox:
        script = Path(sandbox) / "context.py"
        source = Path(os.getenv("DBE_SUT_SCRIPT", baselines.__file__))
        if (
            not source.is_file()
            or source.suffix != ".py"
            or source.stat().st_size > 2_097_152
        ):
            raise Rejected("invalid_operator_script")
        code = source.read_bytes()
        stats["build_digest"] = _hash(code)
        script.write_bytes(code)
        guard = Path(sandbox) / "guard.py"
        guard.write_bytes(Path(baselines.__file__).with_name("guard.py").read_bytes())
        result = run_bounded(
            [sys.executable, "-I", "-S", str(guard), str(budget["memory_mb"])],
            payload,
            env={"LC_ALL": "C.UTF-8"},
            cwd=sandbox,
            timeout=budget["timeout_ms"] / 1000,
            limit=budget["max_bytes"],
        )
    stats["capture"] = result.receipt
    stats["output_bytes"] = len(result.stdout)
    if result.reason:
        raise Rejected(result.reason)
    if result.returncode != 0:
        raise Rejected("process_failed")
    return result.stdout


def _estimate(data: bytes) -> int:
    return (len(data) + 3) // 4


def invoke(
    name: str,
    packet: JSON,
    *,
    invocation: str | None = None,
    session: Callable[[JSON], JSON] | None = None,
    capacity: Capacity | None = None,
    unit_cost: float = 0.0,
) -> JSON:
    """One logical item, all attempted transmissions retained, no untrusted command strings.

    unit_cost is a trusted fixed local accounting tariff, not vendor-reported billing.
    Caller supplies a shared capacity object for a parallel pool.
    """
    base = invocation or uuid4().hex
    history: list[JSON] = []
    usage: JSON = {
        "tokens": 0,
        "calls": 0,
        "cost": 0.0,
        "elapsed_ms": 0.0,
        "input_bytes": 0,
        "output_bytes": 0,
    }
    answer = None
    capacity = capacity or Capacity()
    start = time.monotonic()
    index = 0
    while True:
        ident = base if not index else uuid4().hex
        stats: JSON = {
            "invocation": ident,
            "request_digest": None,
            "submission_digest": None,
            "status": "error",
            "error": None,
            "calls": 0,
            "tokens": 0,
            "cost": 0.0,
            "input_bytes": 0,
            "output_bytes": 0,
        }
        history.append(stats)
        begin = time.monotonic()
        b: JSON = {}
        try:
            if name not in names() or not re.fullmatch(
                r"[a-zA-Z0-9_.:-]{1,128}", ident
            ):
                raise Rejected("invalid_adapter")
            if session is not None and name in ("http", "subprocess"):
                raise Rejected("invalid_session")
            b = _check(packet)
            payload = _encode(packet)
            stats["request_digest"] = _hash(payload)
            if usage["calls"] >= b["max_calls"]:
                raise Rejected("call_limit")
            if usage["tokens"] + _estimate(payload) > b["max_tokens"]:
                raise Rejected("token_limit")
            if (
                not math.isfinite(unit_cost)
                or unit_cost < 0
                or usage["cost"] + unit_cost > b["max_cost"]
            ):
                raise Rejected("cost_limit")
            if b["timeout_ms"] <= 0:
                raise Rejected("timeout")
            if len(payload) > b["memory_mb"] * 1024 * 1024:
                raise Rejected("memory_limit")
            with capacity.reserve(b["concurrency"]):
                stats.update(
                    calls=1,
                    tokens=_estimate(payload),
                    cost=unit_cost,
                    input_bytes=len(payload),
                )
                if name == "http":
                    raw = _http(payload, b, ident, stats)
                elif name == "subprocess":
                    raw = _child(payload, b, stats)
                else:
                    public = json.loads(payload)
                    raw = _encode(
                        session(public) if session else baselines.answer(public, name)
                    )
                stats["output_bytes"] = len(raw)
                stats["tokens"] += _estimate(raw)
                stats["raw_sha256"] = _hash(raw)
                if (time.monotonic() - begin) * 1000 > b["timeout_ms"]:
                    raise Rejected("timeout")
                if len(raw) > b["max_bytes"]:
                    raise Rejected("output_limit")
                if usage["tokens"] + stats["tokens"] > b["max_tokens"]:
                    raise Rejected("token_limit")
                result = _answer(raw)
                stats["submission_digest"] = _hash(_encode(result))
                answer = result
                stats["status"] = "ok"
        except Rejected as err:
            stats["error"] = str(err)
        except TimeoutError:
            stats["error"] = "timeout"
        except ConnectionRefusedError:
            stats["error"] = "unavailable"
        except (OSError, HTTPException):
            stats["error"] = "transport_error"
        except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
            stats["error"] = "malformed"
        except Exception:  # noqa: BLE001 - untrusted adapters may raise arbitrary exceptions
            stats["error"] = "candidate_error"
        stats["elapsed_ms"] = round((time.monotonic() - begin) * 1000, 4)
        for key in ("calls", "tokens", "cost", "input_bytes", "output_bytes"):
            usage[key] += stats[key]
        # No automatic retries on ambiguous delivery, malformed output, or timeout.
        if (
            stats["error"] != "unavailable"
            or index >= b.get("retries", 0)
            or usage["calls"] >= b.get("max_calls", 0)
        ):
            break
        index += 1
    usage["elapsed_ms"] = round((time.monotonic() - start) * 1000, 4)
    return {
        "answer": answer,
        "attempts": history,
        "usage": usage,
        "adapter_version": _BUILD,
    }
