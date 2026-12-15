"""Three strict host reads across real local approval and an isolated synthetic provider."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from dbe.confirmed_shadow import Approval, AuthorityHistory, Confirmation, assess_strict
from dbe.r3_contract import Batch, ProviderRequest
from dbe.store import Conflict
from dbe.wire import digest
from probes.r32_approved_path import _local_batch
from probes.r33_confirmation import append, example


def witness() -> dict[str, Any]:
    from dbe.merchant_host import MerchantStore, create_merchant_app
    from probes.merchant_host import DRAFT, FIT, ORIGIN, client, identity

    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    with TemporaryDirectory() as directory:
        db = MerchantStore(str(Path(directory) / "approved.sqlite"))
        db.migrate()
        app = create_merchant_app(db, origin=ORIGIN)
        operator = client(app, identity())
        approver = client(app, identity(actor="second-reviewer", role="approver"))
        self_review = client(app, identity(role="approver"))
        trial_pairs: list[int] = []

        def promote(token: str, fields: list[str]) -> Approval:
            draft = (
                operator.post(
                    FIT + "/draft", json={**DRAFT, "allowed": fields, "token": token}
                )
                .raise_for_status()
                .json()
            )
            target = {"version": draft["version"]}
            active = FIT + "/approved/" + draft["version"]
            trial = (
                operator.post(FIT + "/trial", json={**target, "token": token})
                .raise_for_status()
                .json()
            )
            assert (
                trial["control"]["n"] == trial["candidate"]["n"]
                and trial["candidate"]["n"] > 0
            )
            trial_pairs.append(trial["candidate"]["n"])
            assert (
                operator.post(FIT + "/request", json=target)
                .raise_for_status()
                .json()["status"]
                == "requested"
            )
            assert operator.get(active).status_code == 409
            assert self_review.post(FIT + "/approve", json=target).status_code == 409
            assert (
                approver.post(FIT + "/approve", json=target)
                .raise_for_status()
                .json()["status"]
                == "approved"
            )
            live = Approval.model_validate(
                operator.get(active).raise_for_status().json()
            )
            assert live.version == draft["version"] and set(live.allowed) == set(fields)
            return live

        initial = promote("first", [*DRAFT["allowed"], "focus"])
        endpoint = FIT + "/approved/" + initial.version

        def exercise(case: str) -> dict[str, Any]:
            x, _, user, log = example()
            user.task_id = case
            user.policy_digest = digest(initial.model_dump())
            log.confirmation_digest = digest(user.model_dump())
            codes: list[int] = []
            phases: list[str] = []
            confirmations: list[str] = []
            events: list[int] = []
            candidates: list[int] = []

            def policy() -> Approval:
                phases.append("policy")
                response = operator.get(endpoint)
                codes.append(response.status_code)
                if response.status_code != 200:
                    raise Conflict("retired approval")
                return Approval.model_validate(response.json())

            def confirmation() -> Confirmation:
                phases.append("user")
                confirmations.append(digest(user.model_dump()))
                return user.model_copy(deep=True)

            def journal() -> AuthorityHistory:
                phases.append("history")
                events.append(log.high_water)
                return log.model_copy(deep=True)

            def provider(request: ProviderRequest) -> Batch:
                phases.append("provider")
                assert (
                    request.binding.tenant_id == "north"
                    and request.binding.task_id == case
                )
                assert request.binding.policy_version == initial.version
                assert (
                    set(request.allowed) == {"minutes", "focus"}
                    and len(request.observations) == 2
                )
                batch = _local_batch(request)
                assert batch.binding == request.binding and batch.candidates
                candidates.append(len(batch.candidates))
                # Simulate intervening host events before returning the child result.
                if case == "withdraw_restore":
                    user.allowed.remove("focus")
                    append(log, "withdraw")
                    user.allowed.insert(1, "focus")
                    append(log, "restore")
                elif case == "superseded":
                    replacement = promote("next", list(DRAFT["allowed"]))
                    assert (
                        replacement.version != initial.version
                        and "focus" not in replacement.allowed
                    )
                    append(log, "policy")
                else:
                    append(log, "heartbeat")
                return batch

            outcome = assess_strict(
                x,
                tenant_id="north",
                task_id=case,
                approval=policy,
                confirmation=confirmation,
                history=journal,
                clock=lambda: log.through,
                provider=provider,
            )
            pre = ["policy", "user", "history"]
            assert phases == pre * 2 + ["provider"] + (
                ["policy"] if case == "superseded" else pre
            )
            assert codes == [200, 200, 409 if case == "superseded" else 200]
            assert len(candidates) == 1 and len(set(confirmations)) == 1
            assert not outcome.dispatch_allowed
            assert (outcome.status, outcome.reason, outcome.preview_size) == {
                "confirmed": ("shadow", "verified_preview", 2),
                "withdraw_restore": ("blocked", "history_changed", 0),
                "superseded": ("blocked", "authority_or_provider_unavailable", 0),
            }[case]
            return dict(
                **asdict(outcome),
                approval_http=codes,
                confirmation_reads=len(confirmations),
                history_watermarks=events,
                candidate_count=candidates[0],
                user_snapshots_equal=len(set(confirmations)) == 1,
            )

        paths = {
            case: exercise(case)
            for case in ("confirmed", "withdraw_restore", "superseded")
        }
        with db.transaction("north") as tx:
            assert tx.audit_valid()
            approvals = sum(r["action"] == "merchant.host.approve" for r in tx.audit())
            assert approvals == 2 and len(trial_pairs) == 2
            outbox = tx.one("SELECT count(*) AS n FROM r3_outbox")
            received = tx.one("SELECT count(*) AS n FROM r3_local")
            assert outbox == received == {"n": 0} and outbox and received
        return dict(
            mode="synthetic_only",
            provider="local_child",
            approvals=approvals,
            trial_pairs=trial_pairs,
            paths=paths,
            external_calls=0,
            outbox_rows=outbox["n"],
            receiver_rows=received["n"],
            production_approved=False,
        )


if __name__ == "__main__":
    print(json.dumps(witness(), indent=2))
