"""In-process synthetic merchant host witness. No request can select a user."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.types import Receive, Scope, Send

from dbe.merchant_host import (
    GRANT_SCOPE,
    MerchantGrant,
    MerchantStore,
    create_merchant_app,
)

ORIGIN = "https://merchant.invalid"
FIT = "/sandbox/api/r3/merchant/fitness"
DRAFT = {
    "token": "same-draft",
    "purpose": "workout",
    "allowed": ["minutes", "place", "equipment", "noise", "partner", "format"],
}


def identity(**changes: Any) -> MerchantGrant:
    now = int(time())
    return MerchantGrant.model_validate(
        {
            "audience": "dbe.merchant.synthetic",
            "tenant": "north",
            "actor": "north-author",
            "role": "operator",
            "scenes": ("fitness",),
            "not_before": now - 1,
            "expires_at": now + 300,
            **changes,
        }
    )


def client(app: FastAPI, grant: object) -> TestClient:
    """Test-only host pinning one immutable identity per in-process client."""
    outer = FastAPI()
    outer.mount("/sandbox", app)

    async def host(scope: Scope, receive: Receive, send: Send) -> None:
        await outer({**scope, GRANT_SCOPE: grant}, receive, send)

    return TestClient(host, base_url=ORIGIN, headers={"Origin": ORIGIN})


def witness(db: MerchantStore) -> dict[str, Any]:
    if not __debug__:
        raise RuntimeError("Run this probe with assertions enabled")
    db.migrate()
    app = create_merchant_app(db, origin=ORIGIN)
    author = client(app, identity())
    same = client(app, identity(role="approver"))
    checker = client(app, identity(role="approver", actor="north-checker"))
    other = client(app, identity(tenant="south", actor="south-operator"))
    trace: dict[str, Any] = {"mode": "synthetic_only"}
    for name, c in (("north", author), ("south", other)):
        initial = c.get(FIT).raise_for_status().json()
        assert initial["policies"] == [] and initial["summary"]["n"] == 0
        draft = c.post(FIT + "/draft", json=DRAFT).raise_for_status().json()
        assert c.post(FIT + "/draft", json=DRAFT).json() == draft
        v = {"version": draft["version"]}
        active = FIT + "/approved/" + draft["version"]
        assert c.get(active).status_code == 409
        assert c.post(FIT + "/request", json=v).status_code == 409
        test = {**v, "token": "same-trial"}
        if name == "north":
            assert other.post(FIT + "/trial", json=test).status_code == 404
            assert other.get(active).status_code == 409
        trial = c.post(FIT + "/trial", json=test).raise_for_status().json()
        assert trial == c.post(FIT + "/trial", json=test).raise_for_status().json()
        assert trial["control"]["n"] == trial["candidate"]["n"] == 12
        assert trial["candidate"]["unassessed"] == 12
        assert (
            c.post(FIT + "/request", json=v).raise_for_status().json()["status"]
            == "requested"
        )
        assert c.get(active).status_code == 409
        if name == "north":
            assert author.post(FIT + "/approve", json=v).status_code == 403
            assert same.post(FIT + "/approve", json=v).status_code == 409
            assert (
                checker.post(FIT + "/approve", json=v)
                .raise_for_status()
                .json()["status"]
                == "approved"
            )
            assert (
                c.get(active).raise_for_status().json()["version"] == draft["version"]
            )
        with db.transaction(name) as tx:
            assert tx.audit_valid()
            assert tx.one(
                "SELECT count(*) AS n FROM r3_trials WHERE tenant=?", name
            ) == {"n": 1}
            assert tx.one(
                "SELECT count(*) AS n FROM r3_outbox WHERE tenant=?", name
            ) == {"n": 0}
            actions = [e["action"] for e in reversed(tx.audit())]
            assert actions.count("merchant.trial.completed") == 1
            assert ("merchant.host.approve" in actions) == (name == "north")
            assert "north-author" not in str(tx.audit())
        trace[name] = {
            "state": c.get(FIT).raise_for_status().json()["policies"][0]["status"],
            "control": trial["control"],
            "candidate": trial["candidate"],
            "audit": actions,
            "outbox_rows": 0,
            "trials": 1,
        }
    assert trace["north"]["state"] == "approved"
    assert trace["south"]["state"] == "requested"
    return trace


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        print(
            json.dumps(
                witness(MerchantStore(str(Path(temp) / "host.sqlite"))),
                ensure_ascii=False,
                indent=2,
            )
        )
