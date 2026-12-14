"""Dedicated trusted worker. No operator tokens or HTTP listener required."""

from __future__ import annotations

import argparse
import os
import signal
import tempfile
import time
from pathlib import Path
from threading import Event, Thread
from types import FrameType

from .store import Store
from .worker import worker


def tenants() -> list[str]:
    from pydantic import TypeAdapter

    from .models import ID

    values = TypeAdapter(list[ID]).validate_python(
        os.environ["DBE_WORKER_TENANTS"].split(",")
    )
    if len(set(values)) != len(values):
        raise ValueError("repeated worker tenant")
    return sorted(values)


def check_tenants(configured: list[str]) -> None:
    if sorted(configured) != tenants():
        raise ValueError("DBE_WORKER_TENANTS must cover exactly the configured tenants")


def serve(store: Store, ready: Path) -> None:
    from .experiments import acceptance

    assigned = tenants()
    ready.unlink(missing_ok=True)
    stop, wake = Event(), Event()

    def shutdown(signum: int, frame: FrameType | None) -> None:
        stop.set()
        wake.set()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    store.migrate()
    if acceptance().get("passed") is not True:
        raise RuntimeError("worker acceptance failed")
    thread = Thread(target=worker, args=(store, assigned, stop, wake), daemon=True)
    thread.start()
    try:
        with ready.open("x") as handle:
            handle.write(str(os.getpid()))
        while not stop.is_set():
            if not thread.is_alive():
                raise RuntimeError("executor thread exited")
            ready.touch()
            thread.join(2)
    finally:
        ready.unlink(missing_ok=True)
        stop.set()
        wake.set()
        thread.join()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--healthcheck", action="store_true")
    args = parser.parse_args()
    ready = Path(tempfile.gettempdir()) / "dbe-worker-ready"
    try:
        store = Store(
            os.environ["DBE_DATABASE"], os.environ["DBE_SIGNING_KEY"].encode()
        )
        if args.healthcheck:
            if not ready.is_file() or time.time() - ready.stat().st_mtime > 15:
                return 1
            os.kill(int(ready.read_text()), 0)
            with store.transaction("health") as tx:
                tx.execute("SELECT 1")
            return 0
        serve(store, ready)
    except Exception as exc:
        raise SystemExit(f"worker unavailable ({type(exc).__name__})") from None
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
