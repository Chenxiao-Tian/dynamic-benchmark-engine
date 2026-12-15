"""Private loopback sandbox. Roles are synthetic switches, never production login."""

from __future__ import annotations

import argparse
import re
import secrets
from pathlib import Path
from time import monotonic
from typing import Any
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from .context_demo import catalog, fixture
from .context_flow import run, simulate
from .context_profiles import PROFILES, SceneName
from .context_receipts import (
    dispatch_local,
    enqueue_local,
    reconcile_local,
    service_message,
)
from .context_store import ContextStore
from .context_types import Demo, Variant
from .exam import freeze
from .merchant_portal import merchant_router
from .models import ID, Closed
from .r3_contract import snapshot
from .store import Conflict, Store
from .wire import digest

WEB = Path(__file__).resolve().parents[1] / "web"
ASSETS = {
    "merchant.css",
    "merchant.js",
    "consumer_demo.js",
    "consumer_demo.css",
    "pilot.css",
    "pilot.js",
    "mark.svg",
}
PAGES = {
    "operator": "/merchant",
    "approver": "/merchant",
    "reviewer": "/review",
    "consumer": "/consumer",
}
COOKIE = "totem_r3_local"
Row = dict[str, Any]


class Choice(Closed):
    scene: SceneName
    variant: Variant
    token: ID


def _mobile(db: ContextStore, actor: str, body: Choice, enabled: bool) -> str:
    x = fixture(Demo(scene=body.scene, variant=body.variant, count=1))
    if not enabled:
        return "当前为预览模式，未执行服务。"
    active = db.active_policy(body.scene)
    key = digest([db.tenant_id, actor, body.token])
    prior = db.current(key)
    stamp = snapshot(x.task)
    # Existing tasks may predate migration 007. Never bind a different choice
    # to one of those tokens, even on the first query after the upgrade.
    if prior and prior["snapshot_id"] != stamp:
        raise Conflict("choice changed")

    # A skipped event has no revision to store a request fingerprint on.
    # Reserve before running, without holding the write lock during service work.
    with db.db.transaction(db.tenant_id, True) as tx:
        token = tx.seal("r3.mobile.token", [actor, body.token])
        choice = tx.seal("r3.mobile.choice", [token, body.scene, body.variant, stamp])
        known = tx.one(
            "SELECT choice_hash FROM r3_mobile_requests WHERE tenant=? AND token_hash=?",
            tx.tenant,
            token,
        )
        if known and known["choice_hash"] != choice:
            raise Conflict("choice changed")
        if not active:
            return "该服务尚未在本地启用。"
        if not known:
            tx.execute(
                "INSERT INTO r3_mobile_requests (tenant,token_hash,choice_hash) VALUES (?,?,?)",
                tx.tenant,
                token,
                choice,
            )

    def receipt_message(result: Row, projection: dict[str, str] | None = None) -> str:
        if result["invalidated"]:
            return "安排已失效，请重新确认。"
        if result["status"] == "succeeded":
            if projection is not None:
                return service_message(body.scene, projection)
            return "本次安排已完成，无需重复提交。"
        return {
            "corrected": "本次安排已更正，请核对最新结果。",
            "failed": "本次安排执行失败，请重新确认需求。",
        }.get(result["status"], "正在确认进度，请稍后再查。")

    if prior:
        # Replays query the original receiver, never renew the decision.
        if prior["invalidated"] or prior["policy_version"] != active["version"]:
            return "安排已失效，请重新确认。"
        if prior["status"] == "ready":
            with db.db.transaction(db.tenant_id) as tx:
                row = tx.one(
                    "SELECT delivery_id FROM r3_outbox WHERE tenant=? AND task_id=? AND revision=?",
                    db.tenant_id,
                    key,
                    prior["revision"],
                )
            if row:
                return receipt_message(reconcile_local(db, row["delivery_id"]))
            return "正在确认进度，请稍后再查。"
        return "本次暂未执行，请确认当前需求。"
    outcome = run(x, tenant=db.tenant_id, task_id=key, event_id=body.token, storage=db)
    if outcome.permit is None:
        return {
            "unchanged": "安排没有变化。",
            "abstain": "暂时没有满足条件的安排，请确认可用信息。",
            "blocked": "条件已更新，本次未执行。",
        }.get(outcome.internal["status"], "请再确认这次的需求。")
    permit = outcome.permit
    if permit.binding.policy_version != active["version"]:
        raise Conflict("different policy")
    ticket = enqueue_local(db, permit, x.recheck_at, x.updates)
    result = dispatch_local(db, permit, ticket, x.recheck_at, x.updates)
    return receipt_message(result, permit.projection)


def create_app(path: str | None = None, *, allow_local: bool = False) -> FastAPI:
    path = path or ".local/r3/pilot.sqlite"
    if "://" in path:
        raise ValueError("local SQLite only")
    db = Store(path)
    db.migrate()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    sessions: dict[str, tuple[str, str, str, float]] = {}

    def identity(req: Request) -> tuple[str, str, str]:
        session = sessions.get(req.cookies.get(COOKIE, ""))
        if not session or session[3] <= monotonic():
            raise HTTPException(403, "请从本地入口选择角色")
        return (session[0], session[1], session[2])

    def access(req: Request, role: str) -> tuple[str, str]:
        tenant, actor, real = identity(req)
        if role != real:
            raise HTTPException(403, "当前角色无法查看此页面")
        return tenant, actor

    @app.exception_handler(RequestValidationError)
    async def invalid(req: Request, exc: RequestValidationError) -> Response:
        return JSONResponse({"detail": "请检查输入选项"}, 422)

    @app.middleware("http")
    async def guard(req: Request, call_next: Any) -> Response:
        host = req.headers.get("host", "")
        if (
            not re.fullmatch(
                r"(?:127\.0\.0\.1|localhost|testserver)(?::[0-9]{1,5})?", host
            )
            or not req.client
            or req.client.host not in {"127.0.0.1", "::1", "testclient"}
            or req.headers.get("sec-fetch-site", "same-origin")
            not in {"none", "same-origin"}
            or req.headers.get("origin", "http://" + host) != "http://" + host
        ):
            return Response(status_code=403)
        if req.method not in {"GET", "POST"}:
            return Response(status_code=405)
        if req.method == "POST":
            size = req.headers.get("content-length", "")
            if not size.isdecimal() or len(size) > 6 or int(size) > 16384:
                return Response(status_code=413)
            expected = (
                "application/x-www-form-urlencoded"
                if req.url.path == "/session"
                else "application/json"
            )
            if req.headers.get("content-type", "").split(";")[0] != expected:
                return Response(status_code=415)
        try:
            if req.url.path == "/merchant" and identity(req)[2] not in {
                "operator",
                "approver",
            }:
                return Response(status_code=403)
            response = await call_next(req)
        except HTTPException as exc:
            response = JSONResponse({"detail": "请重新选择角色"}, exc.status_code)
        except Conflict:
            response = JSONResponse({"detail": "状态发生变化，请重新确认"}, 409)
        except ValueError:
            response = JSONResponse({"detail": "请输入可识别的任务"}, 422)
        except Exception:
            response = JSONResponse({"detail": "本地服务暂不可用"}, 503)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "same-origin",
                "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
                "X-Content-Type-Options": "nosniff",
            }
        )
        return response

    @app.get("/")
    def home() -> FileResponse:
        return FileResponse(WEB / "pilot_home.html")

    @app.get("/assets/{name}")
    def asset(name: str) -> FileResponse:
        if name not in ASSETS:
            raise HTTPException(404)
        return FileResponse(WEB / name)

    @app.post("/session")
    async def signin(req: Request) -> Response:
        body = parse_qs(
            (await req.body()).decode(), strict_parsing=True, max_num_fields=2
        )
        role, tenant = body.get("role", [""])[0], body.get("tenant", [""])[0]
        if role not in PAGES or tenant not in {"demo", "north"}:
            raise HTTPException(403, "无此本地角色")
        sessions.pop(req.cookies.get(COOKIE, ""), None)
        while len(sessions) >= 128:
            sessions.pop(next(iter(sessions)))
        key = secrets.token_urlsafe(32)
        sessions[key] = (tenant, "pilot-" + role, role, monotonic() + 3600)
        res = RedirectResponse(PAGES[role], 303)
        res.set_cookie(COOKIE, key, httponly=True, max_age=3600, samesite="strict")
        return res

    @app.get("/review")
    def review_page(req: Request) -> FileResponse:
        access(req, "reviewer")
        return FileResponse(WEB / "pilot_review.html")

    @app.get("/consumer")
    def mobile_page(req: Request) -> FileResponse:
        access(req, "consumer")
        return FileResponse(WEB / "consumer_demo.html")

    @app.get("/api/r3/catalog")
    def scenarios(req: Request) -> Row:
        tenant, _ = access(req, "reviewer")
        return {
            **catalog(),
            "tenant": tenant,
            "labels": {s: p.labels for s, p in PROFILES.items()},
        }

    # A separate, read-only extension keeps the archived R3.1 schema intact.
    @app.post("/api/r32/exam", include_in_schema=False)
    def paper_only(req: Request, body: Demo) -> Row:
        tenant, _ = access(req, "reviewer")
        active = ContextStore(db, tenant).active_policy(body.scene)
        policy = (
            dict(scene=body.scene, version=active["version"], **active["config"])
            if active
            else None
        )
        started = monotonic()
        exam = freeze(fixture(body, include_candidates=False).task, policy=policy)
        row = exam.inspect()
        return dict(
            **row["diagnostics"],
            trigger=row["trigger"],
            status=row["status"],
            reason=row["reason"],
            policy_version=row["policy"]["version"],
            exam_id=exam.exam_id,
            rubric=exam.rubric(),
            elapsed_ms=round((monotonic() - started) * 1000),
            provider_calls=0,
        )

    @app.post("/api/r3/review")
    def preview(req: Request, body: Demo) -> Row:
        tenant, _ = access(req, "reviewer")
        active = ContextStore(db, tenant).active_policy(body.scene)
        policy = (
            dict(scene=body.scene, version=active["version"], **active["config"])
            if active
            else None
        )
        result = run(fixture(body), tenant=tenant, policy=policy).internal
        if (
            result["status"] == "ready"
            and body.variant in {"update", "switch"}
            and body.confirmed is None
        ):
            initial = run(
                fixture(Demo(scene=body.scene, variant="base", count=body.count)),
                tenant=tenant,
                policy=policy,
            ).internal
            if initial["status"] == "ready":
                result["baseline"] = {
                    k: v
                    for k, v in initial["preview"].items()
                    if k in result["preview"]
                }
        return result

    @app.post("/api/r3/consume")
    def consume(req: Request, body: Choice) -> dict[str, str]:
        tenant, actor = access(req, "consumer")
        return {"message": _mobile(ContextStore(db, tenant), actor, body, allow_local)}

    app.include_router(merchant_router(db, identity, simulate))
    return app


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--local-receiver",
        action="store_true",
        help="allow the in-process synthetic receiver for approved demo policies",
    )
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--database", default=".local/r3/pilot.sqlite")
    args = parser.parse_args()
    uvicorn.run(
        create_app(args.database, allow_local=args.local_receiver),
        host="127.0.0.1",
        port=args.port,
        access_log=False,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
