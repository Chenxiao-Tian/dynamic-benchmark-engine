"""Opt-in R3.2 ASGI merchant boundary for an isolated synthetic store.

Only the trusted parent app can populate GRANT_SCOPE. There is no public login,
role picker, public app instance, receiver, or raw Context input in this module.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from time import time
from typing import Any, Literal, NamedTuple
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import ConfigDict, Field, ValidationError

from .context_flow import simulate
from .context_profiles import PROFILES, SceneName
from .merchant_portal import PREFIX, _stored_report, merchant_router
from .models import ID, Closed
from .store import Conflict, Store, Tx, digest, encode

GRANT_SCOPE = "dbe.merchant.grant"
_ACTIONS = ("draft", "trial", "request", "approve", "rollback")
_ROUTES = {PREFIX, *(PREFIX + "/" + name for name in _ACTIONS)}
_PATH = re.compile(r"/api/r3/merchant/([a-z]+)(?:/([a-z]+)(?:/([\w.\-]+))?)?")
_SELF_ASSERTED = {
    "x-" + prefix + field
    for prefix in ("", "test-", "dbe-", "merchant-")
    for field in ("actor", "actor-id", "tenant", "tenant-id", "role", "user-id")
}


class MerchantGrant(Closed):
    """Request-local identity after host authentication and entitlement checks."""

    model_config = ConfigDict(frozen=True, revalidate_instances="always")
    audience: Literal["dbe.merchant.synthetic"]
    tenant: ID
    actor: ID
    role: Literal["operator", "approver"]
    scenes: tuple[SceneName, ...] = Field(min_length=1, max_length=len(PROFILES))
    not_before: int
    expires_at: int

    def valid(self) -> bool:
        return (
            self.not_before <= time() < self.expires_at
            and self.tenant != "__migrations__"
        )


class _Call(NamedTuple):
    grant: MerchantGrant
    scene: str
    action: str
    version: str | None
    engine: str


_bound: ContextVar[_Call | None] = ContextVar("merchant_request", default=None)


def _engine_tag() -> str:
    """Conservative local source identity, captured once when the app is built."""
    root = Path(__file__).resolve().parent
    return digest(
        {
            str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for pattern in ("*.py", "data/*.json", "migrations/*.sql")
            for path in root.glob(pattern)
        }
    )


def _evidence(tx: Tx, scene: str, version: str) -> dict[str, Any] | None:
    return tx.one(
        """SELECT p.config,p.base_version,p.approver,p.requester,p.creator,p.status,
                  t.results,t.token,base.config AS prior_config
           FROM r3_policies p JOIN r3_trials t
           ON p.tenant=t.tenant AND p.scene=t.scene AND p.version=t.version
           AND COALESCE(p.base_version,'default')=t.base_version
           LEFT JOIN r3_policies base ON p.tenant=base.tenant AND p.scene=base.scene
           AND p.base_version=base.version
           WHERE p.tenant=? AND p.scene=? AND p.version=? AND t.state='completed'""",
        tx.tenant,
        scene,
        version,
    )


def _trial_seal(tx: Tx, call: _Call, row: dict[str, Any]) -> str:
    return tx.seal(
        "r32.merchant.trial",
        [
            call.engine,
            call.scene,
            call.version,
            row["base_version"],
            row["prior_config"],
            row["config"],
            row["token"],
            _stored_report(row["results"]),
        ],
    )


class MerchantStore(Store):
    """Commit audit and domain writes together, including on the trial finish path."""

    @contextmanager
    def transaction(self, tenant: str, write: bool = False) -> Iterator[Tx]:
        binding = _bound.get()
        if binding and (binding.grant.tenant != tenant or not binding.grant.valid()):
            raise HTTPException(403)
        with super().transaction(tenant, write) as tx:
            # Seal only a running -> completed transition. A replay must never
            # silently attest old results with the current engine fingerprint.
            running = None
            if binding and write and binding.action == "trial":
                running = tx.one(
                    "SELECT token FROM r3_trials WHERE tenant=? AND scene=? AND version=? AND state='running'",
                    tenant,
                    binding.scene,
                    binding.version,
                )
            yield tx
            if binding:
                grant, scene, action, version, _ = binding
                if not grant.valid():
                    raise HTTPException(403)
                if write:
                    reason = scene + "." + grant.role
                    if running and version:
                        row = _evidence(tx, scene, version)
                        if row and row["token"] == running["token"]:
                            result = json.loads(row["results"])
                            result["_host"] = _trial_seal(tx, binding, row)
                            tx.execute(
                                "UPDATE r3_trials SET results=? WHERE tenant=? AND scene=? AND token=?",
                                encode(result),
                                tenant,
                                scene,
                                row["token"],
                            )
                    if action in {"request", "approve"}:
                        if not version:
                            raise Conflict
                        status = "requested" if action == "request" else "approved"
                        _checked_config(tx, binding, status)
                        reason += "." + version
                    tx.log(
                        "merchant.host." + action,
                        tx.seal("r3.actor", grant.actor),
                        reason,
                    )


def _identity(req: Request) -> tuple[str, str, str]:
    bound = _bound.get()
    if not bound or bound.scene != req.path_params["scene"] or not bound.grant.valid():
        raise HTTPException(403)
    grant = bound.grant
    return grant.tenant, grant.actor, grant.role


def _checked_config(tx: Tx, call: _Call, status: str) -> dict[str, Any]:
    """Check pinned trial in the same transaction as promotion or lookup."""
    scene, version = call.scene, call.version
    if not version or version == "default":
        raise Conflict
    row = _evidence(tx, scene, version)
    if not row or row["status"] != status or not row["requester"]:
        raise Conflict
    stored = json.loads(row["results"]).get("_host")
    if not isinstance(stored, str) or not hmac.compare_digest(
        stored, _trial_seal(tx, call, row)
    ):
        raise Conflict
    if status == "approved" and (
        not row["approver"] or row["approver"] in (row["requester"], row["creator"])
    ):
        raise Conflict
    report = _stored_report(row["results"])
    config = json.loads(row["config"])
    profile = PROFILES[scene]
    allowed = [k for k in profile.labels if k in config["allowed"]]
    if (
        report["version"] != version
        or report["base_version"] != (row["base_version"] or "default")
        or config["purpose"] != profile.purpose
        or not allowed
        or allowed != config["allowed"]
    ):
        raise Conflict
    for arm in ("control", "candidate"):
        stats = report[arm]
        counts = stats["counts"]
        if (
            any(
                type(n) is not int or n < 0
                for n in [
                    *counts.values(),
                    stats["complete"],
                    stats["missing"],
                    stats["n"],
                    stats["unassessed"],
                ]
            )
            or sum(counts.values()) != stats["n"]
            or stats["complete"] + stats["missing"] != counts["ready"]
            or stats["unassessed"] != stats["n"]
            or not math.isfinite(stats["mean_ms"])
            or stats["mean_ms"] < 0
        ):
            raise Conflict
    return {
        "mode": "synthetic_only",
        "scene": scene,
        "version": version,
        "purpose": profile.purpose,
        "allowed": allowed,
    }


def _response(code: int) -> Response:
    return JSONResponse(
        {
            "detail": {
                401: "需要宿主认证",
                403: "当前身份或请求来源无权操作",
                404: "接口或版本不可用",
                405: "请求方法不支持",
                409: "版本、试跑状态或审批身份冲突",
                413: "请求过大",
                415: "仅接受 JSON",
                422: "请检查场景和输入字段",
            }.get(code, "服务暂不可用")
        },
        code,
    )


def create_merchant_app(db: MerchantStore, *, origin: str) -> FastAPI:
    """Mount explicitly on a trusted ASGI host, using a dedicated migrated DB."""
    target = urlsplit(origin)
    if (
        not isinstance(db, MerchantStore)
        or not target.hostname
        or target.username is not None
        or origin != f"{target.scheme}://{target.netloc}"
        or not (
            target.scheme == "https"
            or (
                target.scheme == "http"
                and target.hostname in {"localhost", "127.0.0.1"}
            )
        )
    ):
        raise ValueError("dedicated MerchantStore and explicit host origin required")

    engine = _engine_tag()
    app = FastAPI(
        docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False
    )
    router = merchant_router(db, _identity, simulate)
    router.routes[:] = [
        r for r in router.routes if isinstance(r, APIRoute) and r.path in _ROUTES
    ]
    app.include_router(router)

    @app.get(PREFIX + "/approved/{version}")
    def approved(req: Request, scene: SceneName, version: ID) -> dict[str, Any]:
        tenant, _, _ = _identity(req)
        with db.transaction(tenant) as tx:
            return _checked_config(
                tx,
                _Call(req.scope[GRANT_SCOPE], scene, "approved", version, engine),
                "approved",
            )

    async def handle(req: Request, call_next: Any) -> Response:
        path = req.scope["path"].removeprefix(req.scope.get("root_path", ""))
        match = _PATH.fullmatch(path)
        if not match:
            return _response(404)
        scene, operation, version = match.groups()
        if (
            scene not in PROFILES
            or operation not in (None, "approved", *_ACTIONS)
            or bool(version) != (operation == "approved")
        ):
            return _response(404)
        write = operation in _ACTIONS
        if req.method != ("POST" if write else "GET"):
            return _response(405)
        raw = req.scope.get(GRANT_SCOPE)
        if not isinstance(raw, MerchantGrant):
            return _response(401)
        try:
            grant = MerchantGrant.model_validate(raw)
        except ValidationError:
            return _response(403)
        origins = req.headers.getlist("origin")
        if (
            not grant.valid()
            or scene not in grant.scenes
            or (
                write
                and grant.role != ("approver" if operation == "approve" else "operator")
            )
            or req.scope.get("query_string")
            or _SELF_ASSERTED.intersection(req.headers.keys())
            or ((write or origins) and origins != [origin])
            or req.headers.get("sec-fetch-site", "same-origin") != "same-origin"
        ):
            return _response(403)
        if write:
            lengths = req.headers.getlist("content-length")
            if (
                len(lengths) != 1
                or not re.fullmatch("[0-9]{1,5}", lengths[0])
                or int(lengths[0]) > 4096
            ):
                return _response(413)
            if (
                req.headers.get("content-type", "").split(";")[0].strip().lower()
                != "application/json"
            ):
                return _response(415)
            # Bound actual bytes as well as the declared size before JSON decoding.
            if len(await req.body()) != int(lengths[0]):
                return _response(413)
            if operation in {"request", "approve", "trial"}:
                try:
                    raw_body = await req.json()
                except (ValueError, RecursionError):
                    return _response(422)
                if not isinstance(raw_body, dict) or not isinstance(
                    raw_body.get("version"), str
                ):
                    return _response(422)
                version = raw_body["version"]
        token = _bound.set(
            _Call(grant, scene, operation or "dashboard", version, engine)
        )
        try:
            reply = await call_next(req)
            if reply.status_code != 200:
                return _response(reply.status_code)
            return reply
        finally:
            _bound.reset(token)

    @app.middleware("http")
    async def boundary(req: Request, call_next: Any) -> Response:
        try:
            result = await handle(req, call_next)
        except Conflict:
            result = _response(409)
        except Exception:
            result = _response(503)
        result.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "X-DBE-Mode": "synthetic-only",
                "Referrer-Policy": "no-referrer",
            }
        )
        return result

    return app
