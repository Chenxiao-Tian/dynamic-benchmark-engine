"""Synthetic control-plane approval through single-paper selection and final recheck."""

from __future__ import annotations

import json
import multiprocessing
import socket
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from dbe.confirmed_shadow import Approval, Confirmation, assess
from dbe.context_demo import fixture
from dbe.context_types import Demo
from dbe.r3_contract import Batch, ProviderRequest, snapshot
from dbe.shadow_bridge import LocalProvider
from dbe.store import Conflict
from dbe.wire import digest
from probes.shadow_bridge import serve_once


def _local_batch(req: ProviderRequest) -> Batch:
    parent, child = socket.socketpair()
    process = multiprocessing.get_context("spawn").Process(
        target=serve_once, args=(child,)
    )
    with parent, child:
        process.start()
        child.close()
        try:
            result = LocalProvider(parent, 5000)(req)
        finally:
            process.join(6)
            if process.is_alive():
                process.terminate()
                process.join()
    if process.exitcode != 0:
        raise RuntimeError("local synthetic provider failed")
    return result


def witness() -> dict[str, Any]:
    from dbe.merchant_host import MerchantStore, create_merchant_app
    from probes.merchant_host import DRAFT, FIT, ORIGIN, client, identity

    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    with TemporaryDirectory() as temp:
        db = MerchantStore(str(Path(temp) / "isolated.sqlite"))
        db.migrate()
        app = create_merchant_app(db, origin=ORIGIN)
        operator = client(app, identity())
        checker = client(app, identity(actor="north-checker", role="approver"))

        def promote(token: str, allowed: list[str]) -> str:
            draft = (
                operator.post(
                    FIT + "/draft", json={**DRAFT, "token": token, "allowed": allowed}
                )
                .raise_for_status()
                .json()
            )
            key = {"version": draft["version"]}
            trial = (
                operator.post(FIT + "/trial", json={**key, "token": token})
                .raise_for_status()
                .json()
            )
            assert trial["control"]["n"] == trial["candidate"]["n"] == 12
            operator.post(FIT + "/request", json=key).raise_for_status()
            assert (
                operator.get(FIT + "/approved/" + draft["version"]).status_code == 409
            )
            checker.post(FIT + "/approve", json=key).raise_for_status()
            return str(draft["version"])

        version = promote("primary", list(DRAFT["allowed"]))
        url = FIT + "/approved/" + version
        pinned = Approval.model_validate(operator.get(url).raise_for_status().json())
        x = fixture(
            Demo(
                scene="fitness",
                variant="base",
                count=1,
                confirmed={
                    "minutes": "required",
                    "place": "required",
                    "equipment": "forbidden",
                    "format": "optional",
                },
            ),
            include_candidates=False,
        )

        def exercise(case: str) -> dict[str, Any]:
            events = []
            codes = []
            supply = []
            # A synthetic host separately confirms the user scope. An optional
            # field was not authorized, one generic allowance is irrelevant.
            current = Confirmation(
                tenant_id="north",
                task_id=case,
                snapshot_id=snapshot(x.task),
                policy_digest=digest(pinned.model_dump()),
                expires_at="2026-12-08T15:04:00+08:00",
                allowed=["minutes", "place", "noise"],
            )

            def approval() -> Approval:
                events.append("approval")
                response = operator.get(url)
                codes.append(response.status_code)
                if response.status_code != 200:
                    raise Conflict("approval unavailable")
                return Approval.model_validate(response.json())

            def confirmation() -> Confirmation | None:
                events.append("confirmation")
                return current.model_copy(deep=True) if current.allowed else None

            def provider(req: ProviderRequest) -> Batch:
                assert (
                    req.binding.tenant_id == "north"
                    and req.binding.policy_version == version
                )
                assert (
                    set(req.allowed) == {"place", "minutes"}
                    and len(req.observations) == 2
                )
                events.append("provider")
                batch = _local_batch(req)
                assert batch.candidates
                supply.append(len(batch.candidates))
                if case == "withdrawn":
                    current.allowed.clear()
                elif case == "superseded":
                    assert promote("next", ["minutes", "noise"]) != version
                return batch

            result = assess(
                x,
                tenant_id="north",
                task_id=case,
                approval=approval,
                confirmation=confirmation,
                provider=provider,
            )
            assert (
                events[:3] == ["approval", "confirmation", "provider"]
                and len(supply) == 1
            )
            assert codes == [200, 409 if case == "superseded" else 200]
            assert not result.dispatch_allowed
            assert (result.status, result.reason, result.preview_size) == {
                "confirmed": ("shadow", "verified_preview", 2),
                "withdrawn": ("blocked", "authority_changed", 0),
                "superseded": ("blocked", "authority_or_provider_unavailable", 0),
            }[case]
            return {
                **asdict(result),
                "approval_http": codes,
                "confirmation_reads": events.count("confirmation"),
                "candidate_count": supply[0],
            }

        paths = {key: exercise(key) for key in ("confirmed", "withdrawn", "superseded")}
        with db.transaction("north") as tx:
            assert tx.audit_valid()
            assert (
                sum(row["action"] == "merchant.host.approve" for row in tx.audit()) == 2
            )
            assert tx.one("SELECT count(*) AS n FROM r3_outbox") == {"n": 0}
            assert tx.one("SELECT count(*) AS n FROM r3_local") == {"n": 0}
        return dict(
            mode="synthetic_only",
            provider="local_child",
            paths=paths,
            approvals=2,
            external_calls=0,
            outbox_rows=0,
            receiver_rows=0,
            production_approved=False,
        )


if __name__ == "__main__":
    print(json.dumps(witness(), indent=2))
