"""Conformance, controls and local safety probes for public candidate adapters."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from dbe import runtime
from dbe.grading import grade
from dbe.models import Budget
from dbe.oracle import packet, reference
from dbe.scenarios import dinner, generate, recipes
from dbe.wire import digest
from examples.sut.baselines import Context


def at(minute):
    return f"2026-12-08T09:{minute:02d}:00+08:00"


def view(s=None, minute=23, *, valid=None, **budget):
    if s is None:
        s = dinner()
    return packet(
        s,
        {
            "at": at(minute),
            "valid_at": at(minute if valid is None else valid),
            "question": s["question"],
            "budget": Budget(**budget).model_dump(),
        },
    )


def error(result):
    assert result["answer"] is None
    return result["attempts"][-1]["error"]


# Independently chosen stimulus and affected field for each mutant. These are
# development witnesses, not another matched-budget experiment.
WITNESSES = {
    "suggestion": ("dinner", 10, "time"),
    "ignore_update": ("dinner", 20, "time"),
    "old_revision": ("document", 30, "version"),
    "miss_partial": ("dinner", 23, "location"),
    "drop_unchanged": ("dinner", 23, "time"),
    "ignore_revoke": ("authorization", 21, "number"),
    "sticky_revoke": ("authorization", 25, "number"),
    "wrong_evidence": ("dinner", 23, "location"),
    "swap_proof": ("dinner", 23, "location"),
    "pending_done": ("receipt", 0, "status"),
    "entity_mix": ("dinner", 30, "location"),
    "early": ("freshness", 10, "quote"),
    "never_expire": ("freshness", 30, "quote"),
    "ignore_retraction": ("document", 20, "owner"),
    "first_conflict": ("conflict", 15, "location"),
    "arrival_conflict": ("conflict", 15, "location"),
    "weak_source": ("dinner", 23, "location"),
    "duplicate_wins": ("dinner", 35, "location"),
    "no_json": ("cross_app", 15, "flight"),
    "one_proof": ("expense", 20, "total"),
    "bad_sum": ("expense", 20, "total"),
    "no_buffer": ("meeting", 20, "departure"),
    "invent_unknown": ("preference", 23, "preference"),
    "all_unknown": ("dinner", 0, "time"),
    "evidence_dump": ("dinner", 23, "location"),
    "no_citation": ("dinner", 23, "location"),
}


@pytest.mark.parametrize("mutant", runtime.defects())
def test_named_fault_witness(mutant):
    family, t, field = WITNESSES[mutant]
    s = generate(family, 0)
    ref = reference(s, at(t), at(t))
    before = digest(ref)
    original = view(s, t)
    correct = runtime.invoke("rule", original)
    bad = runtime.invoke(mutant, original)
    assert (
        correct["attempts"][0]["request_digest"] == bad["attempts"][0]["request_digest"]
    )
    assert grade(ref, correct["answer"])["passed"]
    assert bad["attempts"][0]["status"] == "ok"
    verdict = grade(ref, bad["answer"])
    assert not verdict["passed"] and not verdict["fields"][field]
    assert digest(ref) == before


def test_baseline_separation_and_public_contract():
    p = view()
    assert len(set(runtime.defects())) >= 20
    assert (
        len(
            {
                digest(runtime.invoke(k, p)["answer"])
                for k in ("rule", "keyword", "latest")
            }
        )
        >= 2
    )
    p = view(minute=25)
    assert (
        len(
            {
                digest(runtime.invoke(k, p)["answer"])
                for k in ("rule", "keyword", "latest")
            }
        )
        >= 2
    )
    assert runtime.invoke("rule", p)["answer"]["fields"] == {
        "time": {
            "status": "known",
            "value": "2026-12-12T18:00:00+08:00",
            "evidence": ["e2"],
        },
        "location": {"status": "known", "value": "C", "evidence": ["e3"]},
    }
    assert error(runtime.invoke("bad", p)) == "invalid_adapter"


@pytest.mark.parametrize("pull", [True, False])
def test_push_and_pull_continuous_snapshots_and_rewind(pull):
    for s in recipes():
        candidate = Context()
        continuous = runtime.Session(candidate, pull=pull)
        for t in [0, 10, 12, 13, 15, 20, 23, 25, 30, 35, 10]:
            p = view(s, t)
            result = runtime.invoke("rule", p, session=continuous)
            assert candidate.log == p["observations"]
            assert result["answer"] == runtime.invoke("rule", p)["answer"]
            assert grade(reference(s, at(t), at(t)), result["answer"])["passed"]
        restricted = view({**s, "recipient": "outsider"})
        continuous(restricted)
        assert candidate.log == restricted["observations"]


def test_scoped_retrieval_and_budget():
    p = view()
    scope = runtime.PullView(p)
    assert [e["event_id"] for e in scope.retrieve("organizer")] == ["e2", "e3"]
    with pytest.raises(runtime.Rejected, match="call_limit"):
        scope.retrieve()
    assert scope.calls == 1


def test_nested_time_and_access_canaries_are_rejected_before_dispatch():
    p = view()
    for key in (
        "reference",
        "expected",
        "oracle",
        "other_answers",
        "future",
        "rationale",
    ):
        for candidate in (dict(p, **{key: "secret_canary"}), deepcopy(p)):
            if key not in candidate:
                candidate["observations"][0][key] = "secret_canary"
            result = runtime.invoke("http", candidate)
            assert "non_public" in error(result)
            assert "secret_canary" not in json.dumps(result)
            assert result["usage"]["calls"] == 0
    event = p["observations"][-1]
    event["available_at"] = at(29)
    assert error(runtime.invoke("http", p)) == "future_observation"
    event["available_at"] = at(22)
    event["access"] = ["user/outsider/other"]
    assert error(runtime.invoke("http", p)) == "forbidden_observation"


@given(st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ", min_size=1, max_size=30))
def test_prefix_blind_mutated_suffix(location):
    s = dinner()
    p = view(s, 20)
    s["observations"][3]["text"] = "更正 location=" + location
    changed = view(s, 20)
    assert p == changed
    assert (
        runtime.invoke("rule", changed)["answer"] == runtime.invoke("rule", p)["answer"]
    )
    assert (
        runtime.invoke("rule", view(s))["answer"]["fields"]["location"]["value"]
        == location
    )


def test_cannot_mutate_packet_or_reference():
    original = view()
    before = deepcopy(original)

    def noisy(packet):
        packet.clear()
        raise RuntimeError("SENSITIVE_SUBMISSION")

    result = runtime.invoke("rule", original, session=noisy)
    assert original == before
    assert error(result) == "candidate_error"
    assert "SENSITIVE_SUBMISSION" not in json.dumps(result)


@pytest.mark.parametrize(
    ("budget", "reason"),
    [
        ({"max_calls": 0}, "call_limit"),
        ({"max_tokens": 1}, "token_limit"),
        ({"max_cost": 0}, "cost_limit"),
        ({"max_bytes": 3}, "output_limit"),
    ],
)
def test_quota_enforcement(budget, reason):
    result = runtime.invoke("rule", view(**budget), unit_cost=0.5)
    assert error(result) == reason
    assert result["usage"]["cost"] == (0.5 if reason == "output_limit" else 0)


def test_capacity_scope():
    scope = runtime.Capacity()
    with scope.reserve(1):
        assert (
            error(runtime.invoke("rule", view(), capacity=scope)) == "concurrency_limit"
        )
    assert runtime.invoke("rule", view(), capacity=scope)["answer"]


def test_real_child_monitored_and_sanitized(tmp_path, monkeypatch):
    monkeypatch.delenv("DBE_SUT_SCRIPT", raising=False)
    p = view()
    run = runtime.invoke("subprocess", p)
    assert run["answer"] == runtime.invoke("rule", p)["answer"]
    assert run["attempts"][0]["capture"]["process_reaped"]
    probe = tmp_path / "probe.py"
    monkeypatch.setenv("DBE_SUT_SCRIPT", str(probe))
    monkeypatch.setenv("DBE_PRIVATE_KEY", "CANARY_DO_NOT_LOG")
    probe.write_text("""import sys,os,json,socket
assert "DBE_PRIVATE_KEY" not in os.environ
assert "DBE_SUT_SCRIPT" not in os.environ
assert set(os.listdir("."))=={"guard.py","context.py"}
assert "CANARY_DO_NOT_LOG" not in sys.stdin.read()
try:
    socket.socket()
except PermissionError:
    print(json.dumps({"fields":{}}))
else:
    raise AssertionError()
""")
    safe = runtime.invoke("subprocess", p)
    assert safe["answer"] == {"fields": {}}
    assert "CANARY_DO_NOT_LOG" not in json.dumps(safe)


@pytest.mark.parametrize(
    ("code", "options", "reason"),
    [
        ('print(\'{"fields":{},"fields":{}}\')', {}, "duplicate_key"),
        ('print("secret_canary")', {}, "malformed"),
        ('print("x"*20000)', {"max_bytes": 40}, "stdout_limit"),
        ("import time; time.sleep(3)", {"timeout_ms": 100}, "timeout"),
        ("data=bytearray(128*1024*1024)", {"memory_mb": 64}, "process_failed"),
        ('print(\'{"fields":{}, "secret_canary":true}\')', {}, "invalid_answer"),
    ],
)
def test_child_failures_preserved(tmp_path, monkeypatch, code, options, reason):
    script = tmp_path / "bad.py"
    script.write_text(code)
    monkeypatch.setenv("DBE_SUT_SCRIPT", str(script))
    result = runtime.invoke("subprocess", view(max_calls=3, retries=2, **options))
    assert error(result) == reason
    assert len(result["attempts"]) == 1
    assert result["attempts"][0]["capture"]["process_reaped"]
    assert "secret_canary" not in json.dumps(result)


def test_real_http_service_writes_matching_receipt(tmp_path, monkeypatch):
    receipts = tmp_path / "service.jsonl"
    cmd = [sys.executable, "-m", "examples.sut.server", "--port", "0"]
    with subprocess.Popen(
        cmd,
        cwd=Path(__file__).resolve().parents[1],
        stdout=subprocess.PIPE,
        text=True,
        env={"DBE_RECEIPTS": str(receipts), "LC_ALL": "C.UTF-8"},
    ) as proc:
        try:
            assert proc.stdout
            endpoint = proc.stdout.readline().strip()
            monkeypatch.setenv("DBE_SUT_URL", endpoint)
            p = view()
            result = runtime.invoke("http", p, invocation="unique-opaque")
            assert result["answer"] == runtime.invoke("rule", p)["answer"]
            record = json.loads(receipts.read_text())
            assert record == {
                "invocation": "unique-opaque",
                "request_digest": digest(p),
                "submission_digest": digest(result["answer"]),
            }
            assert all(result["attempts"][0][k] == v for k, v in record.items())
        finally:
            proc.terminate()
            proc.wait(timeout=3)


def test_http_retry_history(monkeypatch):
    received = []

    class BusyOnce(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            received.append(self.headers["X-Invocation-Id"])
            self.send_response(503 if len(received) == 1 else 200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"fields":{}}')

    with ThreadingHTTPServer(("127.0.0.1", 0), BusyOnce) as server:
        monkeypatch.setenv(
            "DBE_SUT_URL", f"http://127.0.0.1:{server.server_port}/context"
        )
        worker = threading.Thread(
            target=server.serve_forever, args=(0.02,), daemon=True
        )
        worker.start()
        try:
            run = runtime.invoke("http", view(retries=2, max_calls=2), unit_cost=0.1)
        finally:
            server.shutdown()
            worker.join(timeout=2)
    assert len(set(received)) == len(received) == 2
    assert [x["invocation"] for x in run["attempts"]] == received
    assert [x["error"] for x in run["attempts"]] == ["unavailable", None]
    assert run["usage"]["cost"] == 0.2 and run["usage"]["calls"] == 2
    assert run["answer"] == {"fields": {}}


def test_http_transport_stays_local(monkeypatch):
    monkeypatch.delenv("DBE_SUT_URL", raising=False)
    assert error(runtime.invoke("http", view())) == "endpoint_unset"
    for endpoint in (
        "https://example.invalid/",
        "http://localhost:1234",
        "http://127.0.0.1:99/?external=1",
        "http://name:secret@127.0.0.1:6644/",
    ):
        monkeypatch.setenv("DBE_SUT_URL", endpoint)
        assert error(runtime.invoke("http", view())) == "unapproved_endpoint"
