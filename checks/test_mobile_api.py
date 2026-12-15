"""R3.1 session-to-receipt journeys against the real private pilot and fresh SQLite."""

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from dbe import local_pilot
from dbe.context_profiles import PROFILES

PORTAL = "/api/r3/merchant/fitness"
CONSUME = "/api/r3/consume"
REVIEW = "/api/r3/review"
CHOICE = {"scene": "fitness", "variant": "update", "token": "session-update"}
DRAFT = {
    "purpose": "workout",
    "allowed": list(PROFILES["fitness"].labels),
    "token": "example",
}
HOME = {
    "operator": "/merchant",
    "approver": "/merchant",
    "reviewer": "/review",
    "consumer": "/consumer",
}


def login(client: TestClient, role: str, tenant: str = "demo") -> None:
    response = client.post(
        "/session", data={"role": role, "tenant": tenant}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == HOME[role]
    assert response.headers["cache-control"] == "no-store"


def message(response: Response) -> str:
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {"message"} and isinstance(body["message"], str)
    return str(body["message"])


def failure(response: Response, code: int) -> None:
    assert response.status_code == code, response.text
    if response.content:
        body = response.json()
        assert set(body) == {"detail"} and isinstance(body["detail"], str)
        assert len(body["detail"]) < 80
        assert not any(
            k in body["detail"]
            for k in (
                "trace_id",
                "snapshot",
                "plan_id",
                "SENSITIVE",
                "Exception",
                "sqlite",
            )
        )


def effects(path: Path, tenant: str = "demo") -> tuple[int, ...]:
    """Measure actual state rather than inferring execution from a preview."""
    with sqlite3.connect(path) as db:
        return tuple(
            db.execute(
                "SELECT count(*) FROM " + name + " WHERE tenant=?", (tenant,)
            ).fetchone()[0]
            for name in ("r3_tasks", "r3_outbox", "r3_local", "r3_receipts")
        )


def propose(client: TestClient) -> dict[str, str]:
    login(client, "operator")
    draft = client.post(PORTAL + "/draft", json=DRAFT)
    assert draft.status_code == 200 and draft.json()["status"] == "draft"
    version = {"version": draft.json()["version"]}
    trial = client.post(PORTAL + "/trial", json={**version, "token": "trial-01"})
    assert trial.status_code == 200
    assert trial.json()["candidate"]["n"] == 12
    request = client.post(PORTAL + "/request", json=version)
    assert request.status_code == 200 and request.json()["status"] == "requested"
    return version


def activate(client: TestClient, version: dict[str, str]) -> None:
    login(client, "approver")
    approved = client.post(PORTAL + "/approve", json=version)
    assert approved.status_code == 200 and approved.json()["status"] == "approved"


def test_session_roles_keep_reviewer_details_private(tmp_path: Path) -> None:
    path = tmp_path / "roles.sqlite"
    with TestClient(local_pilot.create_app(str(path), allow_local=True)) as client:
        failure(client.get(PORTAL), 403)
        failure(client.post(CONSUME, json=CHOICE), 403)
        failure(client.post("/session", data={"tenant": "demo", "role": "viewer"}), 403)
        failure(
            client.post("/session", data={"tenant": "SENSITIVE", "role": "operator"}),
            403,
        )
        for role in HOME:
            login(client, role)
            if role == "reviewer":
                assert client.get("/api/r3/catalog").json()["tenant"] == "demo"
                reviewed = client.post(
                    REVIEW, json={"scene": "fitness", "variant": "update", "count": 1}
                )
                assert (
                    reviewed.status_code == 200 and reviewed.json()["status"] == "ready"
                )
                assert {
                    "papers",
                    "packages",
                    "reference",
                    "trace_id",
                } <= reviewed.json().keys()
            else:
                failure(client.get("/api/r3/catalog"), 403)
                failure(client.post(REVIEW, json={"scene": "fitness"}), 403)
                failure(client.get("/review"), 403)
            if role in {"operator", "approver"}:
                dashboard = client.get(PORTAL)
                assert dashboard.json()["role"] == role
                assert (
                    not {"papers", "packages", "reference", "trace_id", "grants"}
                    & dashboard.json().keys()
                )
            else:
                failure(client.get(PORTAL), 403)
                failure(client.get("/merchant"), 403)
            if role != "consumer":
                failure(client.post(CONSUME, json=CHOICE), 403)
                failure(client.get("/consumer"), 403)
            if role != "operator":
                failure(client.post(PORTAL + "/draft", json=DRAFT), 403)
    assert effects(path) == (0, 0, 0, 0)


def test_approval_and_tenant_binding_precede_any_local_effect(tmp_path: Path) -> None:
    path = tmp_path / "access.sqlite"
    with TestClient(local_pilot.create_app(str(path), allow_local=True)) as client:
        version = propose(client)
        failure(client.post(PORTAL + "/approve", json=version), 403)
        login(client, "consumer")
        assert "尚未" in message(client.post(CONSUME, json=CHOICE))
        assert effects(path) == (0, 0, 0, 0)
        login(client, "approver", "north")
        assert client.get(PORTAL).json()["policies"] == []
        failure(client.post(PORTAL + "/approve", json=version), 409)
        activate(client, version)
        login(client, "consumer", "north")
        assert "尚未" in message(client.post(CONSUME, json=CHOICE))
        failure(client.post(CONSUME, json={**CHOICE, "tenant": "demo"}), 422)
        assert effects(path, "north") == effects(path) == (0, 0, 0, 0)
        login(client, "consumer")
        assert "20 分钟" in message(client.post(CONSUME, json=CHOICE))
        assert effects(path) == (1, 1, 1, 2)
        assert "无需重复" in message(client.post(CONSUME, json=CHOICE))
        failure(client.post(CONSUME, json={**CHOICE, "variant": "switch"}), 409)
        assert effects(path) == (1, 1, 1, 2)
    # Session state is transient. Receipt recovery and deduplication survive restart.
    with TestClient(local_pilot.create_app(str(path), allow_local=True)) as restarted:
        login(restarted, "consumer")
        assert "无需重复" in message(restarted.post(CONSUME, json=CHOICE))
        assert effects(path) == (1, 1, 1, 2)


def test_local_receiver_is_opt_in_even_after_approval(tmp_path: Path) -> None:
    path = tmp_path / "disabled.sqlite"
    with TestClient(local_pilot.create_app(str(path))) as client:
        activate(client, propose(client))
        login(client, "consumer")
        assert "未执行" in message(client.post(CONSUME, json=CHOICE))
        assert effects(path) == (0, 0, 0, 0)


def test_five_revisions_reveal_only_the_aggregate(tmp_path: Path) -> None:
    path = tmp_path / "counts.sqlite"
    with TestClient(local_pilot.create_app(str(path), allow_local=True)) as client:
        activate(client, propose(client))
        for i, variant in enumerate(
            ("base", "update", "switch", "revoke", "expired"), 1
        ):
            login(client, "consumer")
            response = client.post(
                CONSUME, json={**CHOICE, "variant": variant, "token": "case-" + variant}
            )
            assert message(response)
            login(client, "operator")
            summary = client.get(PORTAL).json()["summary"]
            if i < 5:
                assert summary == {"n": None, "suppressed": True}
            else:
                assert set(summary) == {
                    "n",
                    "suppressed",
                    "counts",
                    "unassessed",
                    "mean_ms",
                }
                assert summary["n"] == 5 and not summary["suppressed"]
                assert summary["counts"]["ready"] == 3
                assert summary["unassessed"] == 2
                assert summary["mean_ms"] >= 0
        assert effects(path) == (5, 3, 3, 6)
        login(client, "operator", "north")
        assert client.get(PORTAL).json()["summary"]["n"] == 0


def test_error_responses_never_echo_input_or_backend_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "errors.sqlite"
    with TestClient(local_pilot.create_app(str(path), allow_local=True)) as client:
        login(client, "consumer")
        for bad in (
            {"variant": "SENSITIVE"},
            {"grant": "SENSITIVE"},
            {"token": "SENSITIVE / bad token"},
        ):
            failure(client.post(CONSUME, json={**CHOICE, **bad}), 422)

        def broken(*args: object) -> str:
            raise RuntimeError("SENSITIVE upstream trace_id")

        monkeypatch.setattr(local_pilot, "_mobile", broken)
        failure(client.post(CONSUME, json=CHOICE), 503)
        assert effects(path) == (0, 0, 0, 0)


def test_skip_keeps_request_identity_without_creating_a_revision(
    tmp_path: Path,
) -> None:
    path = tmp_path / "skip.sqlite"
    noise = {**CHOICE, "token": "unused-before-skip", "variant": "noise"}
    with TestClient(local_pilot.create_app(str(path), allow_local=True)) as client:
        activate(client, propose(client))
        login(client, "consumer")
        assert "没有变化" in message(client.post(CONSUME, json=noise))
        assert effects(path) == (0, 0, 0, 0)

    with TestClient(local_pilot.create_app(str(path), allow_local=True)) as client:
        login(client, "consumer")
        failure(client.post(CONSUME, json={**noise, "variant": "base"}), 409)
        failure(client.post(CONSUME, json={**noise, "scene": "ride"}), 409)
        assert "没有变化" in message(client.post(CONSUME, json=noise))
        assert effects(path) == (0, 0, 0, 0)
        with sqlite3.connect(path) as db:
            rows = db.execute(
                "SELECT * FROM r3_mobile_requests WHERE tenant='demo'"
            ).fetchall()
            assert len(rows) == 1
            assert not any(
                v in repr(rows)
                for v in ("pilot-consumer", "fitness", "noise", noise["token"])
            )
        assert "45 分钟" in message(
            client.post(CONSUME, json={**CHOICE, "variant": "base"})
        )
        assert effects(path) == (1, 1, 1, 2)


def test_correction_is_terminal_on_mobile_replay(tmp_path: Path) -> None:
    path = tmp_path / "corrected.sqlite"
    with TestClient(local_pilot.create_app(str(path), allow_local=True)) as client:
        activate(client, propose(client))
        login(client, "consumer")
        assert "20 分钟" in message(client.post(CONSUME, json=CHOICE))
        with sqlite3.connect(path) as db:
            ticket = db.execute(
                "SELECT delivery_id FROM r3_outbox WHERE tenant='demo'"
            ).fetchone()[0]
        store = local_pilot.ContextStore(local_pilot.Store(str(path)), "demo")
        assert store.receipt(ticket, "correction", "corrected")["status"] == "corrected"
        reply = message(client.post(CONSUME, json=CHOICE))
        assert "已更正" in reply and "进度" not in reply and "20" not in reply
        assert effects(path) == (1, 1, 1, 3)


def test_failed_receipt_is_terminal_on_first_response_and_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "failed.sqlite"
    calls = []

    def reject(
        store: local_pilot.ContextStore, delivery_id: str, projection: dict[str, str]
    ) -> bool:
        calls.append(delivery_id)
        store.receipt(delivery_id, "receiver-failure", "failed")
        return False

    monkeypatch.setattr(local_pilot.ContextStore, "receive_local", reject)
    with TestClient(local_pilot.create_app(str(path), allow_local=True)) as client:
        activate(client, propose(client))
        login(client, "consumer")
        first = message(client.post(CONSUME, json=CHOICE))
        replay = message(client.post(CONSUME, json=CHOICE))
        assert "失败" in replay and "进度" not in replay
        assert first == replay
        assert len(calls) == 1 and effects(path) == (1, 1, 0, 1)


def test_upgrade_preserves_preexisting_request_identity(tmp_path: Path) -> None:
    path = tmp_path / "upgraded.sqlite"
    with TestClient(local_pilot.create_app(str(path), allow_local=True)) as client:
        activate(client, propose(client))
        login(client, "consumer")
        assert "20 分钟" in message(client.post(CONSUME, json=CHOICE))

    # Model the first startup with migration 007 on an isolated pre-007 database.
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE r3_mobile_requests")
        db.execute("DELETE FROM migrations WHERE version='007_requests'")
    with TestClient(local_pilot.create_app(str(path), allow_local=True)) as client:
        login(client, "consumer")
        failure(client.post(CONSUME, json={**CHOICE, "variant": "noise"}), 409)
        assert "无需重复" in message(client.post(CONSUME, json=CHOICE))
        assert effects(path) == (1, 1, 1, 2)


def test_concurrent_choices_cannot_share_one_request(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    path = tmp_path / "reserved.sqlite"
    entered, release = Event(), Event()
    original = local_pilot.run

    def wait_for_other_choice(*args: Any, **kwargs: Any) -> object:
        entered.set()
        assert release.wait(8)
        return original(*args, **kwargs)

    with TestClient(local_pilot.create_app(str(path), allow_local=True)) as client:
        activate(client, propose(client))
        login(client, "consumer")
        with pytest.MonkeyPatch.context() as fixture:
            fixture.setattr(local_pilot, "run", wait_for_other_choice)
            with ThreadPoolExecutor(1) as pool:
                request = pool.submit(
                    client.post, CONSUME, json={**CHOICE, "variant": "noise"}
                )
                try:
                    assert entered.wait(8)
                    failure(client.post(CONSUME, json=CHOICE), 409)
                finally:
                    release.set()
                assert "没有变化" in message(request.result())
        assert effects(path) == (0, 0, 0, 0)
