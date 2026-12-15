"""Authenticated, versioned examiner control plane. The public SUT is a separate application."""

from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
import time
from collections import Counter, deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from . import context, context_demo, grants, oracle, runtime, scenarios
from .context_feedback import ReviewBatch, assess
from .context_types import Demo, Preview, Task
from .models import ID, Closed, EvaluationSpec, Observation, Scenario, Time
from .research import research_snapshot
from .store import Conflict, Record, Store, Tx, digest, encode
from .worker import process, worker

PREFIX = "/api/v1"
log = logging.getLogger("dbe.api")


class Spec(EvaluationSpec):
    scenario: Scenario


class Source(Closed):
    scenario: Scenario


class Composition(Source):
    components: list[ID] = Field(max_length=32)


class View(Source):
    at: Time
    valid_at: Time | None = None


class Start(Closed):
    release_id: ID
    candidate: ID
    mode: Literal["snapshot", "push", "pull"] = "snapshot"
    only: ID | None = None


class Alias(Closed):
    name: ID
    adapter: ID


class Review(Closed):
    scenario_id: ID
    item: ID
    decision: Literal["reject", "reviewed"]
    reason: str = Field(min_length=1, max_length=500)


class Page(Closed):
    limit: int = Field(50, ge=1, le=100, strict=False)
    offset: int = Field(0, ge=0, strict=False)


class User(Closed):
    tenant: ID
    role: Literal["admin", "reviewer", "viewer"]


def accounts() -> dict[str, User]:
    tokens = os.getenv("DBE_TOKENS")
    if not tokens:
        return {}
    data = json.loads(tokens)
    if (
        not isinstance(data, dict)
        or not data
        or any(len(k) < 16 or not k.isascii() for k in data)
    ):
        raise ValueError(
            "DBE_TOKENS requires one or more opaque tokens, minimum 16 ASCII characters"
        )
    return {k: User.model_validate(v) for k, v in data.items()}


def authenticate(req: Request, tokens: dict[str, User]) -> User:
    auth = req.headers.get("Authorization", "")
    if tokens:
        for token, user in tokens.items():
            if auth.isascii() and hmac.compare_digest(auth, "Bearer " + token):
                return user
        raise HTTPException(401, "bearer token required")
    # Trusted loopback demo only. TestClient uses a non-IP testserver pair.
    host = req.url.hostname
    client = req.client.host if req.client else ""
    local = host in {"127.0.0.1", "::1", "localhost"} and client in {"127.0.0.1", "::1"}
    if not local and (host, client) != ("testserver", "testclient"):
        raise HTTPException(403, "configure authenticated access")
    if auth:
        raise HTTPException(401, "unrecognized credential")
    return User(tenant="demo", role="reviewer")


def _checked(release: Record, key: bytes) -> Record:
    from .engine import verify

    if not verify(release, key):
        raise Conflict("release signature mismatch")
    return release


def _build(spec: Spec) -> Record:
    from .engine import build

    data = spec.model_dump()
    scenario = scenarios.compile_scenario(data.pop("scenario"))
    return build(scenario, **data)


def _publish(tx: Tx, bundle: Record, spec: Spec) -> Record:
    from .engine import sign

    if not bundle["tasks"] or not all(
        t["validation"]["passed"] is True for t in bundle["tasks"]
    ):
        raise Conflict("validation incomplete")
    release = _checked(sign(bundle, tx.key), tx.key)
    return tx.publish(release, spec.strategy, spec.detector)


def _seed(store: Store, tenant: str) -> None:
    with store.transaction(tenant) as tx:
        if tx.audit(1):
            return
    spec = Spec.model_validate({"scenario": scenarios.dinner()})
    bundle = _build(spec)
    with store.transaction(tenant, True) as tx:
        if tx.audit(1):
            return
        summary = _publish(tx, bundle, spec)
        for adapter in ("rule", "latest", "keyword", "miss_partial"):
            tx.enqueue(summary["id"], adapter, adapter)
    for _ in range(4):
        process(store, tenant, "initial-demo")


def _scope(req: Request, tx: Tx, payload: Any = None) -> str:
    """Resolve server-side ownership before any cached response or historical read."""
    args = req.path_params
    if "jid" in args:
        return grants.job_scope(tx, args["jid"])
    if "rid" in args:
        return grants.release_scope(tx, args["rid"])
    if "sid" in args:
        if req.method == "DELETE":
            return tx.seal("processing", args["sid"])
        return grants.enforce(tx, args["sid"])
    if isinstance(payload, dict):
        if "scenario" in payload:
            return grants.enforce(tx, payload["scenario"]["id"])
        if "scenario_id" in payload:
            return grants.enforce(tx, payload["scenario_id"])
        if "release_id" in payload:
            return grants.release_scope(tx, payload["release_id"])
        if "id" in payload:
            return grants.enforce(tx, payload["id"])
    return ""


def mutate(req: Request, payload: Any, fn: Callable[[Tx], Any]) -> Any:
    token = req.headers.get("Idempotency-Key")
    if token and len(token) > 128:
        raise HTTPException(400, "key too long")
    with req.app.state.store.transaction(req.state.user.tenant, True) as tx:
        scope = _scope(req, tx, payload)
        return tx.once(
            token, [req.method, req.url.path, payload], lambda: fn(tx), scope=scope
        )


def read(req: Request, fn: Callable[[Tx], Any]) -> Any:
    with req.app.state.store.transaction(req.state.user.tenant) as tx:
        _scope(req, tx)
        return fn(tx)


def check_input(req: Request, scenario: Scenario) -> None:
    read(req, lambda tx: grants.enforce(tx, scenario.id))


def _pairs(pairs: list[tuple[str, Any]]) -> Record:
    result: Record = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate key")
        result[k] = v
    return result


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        path = os.getenv("DBE_DATABASE", ".local/dbe.sqlite3")
        key = os.getenv("DBE_SIGNING_KEY")
        users = accounts()
        store = Store(path, key.encode() if key else None)
        if store.pg and not users:
            raise ValueError("PostgreSQL mode requires DBE_TOKENS")
        store.migrate()
        app.state.store = store
        app.state.users = users
        app.state.counters = Counter()
        app.state.rates = {}
        tenants = sorted({u.tenant for u in users.values()} or {"demo"})
        if "DBE_WORKER_TENANTS" in os.environ:
            from .deploy_worker import check_tenants

            check_tenants(tenants)
        from .experiments import acceptance

        try:
            app.state.gate = acceptance()
        except Exception as exc:  # noqa: BLE001 - never publish if a gate throws
            app.state.gate = {"passed": False, "reason": "acceptance_error"}
            log.error(
                encode({"event": "acceptance_error", "class": type(exc).__name__})
            )
        app.state.eligible = app.state.gate.get("passed") is True
        if app.state.eligible and os.getenv("DBE_SEED", "1") == "1":
            for tenant in tenants:
                _seed(store, tenant)
        wake = app.state.wake = Event()
        stop = Event()
        thread = Thread(target=worker, args=(store, tenants, stop, wake), daemon=True)
        app.state.thread = thread
        app.state.enabled = app.state.eligible and os.getenv("DBE_WORKER", "1") == "1"
        if app.state.enabled:
            thread.start()
        try:
            yield
        finally:
            stop.set()
            wake.set()
            if thread.is_alive():
                thread.join(timeout=3)

    app = FastAPI(
        title="Dynamic Benchmark Engine · Control", version="1.0.0", lifespan=lifespan
    )
    router = APIRouter(prefix=PREFIX)

    @app.middleware("http")
    async def guard(req: Request, call_next: Any) -> Response:
        trace = secrets.token_hex(16)
        begin = time.monotonic()
        path = req.url.path
        try:
            origin = req.headers.get("origin")
            if origin and urlparse(origin).netloc != req.headers.get("host"):
                raise HTTPException(403, "cross-origin request denied")
            if path.startswith("/api/") or path == "/metrics":
                req.state.user = user = authenticate(req, app.state.users)
                if user.role == "viewer" and path not in (
                    PREFIX + "/bootstrap",
                    "/metrics",
                ):
                    raise HTTPException(403, "reviewer privileges required")
                bucket = app.state.rates.setdefault(user.tenant, deque())
                while bucket and bucket[0] < begin - 60:
                    bucket.popleft()
                if len(bucket) >= int(os.getenv("DBE_RPM", "600")):
                    raise HTTPException(429, "request rate exceeded")
                bucket.append(begin)
                if req.method == "POST":
                    if (
                        req.headers.get("transfer-encoding")
                        or int(req.headers.get("content-length", "0")) > 1_000_000
                    ):
                        raise HTTPException(413, "request too large")
                    data = await req.body()
                    if data:
                        if (
                            req.headers.get("content-type", "").split(";")[0].strip()
                            != "application/json"
                        ):
                            raise HTTPException(415, "JSON required")
                        json.loads(data, object_pairs_hook=_pairs)
            response = await call_next(req)
        except HTTPException as exc:
            response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        except (ValueError, RecursionError):
            response = JSONResponse(
                {"detail": "invalid input or failed validation"}, status_code=422
            )
        except LookupError:
            response = JSONResponse({"detail": "record unavailable"}, status_code=404)
        except Conflict as exc:
            response = JSONResponse({"detail": str(exc)}, status_code=409)
        except Exception as exc:  # noqa: BLE001 - isolation boundary, redact traceback
            log.error(encode({"trace": trace, "error": type(exc).__name__}))
            response = JSONResponse({"detail": "service error"}, status_code=500)
        response.headers["X-Request-ID"] = trace
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        if path not in {"/docs", "/redoc"}:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; frame-ancestors 'none'; object-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data:"
            )
        if hasattr(req.state, "user"):
            app.state.counters[(req.state.user.tenant, response.status_code)] += 1
        log.info(
            encode(
                {
                    "trace": trace,
                    "operation": getattr(req.scope.get("route"), "name", "asset"),
                    "status": response.status_code,
                    "ms": round(1000 * (time.monotonic() - begin), 1),
                }
            )
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(req: Request, exc: RequestValidationError) -> JSONResponse:
        # Validation diagnostics must never echo raw observations, including invalid keys.
        return JSONResponse({"detail": "request violates schema"}, status_code=422)

    @app.get("/healthz")
    def health() -> Record:
        return {"status": "ok"}

    def gate_required() -> None:
        if not app.state.eligible:
            raise HTTPException(503, "dynamic generation gate failed")

    @app.get("/readyz")
    def ready() -> Record:
        gate_required()
        with app.state.store.transaction("health") as tx:
            tx.execute("SELECT 1")
        if app.state.enabled and not app.state.thread.is_alive():
            raise HTTPException(503, "worker offline")
        return {"status": "ready"}

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics(req: Request) -> str:
        tenant = req.state.user.tenant
        queue = read(req, lambda tx: tx.queue_metrics())
        lines = [
            f"dbe_worker_up {int(app.state.thread.is_alive())}",
            f"dbe_embedded_worker_enabled {int(app.state.enabled)}",
            f"dbe_processing_pending {queue['pending']}",
            f"dbe_oldest_queued_seconds {queue['wait']}",
        ]
        lines += [
            f'dbe_requests_total{{status="{code}"}} {total}'
            for (t, code), total in list(app.state.counters.items())
            if t == tenant
        ]
        for state in ("queued", "running", "completed", "failed", "cancelled", "dead"):
            count = queue["counts"].get(state, 0)
            lines.append(f'dbe_jobs{{status="{state}"}} {count}')
        return "\n".join(lines) + "\n"

    @router.get("/bootstrap")
    def bootstrap(req: Request) -> Record:
        user = req.state.user
        with app.state.store.transaction(user.tenant) as tx:
            common = {
                "tenant": user.tenant,
                "role": user.role,
                "overview": tx.overview(),
            }
            if user.role == "viewer":
                return dict(
                    **common,
                    scenarios=[],
                    recipes=[],
                    components=[],
                    runs=[],
                    releases=[],
                    audit=[],
                    candidates=[],
                    defects=[],
                )
            aliases = tx.aliases()
            return dict(
                **common,
                **research_snapshot(),
                scenarios=tx.scenarios(),
                recipes=scenarios.recipes(),
                components=scenarios.components(),
                runs=tx.jobs(12),
                releases=tx.releases(),
                audit=tx.audit(),
                candidates=[
                    a
                    for a in runtime.names() + list(aliases)
                    if aliases.get(a, a) != "http"
                    or (app.state.users and os.getenv("DBE_SUT_URL"))
                ],
                defects=runtime.defects(),
            )

    @router.get("/context/catalog")
    def context_catalog() -> Record:
        """Approved, synthetic internal use cases."""
        return context_demo.catalog()

    @router.post("/context/feedback")
    def context_feedback(batch: ReviewBatch) -> Record:
        """Score independent labels after the decision. Never updates a live policy."""
        return assess(batch)

    @router.post("/context/demo")
    def context_example(req: Request, body: Demo) -> Record:
        """Run a synthetic task without sending a Context or saving raw content."""
        gate_required()
        review = context_demo.fixture(body)
        read(req, lambda tx: grants.enforce(tx, review.task.entity))
        outcome = context.evaluate(review)
        read(req, lambda tx: grants.enforce(tx, review.task.entity))
        return dict(outcome, variant=body.variant, mode="synthetic_preview")

    @router.post("/context/plan")
    def context_plan(req: Request, task: Task) -> Record:
        """Select and validate the exam independently of all candidate inputs."""
        gate_required()
        read(req, lambda tx: grants.enforce(tx, task.entity))
        result = context.prepare(task)
        read(req, lambda tx: grants.enforce(tx, task.entity))
        return dict(result, mode="review_only")

    @router.post("/context/preview")
    def context_preview(req: Request, body: Preview) -> Record:
        """Rebuild from a supplied scope, score and recheck. No live dispatch."""
        gate_required()
        read(req, lambda tx: grants.enforce(tx, body.task.entity))
        result = context.evaluate(body)
        read(req, lambda tx: grants.enforce(tx, body.task.entity))
        return dict(result, mode="review_only")

    @router.post("/preview")
    def preview(req: Request, spec: Spec) -> Record:
        check_input(req, spec.scenario)
        return _build(spec)

    @router.post("/compose")
    def compose(req: Request, spec: Composition) -> Scenario:
        check_input(req, spec.scenario)
        return Scenario.model_validate(
            scenarios.compose(spec.scenario.model_dump(), spec.components)
        )

    @router.post("/view")
    def view(req: Request, spec: View) -> Record:
        check_input(req, spec.scenario)
        args = spec.scenario.model_dump(), spec.at, spec.valid_at or spec.at
        return {
            "observations": oracle.visible(*args),
            "reference": oracle.reference(*args),
        }

    @router.get("/scenarios")
    def list_scenarios(req: Request, page: Annotated[Page, Query()]) -> list[Record]:
        return read(req, lambda tx: tx.scenarios(page.limit, page.offset))

    @router.post("/scenarios")
    def save_scenario(req: Request, body: Scenario) -> Record:
        check_input(req, body)
        scenario = scenarios.compile_scenario(body.model_dump())

        def save(tx: Tx) -> Record:
            tx.save(scenario)
            return scenario

        return mutate(req, scenario, save)

    @router.get("/scenarios/{sid}")
    def get_scenario(req: Request, sid: ID, revision: int | None = None) -> Record:
        return read(req, lambda tx: tx.scenario(sid, revision))

    @router.get("/scenarios/{sid}/versions")
    def versions(req: Request, sid: ID, page: Annotated[Page, Query()]) -> list[Record]:
        return read(
            req,
            lambda tx: tx.all(
                "SELECT revision,created_at,digest FROM scenarios WHERE tenant=? AND id=? ORDER BY revision DESC LIMIT ? OFFSET ?",
                tx.tenant,
                sid,
                page.limit,
                page.offset,
            ),
        )

    def admin(req: Request) -> None:
        if req.state.user.role != "admin":
            raise HTTPException(403, "admin required")

    @router.post("/scenarios/{sid}/stop-processing")
    def stop_processing(req: Request, sid: ID, body: grants.Stop) -> Record:
        admin(req)
        with req.app.state.store.transaction(req.state.user.tenant, True) as tx:
            return grants.stop(tx, sid, body)

    @router.get("/processing-stops/{scope}")
    def processing_state(req: Request, scope: ID) -> Record:
        admin(req)
        return read(req, lambda tx: grants.status(tx, scope))

    @router.post("/processing-stops/{scope}/receipts")
    def receipt(req: Request, scope: ID, body: grants.Receipt) -> Record:
        admin(req)
        with req.app.state.store.transaction(req.state.user.tenant, True) as tx:
            return grants.acknowledge(tx, scope, body)

    @router.delete("/scenarios/{sid}")
    def delete(req: Request, sid: ID) -> Record:
        admin(req)
        cutoff = datetime.now(UTC) - timedelta(
            days=max(0, int(os.getenv("DBE_RETENTION_DAYS", "30")))
        )
        return mutate(req, {}, lambda tx: tx.purge(sid, cutoff.isoformat()))

    @router.post("/scenarios/{sid}/observations")
    def append(req: Request, sid: ID, obs: Observation) -> Record:
        def add(tx: Tx) -> Record:
            s = tx.scenario(sid)
            for delivery in s["observations"]:
                if delivery["id"] == obs.id:
                    if delivery == obs.model_dump():
                        return s
                    raise Conflict("delivery collision")
            s["observations"].append(obs.model_dump())
            edited = scenarios.compile_scenario(Scenario.model_validate(s).model_dump())
            tx.save(edited)
            return edited

        return mutate(req, obs.model_dump(), add)

    @router.get("/scenarios/{sid}/changes")
    def changes(req: Request, sid: ID) -> list[Record]:
        from .detect import detect

        return detect(read(req, lambda tx: tx.scenario(sid)))

    @router.post("/releases")
    def publish(req: Request, spec: Spec) -> Record:
        gate_required()
        check_input(req, spec.scenario)
        bundle = _build(spec)
        return mutate(req, spec.model_dump(), lambda tx: _publish(tx, bundle, spec))

    @router.get("/releases")
    def releases(req: Request, page: Annotated[Page, Query()]) -> list[Record]:
        return read(req, lambda tx: tx.releases(page.limit, page.offset))

    @router.get("/releases/compare")
    def compare(req: Request, left: ID, right: ID) -> Record:
        def compare_sets(tx: Tx) -> Record:
            def items(rid: str) -> dict[str, str]:
                grants.release_scope(tx, rid)
                release = _checked(tx.release(rid), tx.key)
                return {
                    t["id"]: digest(t["reference"]) for t in release["bundle"]["tasks"]
                }

            a, b = items(left), items(right)
            return {
                "added": sorted(b.keys() - a.keys()),
                "removed": sorted(a.keys() - b.keys()),
                "changed": sorted(k for k in a.keys() & b.keys() if a[k] != b[k]),
            }

        return read(req, compare_sets)

    @router.get("/releases/{rid}")
    def get_release(req: Request, rid: ID) -> Record:
        return read(
            req, lambda tx: {**tx.summary(rid), **_checked(tx.release(rid), tx.key)}
        )

    @router.get("/releases/{rid}/export")
    def export_release(req: Request, rid: ID) -> Response:
        record = read(req, lambda tx: _checked(tx.release(rid), tx.key))
        return JSONResponse(
            record,
            headers={"Content-Disposition": 'attachment; filename="release.json"'},
        )

    @router.post("/releases/{rid}/revise")
    def revise(req: Request, rid: ID, spec: Source) -> Record:
        check_input(req, spec.scenario)
        from .engine import revise as rebuild

        bundle = read(req, lambda tx: _checked(tx.release(rid), tx.key)["bundle"])
        return rebuild(bundle, spec.scenario.model_dump())

    @router.post("/releases/{rid}/withdraw")
    def withdraw(req: Request, rid: ID) -> Record:
        return mutate(req, {}, lambda tx: tx.transition(rid, False))

    @router.post("/releases/{rid}/rollback")
    def rollback(req: Request, rid: ID) -> Record:
        gate_required()

        def restore(tx: Tx) -> Record:
            _checked(tx.release(rid), tx.key)
            return tx.transition(rid, True)

        return mutate(req, {}, restore)

    @router.post("/reviews")
    def review(req: Request, body: Review) -> Record:
        return mutate(
            req,
            body.model_dump(),
            lambda tx: tx.review(
                body.scenario_id, body.item, body.decision, body.reason
            ),
        )

    @router.post("/candidates")
    def register(req: Request, body: Alias) -> Record:
        def add(tx: Tx) -> Record:
            if (
                body.adapter not in runtime.names()
                or body.name in runtime.names()
                or body.name in tx.aliases()
            ):
                raise Conflict("invalid adapter or duplicate alias")
            tx.execute(
                "INSERT INTO registrations VALUES (?,?,?)",
                tx.tenant,
                body.name,
                body.adapter,
            )
            tx.log("candidate.register", body.name, body.adapter)
            return body.model_dump()

        return mutate(req, body.model_dump(), add)

    @router.post("/runs")
    def start(req: Request, body: Start) -> Record:
        gate_required()

        def enqueue(tx: Tx) -> Record:
            adapter = tx.aliases().get(body.candidate, body.candidate)
            if adapter not in runtime.names():
                raise Conflict("unregistered implementation")
            if adapter == "http" and (
                not app.state.users or not os.getenv("DBE_SUT_URL")
            ):
                raise Conflict("external service requires control-plane credentials")
            _checked(tx.release(body.release_id, active=True), tx.key)
            return tx.enqueue(
                body.release_id, body.candidate, adapter, body.mode, body.only
            )

        job = mutate(req, body.model_dump(), enqueue)
        app.state.wake.set()
        return job

    @router.get("/runs")
    def runs(req: Request, page: Annotated[Page, Query()]) -> list[Record]:
        return read(req, lambda tx: tx.jobs(page.limit, page.offset))

    @router.get("/runs/{jid}")
    def run_state(req: Request, jid: ID) -> Record:
        return read(req, lambda tx: tx.job(jid))

    @router.get("/runs/{jid}/checkpoints")
    def steps(req: Request, jid: ID) -> list[Record]:
        return read(req, lambda tx: tx.checkpoints(jid))

    @router.post("/runs/{jid}/cancel")
    def cancel(req: Request, jid: ID) -> Record:
        return mutate(req, {}, lambda tx: tx.cancel(jid))

    @router.post("/runs/{jid}/replay")
    def replay(req: Request, jid: ID) -> Record:
        from .engine import replay as regrade

        def action(tx: Tx) -> Record:
            run = tx.job(jid)
            if run["status"] != "completed":
                raise Conflict("run incomplete")
            release = _checked(tx.release(run["release_id"]), tx.key)
            report = regrade(run["report"], release, tx.key)
            tx.log("run.replay", jid, digest(report))
            return report

        return mutate(req, {}, action)

    @router.get("/runs/{jid}/export")
    def export_run(req: Request, jid: ID) -> Response:
        run = run_state(req, jid)
        if not run["report"]:
            raise Conflict("run incomplete")
        return JSONResponse(
            run["report"],
            headers={"Content-Disposition": 'attachment; filename="report.json"'},
        )

    @router.get("/gate")
    def gate() -> Record:
        return app.state.gate

    @router.get("/audit")
    def audit(req: Request, page: Annotated[Page, Query()]) -> list[Record]:
        return read(req, lambda tx: tx.audit(page.limit, page.offset))

    @router.get("/audit/verify")
    def audit_verify(req: Request) -> Record:
        return {"valid": read(req, lambda tx: tx.audit_valid())}

    @router.post("/experiments/acceptance")
    def acceptance() -> Record:
        from .experiments import acceptance

        return acceptance()

    @router.post("/experiments/compare")
    def experiment(req: Request, spec: Source) -> Record:
        check_input(req, spec.scenario)
        from .experiments import compare

        return compare(spec.scenario.model_dump())

    app.include_router(router)

    def openapi() -> Record:
        if app.openapi_schema is None:
            schema = get_openapi(
                title=app.title, version=app.version, routes=app.routes
            )
            schema.setdefault("components", {})["securitySchemes"] = {
                "token": {"type": "http", "scheme": "bearer"}
            }
            for path, methods in schema["paths"].items():
                if path.startswith(PREFIX) or path == "/metrics":
                    for method, op in methods.items():
                        op["security"] = [{"token": []}]
                        if (
                            method == "post"
                            and not path.startswith(PREFIX + "/context/")
                            and not path.endswith(("/stop-processing", "/receipts"))
                        ):
                            op.setdefault("parameters", []).append(
                                {
                                    "name": "Idempotency-Key",
                                    "in": "header",
                                    "schema": {"type": "string", "maxLength": 128},
                                }
                            )
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]
    app.mount(
        "/",
        StaticFiles(directory=Path(__file__).resolve().parents[1] / "web", html=True),
    )
    return app


app = create_app()
