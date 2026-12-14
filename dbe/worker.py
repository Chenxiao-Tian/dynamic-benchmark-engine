"""Bounded durable lease loop. A worker never holds a DB lock while grading."""

from __future__ import annotations

import json
import logging
import secrets
from threading import Event

from .store import LeaseLost, Record, Store

log = logging.getLogger("dbe.worker")


def process(store: Store, tenant: str, name: str) -> bool:
    from .engine import run

    with store.transaction(tenant, True) as tx:
        job = tx.claim(name, resumable=True)
        if job is None:
            return False
        release = tx.release(job["release_id"], active=True)

    def persist(row: Record) -> None:
        with store.transaction(tenant, True) as tx:
            tx.checkpoint(job, row)

    def active() -> None:
        with store.transaction(tenant) as tx:
            tx.fence(job)

    def dispatch(invocation: str) -> None:
        with store.transaction(tenant, True) as tx:
            tx.dispatch(job, invocation)

    external = job["adapter"] in ("http", "subprocess")
    try:
        report = run(
            release,
            job["adapter"],
            store.key(tenant),
            on_row=persist,
            before_item=None if external else active,
            before_dispatch=dispatch if external else None,
            _verified_prefix=job.get("prefix"),
            mode=job["mode"],
            only=job["only_item"],
        )
        with store.transaction(tenant, True) as tx:
            tx.stage(job, report)
        with store.transaction(tenant, True) as tx:
            tx.finish(job)
    except (LeaseLost, LookupError):
        # Check whether the record disappeared because of purge or cancellation.
        with store.transaction(tenant, True) as tx:
            try:
                tx.fail(job)
            except (LeaseLost, LookupError):
                pass
    except Exception as exc:  # noqa: BLE001 - isolation boundary, redact traceback
        log.error(
            json.dumps(
                {"event": "job_error", "class": type(exc).__name__, "job": job["id"]}
            )
        )
        with store.transaction(tenant, True) as tx:
            try:
                tx.fail(job)
            except (LeaseLost, LookupError):
                pass
    return True


def worker(store: Store, tenants: list[str], stop: Event, wake: Event) -> None:
    name = "worker_" + secrets.token_hex(6)
    while not stop.is_set():
        busy = False
        for tenant in tenants:
            if stop.is_set():
                return
            try:
                busy = process(store, tenant, name) or busy
            except Exception as exc:  # noqa: BLE001 - isolation boundary, redact traceback
                log.error(
                    json.dumps({"event": "worker_error", "class": type(exc).__name__})
                )
        if not busy:
            wake.wait(1.0)
            wake.clear()
