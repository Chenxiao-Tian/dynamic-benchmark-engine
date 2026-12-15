"""R3.1 merchant projection and isolated, paired synthetic trials."""

import json
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from fastapi.routing import APIRoute
from pydantic import Field

from .context_demo import VARIANTS
from .context_profiles import PROFILES, SceneName
from .context_store import ContextStore
from .context_types import Demo
from .models import ID, Closed
from .store import Conflict, Store, digest, encode, now

Row = dict[str, Any]
Identity = Callable[[Request], tuple[str, str, str]]
Simulate = Callable[[str, Demo, Row], Row]
PREFIX = "/api/r3/merchant/{scene}"
MIN_GROUP = 5
OUTCOMES = ("ready", "clarify", "abstain", "blocked", "unchanged")
PURPOSES = {
    "fitness": "安排训练",
    "breakfast": "安排配送",
    "shopping": "个人选购",
    "meeting": "安排会议",
    "ride": "通勤出行",
}


class _Draft(Closed):
    token: ID
    purpose: ID
    allowed: list[ID] = Field(min_length=1, max_length=8)


class _Version(Closed):
    version: ID


class _Attempt(_Version):
    token: ID


class _PortalRoute(APIRoute):
    """Never echo untrusted input, upstream evidence or exception strings."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        route = super().get_route_handler()

        async def protected(req: Request) -> Response:
            try:
                response = await route(req)
                response.headers["Cache-Control"] = "no-store"
                return response
            except RequestValidationError:
                raise HTTPException(422, "请检查场景和输入字段") from None
            except Conflict:
                raise HTTPException(409, "版本、试跑状态或审批身份冲突") from None
            except LookupError:
                raise HTTPException(404, "版本不可用") from None
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(503, "暂时无法完成操作") from None

        return protected


def _policy(source: Row) -> Row:
    # Explicit allow-list. Keep authors, request keys and other metadata internal.
    return {
        "version": source["version"],
        "base_version": source["base_version"] or "default",
        "status": source["status"],
        "rollback_of": source["rollback_of"],
        "allowed": source["config"]["allowed"],
        "created_at": source["created_at"],
    }


def _summary(source: Row) -> Row:
    n = source.get("n")
    if source.get("suppressed") or (n is not None and 0 < n < MIN_GROUP):
        return {"n": None, "suppressed": True}
    if n is None:
        return {"n": None, "suppressed": False}
    return {
        "n": n,
        "suppressed": False,
        "counts": {k: source["counts"].get(k, 0) for k in OUTCOMES},
        "mean_ms": source["mean_ms"],
        "unassessed": source["unassessed"],
    }


def _stored_report(encoded: str) -> Row:
    """Apply the same projection on reload if stored reports gain new fields."""
    report = json.loads(encoded)
    result = {k: report[k] for k in ("base_version", "version")}
    for key in ("control", "candidate"):
        stats = report[key]
        summary = _summary(stats)
        if not summary["n"]:
            raise ValueError("incomplete trial")
        summary.update(complete=stats["complete"], missing=stats["missing"])
        # This deterministic synthetic matrix cannot accept partial runs.
        if summary["n"] != len(VARIANTS) * 2:
            raise ValueError("unexpected denominator")
        del summary["suppressed"]
        result[key] = summary
    return result


def _measure(simulate: Simulate, tenant: str, scene: SceneName, policy: Row) -> Row:
    counts = dict.fromkeys(OUTCOMES, 0)
    complete = missing = 0
    start = perf_counter()
    for variant in VARIANTS:
        for late in (False, True):
            demo = Demo.model_validate(
                {"scene": scene, "variant": variant, "revoke_before_delivery": late}
            )
            result = simulate(tenant, demo, policy)
            status = result["status"]
            if status not in OUTCOMES or type(result["missing"]) is not bool:
                raise ValueError("unknown isolated outcome")
            counts[status] += 1
            complete += status == "ready" and not result["missing"]
            missing += result["missing"]
    n = sum(counts.values())
    return {
        "n": n,
        "complete": complete,
        "missing": missing,
        "counts": counts,
        "mean_ms": round(1000 * (perf_counter() - start) / n, 2),
        # No receiver or business outcome is involved in an isolated trial.
        "unassessed": n,
    }


def _trial(
    db: Store, tenant: str, scene: SceneName, body: _Attempt, simulate: Simulate
) -> Row:
    records = ContextStore(db, tenant).policies(scene)
    target = next((r for r in records if r["version"] == body.version), None)
    if target is None:
        raise LookupError
    current = next((r for r in records if r["status"] == "approved"), None)
    base = current["version"] if current else "default"
    profile = PROFILES[scene]
    token = digest(body.token)
    key = (tenant, scene, token)
    started = now()
    # Reserve atomically, release the transaction before calling the runner.
    with db.transaction(tenant, True) as tx:
        prior = tx.one(
            "SELECT * FROM r3_trials WHERE tenant=? AND scene=? AND token=?", *key
        )
        if prior:
            if prior["version"] != body.version:
                raise Conflict
            if prior["state"] == "completed":
                return _stored_report(prior["results"])
        if target["status"] != "draft" or (target["base_version"] or "default") != base:
            raise Conflict
        sibling = tx.one(
            "SELECT * FROM r3_trials WHERE tenant=? AND scene=? AND version=? "
            "AND state IN ('running','completed') ORDER BY created_at DESC LIMIT 1",
            tenant,
            scene,
            body.version,
        )
        if sibling:
            if sibling["state"] == "completed":
                return _stored_report(sibling["results"])
            if datetime.fromisoformat(sibling["created_at"]) > datetime.now(
                UTC
            ) - timedelta(minutes=2):
                raise Conflict
            tx.execute(
                "UPDATE r3_trials SET state='failed' WHERE tenant=? AND scene=? AND token=?",
                tenant,
                scene,
                sibling["token"],
            )
        if prior:
            tx.execute(
                "UPDATE r3_trials SET state='running', created_at=? "
                "WHERE tenant=? AND scene=? AND token=?",
                started,
                *key,
            )
        else:
            tx.execute(
                "INSERT INTO r3_trials (tenant,scene,token,version,base_version,state,results,created_at) "
                "VALUES (?,?,?,?,?,'running','{}',?)",
                *key,
                body.version,
                base,
                started,
            )
        tx.log("merchant.trial.running", body.version, scene)

    def finish(state: str, comparison: Row) -> None:
        with db.transaction(tenant, True) as tx:
            updated = tx.execute(
                "UPDATE r3_trials SET state=?, results=? WHERE tenant=? AND scene=? "
                "AND token=? AND state='running' AND created_at=?",
                state,
                encode(comparison),
                *key,
                started,
            )
            if updated.rowcount != 1:
                raise Conflict
            tx.log(f"merchant.trial.{state}", body.version, scene)

    def run(version: str, allowed: list[str]) -> Row:
        return _measure(
            simulate,
            tenant,
            scene,
            dict(
                scene=scene, version=version, purpose=profile.purpose, allowed=allowed
            ),
        )

    try:
        report = {
            "base_version": base,
            "version": body.version,
            "control": run(
                base, current["config"]["allowed"] if current else list(profile.labels)
            ),
            "candidate": run(body.version, target["config"]["allowed"]),
        }
    except Exception:
        finish("failed", {})
        raise HTTPException(503, "试跑中断，请重试") from None
    finish("completed", report)
    return _stored_report(encode(report))


def merchant_router(db: Store, identity: Identity, simulate: Simulate) -> APIRouter:
    router = APIRouter(route_class=_PortalRoute)

    def authorize(req: Request, *roles: str) -> tuple[str, str, str]:
        tenant, actor, role = identity(req)
        if role not in roles or not tenant or not actor:
            raise HTTPException(403, "当前身份无权操作")
        return tenant, actor, role

    @router.get("/merchant")
    def host() -> FileResponse:
        return FileResponse(
            Path(__file__).resolve().parents[1] / "web" / "merchant.html"
        )

    @router.get(PREFIX)
    def dashboard(req: Request, scene: SceneName) -> Row:
        tenant, _, role = authorize(req, "operator", "approver")
        storage = ContextStore(db, tenant)
        versions = [_policy(p) for p in storage.policies(scene)]
        active = next(
            (p["version"] for p in versions if p["status"] == "approved"), "default"
        )
        with db.transaction(tenant) as tx:
            trials = tx.all(
                "SELECT version,results FROM r3_trials WHERE tenant=? AND scene=? AND state='completed'",
                tenant,
                scene,
            )
        data = {r["version"]: _stored_report(r["results"]) for r in trials}
        for item in versions:
            item["trial"] = data.get(item["version"])
        return {
            "tenant": tenant,
            "role": role,
            "scene": scene,
            "scenes": {k: v.title for k, v in PROFILES.items()},
            "purpose": PROFILES[scene].purpose,
            "purpose_name": PURPOSES[scene],
            "labels": PROFILES[scene].labels,
            "variants": list(VARIANTS.values()),
            "active": active,
            "policies": versions,
            "summary": _summary(storage.summary(scene, active)),
        }

    @router.post(PREFIX + "/draft")
    def draft(req: Request, scene: SceneName, body: _Draft) -> Row:
        tenant, actor, _ = authorize(req, "operator")
        profile = PROFILES[scene]
        allowed = [k for k in profile.labels if k in body.allowed]
        if body.purpose != profile.purpose or len(allowed) != len(body.allowed):
            raise HTTPException(422, "用途或字段不在场景范围内")
        return _policy(
            ContextStore(db, tenant).draft_policy(
                scene, dict(purpose=body.purpose, allowed=allowed), actor, body.token
            )
        )

    @router.post(PREFIX + "/rollback")
    def rollback(req: Request, scene: SceneName, body: _Attempt) -> Row:
        tenant, actor, _ = authorize(req, "operator")
        return _policy(
            ContextStore(db, tenant).rollback_policy(
                scene, body.version, actor, body.token
            )
        )

    @router.post(PREFIX + "/trial")
    def trial(req: Request, scene: SceneName, body: _Attempt) -> Row:
        tenant, _, _ = authorize(req, "operator")
        return _trial(db, tenant, scene, body, simulate)

    def check_trial(tenant: str, scene: str, version: str) -> ContextStore:
        storage = ContextStore(db, tenant)
        live = storage.active_policy(scene)
        with db.transaction(tenant) as tx:
            if not tx.one(
                "SELECT 1 AS ok FROM r3_trials WHERE tenant=? AND scene=? AND version=? "
                "AND base_version=? AND state='completed'",
                tenant,
                scene,
                version,
                live["version"] if live else "default",
            ):
                raise Conflict
        return storage

    @router.post(PREFIX + "/request")
    def request_change(req: Request, scene: SceneName, body: _Version) -> Row:
        tenant, actor, _ = authorize(req, "operator")
        storage = check_trial(tenant, scene, body.version)
        return _policy(storage.request_policy(scene, body.version, actor))

    @router.post(PREFIX + "/approve")
    def approve(req: Request, scene: SceneName, body: _Version) -> Row:
        tenant, actor, _ = authorize(req, "approver")
        storage = check_trial(tenant, scene, body.version)
        return _policy(storage.approve_policy(scene, body.version, actor))

    return router
