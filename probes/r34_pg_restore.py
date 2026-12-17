"""Cross-cluster encrypted order recovery drill using two disposable clusters."""

import json
import os
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from probes.r34_drill import _host
from probes.restore_drill import _backend

API = "/api/r34/"


def _post(client, route, data, nonce, expected=200):
    res = client.post(API + route, json=data, headers={"Idempotency-Key": nonce})
    if res.status_code != expected:
        raise AssertionError(("unexpected response", res.status_code, expected))
    return res.json()


def _read(client, route):
    return client.get(API + route).raise_for_status().json()


def run():
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        raise SystemExit("PostgreSQL requires an unprivileged user")
    token, key = secrets.token_hex(32), secrets.token_hex(32)
    frozen = []
    clean = {
        k: v
        for k, v in os.environ.items()
        if k == "PG_BINDIR" or not k.startswith(("DBE_", "R34_", "PG"))
    }
    with (
        TemporaryDirectory(prefix="r34-restore-") as tmp,
        patch.dict(os.environ, clean, clear=True),
        _backend(Path(tmp), key.encode(), True) as (source, backup, restore, version),
    ):
        with _host(source.location, token, key) as client:
            for i in range(24):
                nonce = f"gallery-{i}"
                initial = _post(client, "demo/gallery", {}, nonce)
                route = "orders/" + initial["order"]
                _post(client, route + "/queue-demo", {"revision": 1}, "submit-" + nonce)
                if i % 3:
                    op = "next" if i % 3 == 1 else "verify"
                    _post(client, route + "/" + op, {"revision": 2}, "change-" + nonce)
                view = _read(client, route)
                expected = ["queued", "invalidated", "verified"][i % 3]
                if view["queue"]["status"] != expected:
                    raise AssertionError("unexpected pre-backup state")
                frozen.append((nonce, initial, route, view))
            backup("checkpoint")
        # The original API process is offline. The target is a different cluster.
        target = restore("checkpoint")
        if target.location == source.location:
            raise AssertionError("restore must use a new cluster")
        with _host(target.location, token, key) as client:
            for nonce, initial, route, view in frozen:
                if _post(client, "demo/gallery", {}, nonce) != initial:
                    raise AssertionError("idempotency receipt did not survive")
                if _read(client, route) != view:
                    raise AssertionError("restored state or history differs")
                queued = view["queue"]["status"] == "queued"
                response = _post(
                    client,
                    route + "/verify",
                    {"revision": view["revision"]},
                    "recheck-" + nonce,
                    200 if queued else 409,
                )
                if queued:
                    if (
                        response["queue_status"] != "verified"
                        or _read(client, route)["revision"] != view["revision"] + 1
                    ):
                        raise AssertionError("queued candidate could not be rechecked")
                elif _read(client, route) != view:
                    raise AssertionError("rejected verification changed state")
    return dict(
        postgres=version,
        different_cluster=True,
        restored_views=len(frozen),
        restored_idempotency_receipts=len(frozen),
        verified_after_restore=8,
        rejected_after_invalidation=8,
        rejected_after_previous_verification=8,
        synthetic_only=True,
    )


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2, sort_keys=True))
