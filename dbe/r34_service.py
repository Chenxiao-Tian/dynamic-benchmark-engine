"""Isolated R3.4 assessment service. Durable simulation, with no outbound transport."""

from __future__ import annotations

import json
import os
import secrets
import time
from collections import Counter, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response

from probes.r34_examples import cases

from . import r34
from . import r34_ledger as ledger
from . import r34_orders as orders
from .api import accounts, authenticate
from .models import Closed
from .store import Conflict, Record, Store

ROOT = Path(__file__).resolve().parents[1] / "web"
API = "/api/r34"


class Empty(Closed):
    pass


def _admin(req: Request) -> None:
    if req.state.user.role != "admin":
        raise HTTPException(403, "admin required")


def _key(req: Request) -> str:
    return req.headers["idempotency-key"]


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        path = os.getenv("R34_DATABASE", ".local/r34.sqlite3")
        key = os.getenv("R34_SIGNING_KEY")
        users = accounts()
        if (users and not key) or (key is not None and (len(key) < 32 or key in users)):
            raise ValueError(
                "a separate R34_SIGNING_KEY of at least 32 characters is required"
            )
        db = Store(path, key.encode() if key else None)
        if db.pg and not users:
            raise ValueError("PostgreSQL requires configured accounts")
        ledger.install(db)
        app.state.db = db
        app.state.users = users
        app.state.counts = Counter()
        app.state.rates = {}
        app.state.rpm = int(os.getenv("DBE_RPM", "600"))
        if app.state.rpm <= 0:
            raise ValueError("invalid DBE_RPM")
        yield

    app = FastAPI(
        title="Dynamic Benchmark Engine R3.4",
        version="3.4.0-rc.1",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    @app.exception_handler(RequestValidationError)
    async def invalid(req: Request, err: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": "request violates schema"}, status_code=422)

    @app.middleware("http")
    async def guard(req: Request, call_next: Any) -> Response:
        start = time.monotonic()
        try:
            origin = req.headers.get("origin")
            if origin and (
                urlparse(origin).netloc != req.headers.get("host")
                or urlparse(origin).scheme != req.url.scheme
            ):
                raise HTTPException(403, "cross-origin request denied")
            if req.url.path.startswith("/api/") or req.url.path == "/metrics":
                user = authenticate(req, app.state.users)
                req.state.user = user
                if user.role == "viewer" and req.url.path != "/metrics":
                    raise HTTPException(403, "reviewer required")
                history = app.state.rates.setdefault(user.tenant, deque())
                while history and history[0] < start - 60:
                    history.popleft()
                if len(history) >= app.state.rpm:
                    raise HTTPException(429, "rate limited")
                history.append(start)
                if req.method == "POST":
                    if (
                        req.headers.get("transfer-encoding")
                        or not 1
                        <= int(req.headers.get("content-length", "0"))
                        <= 1000000
                    ):
                        raise HTTPException(413, "bounded JSON body required")
                    if (
                        req.headers.get("content-type", "").partition(";")[0].strip()
                        != "application/json"
                    ):
                        raise HTTPException(415, "JSON required")
                    key = req.headers.get("idempotency-key", "")
                    if not (
                        8 <= len(key) <= 128
                        and key.isascii()
                        and key.isprintable()
                        and key == key.strip()
                    ):
                        raise HTTPException(
                            400, "Idempotency-Key required (8..128 characters)"
                        )
                    json.loads(await req.body(), object_pairs_hook=r34.oracle._unique)
            resp = await call_next(req)
        except HTTPException as e:
            resp = JSONResponse({"detail": e.detail}, status_code=e.status_code)
        except Conflict:
            resp = JSONResponse(
                {"detail": "状态已变化或操作不可用，请刷新订单。"}, status_code=409
            )
        except LookupError:
            resp = JSONResponse({"detail": "record unavailable"}, status_code=404)
        except (ValueError, RecursionError, OverflowError):
            resp = JSONResponse(
                {"detail": "invalid input or failed validation"}, status_code=422
            )
        except Exception:
            resp = JSONResponse({"detail": "service unavailable"}, status_code=503)
        resp.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Request-ID": secrets.token_hex(12),
                "Content-Security-Policy": "default-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; form-action 'none'",
            }
        )
        if hasattr(req.state, "user"):
            app.state.counts[(req.state.user.tenant, resp.status_code)] += 1
        return resp

    @app.get("/healthz")
    def health() -> Record:
        return dict(status="ok", outbound=False)

    @app.get("/readyz")
    def check() -> Record:
        with app.state.db.transaction("health") as tx:
            for table in ("r34_heads", "r34_log", "r34_keys"):
                tx.execute("SELECT 1 FROM " + table + " WHERE 1=0")
        return dict(status="ready", outbound=False)

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics(req: Request) -> str:
        tenant = req.state.user.tenant
        return "r34_outbound_enabled 0\n" + "".join(
            f'r34_http_requests_total{{status="{code}"}} {n}\n'
            for (owner, code), n in sorted(app.state.counts.copy().items())
            if owner == tenant
        )

    @app.get("/r34")
    @app.get("/")
    def console() -> FileResponse:
        return FileResponse(ROOT / "r34.html")

    @app.get("/r34.js")
    def js() -> FileResponse:
        return FileResponse(ROOT / "r34.js", media_type="text/javascript")

    @app.get("/r34.css")
    def css() -> FileResponse:
        return FileResponse(ROOT / "r34.css", media_type="text/css")

    @app.get(API + "/schema")
    def schema(req: Request) -> Record:
        _admin(req)
        return app.openapi()

    @app.get(API + "/examples")
    def examples() -> Record:
        return dict(
            examples=[
                dict(
                    id=c["id"],
                    title=c["title"],
                    summary=c["summary"],
                    total=len(c["steps"]),
                )
                for c in cases()
            ]
        )

    @app.post(API + "/demo/{case_id}")
    def demo(req: Request, case_id: str, body: Empty) -> Record:
        with app.state.db.transaction(req.state.user.tenant, True) as tx:
            return orders.create(tx, _key(req), case_id=case_id)

    @app.post(API + "/orders")
    def create(req: Request, body: r34.Review) -> Record:
        _admin(req)
        with app.state.db.transaction(req.state.user.tenant, True) as tx:
            return orders.create(tx, _key(req), task=body)

    @app.get(API + "/orders/{order}")
    def read(req: Request, order: str) -> Record:
        with app.state.db.transaction(req.state.user.tenant) as tx:
            return orders.view(tx, order)

    @app.post(API + "/policies/publish")
    def publish(req: Request, body: orders.Publication) -> Record:
        _admin(req)
        with app.state.db.transaction(req.state.user.tenant, True) as tx:
            return orders.publish(tx, _key(req), body)

    def change(req: Request, order: str, action: str, body: orders.Revision) -> Record:
        if action in {"advance", "close"} and not order.startswith("d-"):
            _admin(req)
        with app.state.db.transaction(req.state.user.tenant, True) as tx:
            return orders.change(tx, order, action, _key(req), body)

    @app.post(API + "/orders/{order}/advance")
    def advance(req: Request, order: str, body: orders.Advance) -> Record:
        return change(req, order, "advance", body)

    @app.post(API + "/orders/{order}/queue")
    def queue(req: Request, order: str, body: orders.Submit) -> Record:
        return change(req, order, "queue", body)

    @app.post(API + "/orders/{order}/{action}")
    def act(
        req: Request,
        order: str,
        action: Literal["next", "queue-demo", "verify", "close"],
        body: orders.Revision,
    ) -> Record:
        return change(req, order, action, body)

    return app


app = create_app()
