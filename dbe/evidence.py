"""Loopback acceptance, service-to-examiner join and portable synthetic evidence."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from probes.check_e01 import check

from .engine import build, replay, sign
from .experiments import _trace, acceptance
from .grading import grade
from .metrics import summarize
from .oracle import packet
from .planner import branch
from .wire import digest

Row = dict[str, Any]


def write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf8",
    )


def corroborate(trace: Row, raw: list[Row]) -> list[Row]:
    join = {
        row["invocation"]: dict(run=a["run"], item=row["item"])
        for a in trace["arms"].values()
        for row in a["verdicts"]
    }
    if any(
        set(record) != {"invocation", "request_digest", "submission_digest"}
        or record["invocation"] not in join
        for record in raw
    ):
        raise ValueError("unmatched receipt")
    joined = [{**r, **join[r["invocation"]]} for r in raw]
    check(trace, joined)
    return joined


def collect(out: Path) -> Row:
    """Run in a new directory. The child only gets the stand-alone public package."""
    import shutil

    from examples.sut import server

    archive: Row = {}
    with TemporaryDirectory() as scratch:
        root = Path(scratch)
        source = Path(server.__file__).parent
        (root / "sut").mkdir()
        for file in ("server.py", "baselines.py", "__init__.py"):
            shutil.copyfile(source / file, root / "sut" / file)
        receipts = root / "raw.jsonl"
        p = subprocess.Popen(
            [sys.executable, "-S", "-m", "sut.server", "--port", "0"],
            cwd=root,
            env={"DBE_RECEIPTS": str(receipts), "PYTHONDONTWRITEBYTECODE": "1"},
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            if not p.stdout:
                raise RuntimeError("missing local service")
            url = p.stdout.readline().strip()
            if not url.startswith("http://127.0.0.1:"):
                raise RuntimeError("local service failed")
            key = token_bytes(32)
            with patch.dict(os.environ, {"DBE_SUT_URL": url}):
                control = acceptance("http", key=key, archive=archive)
            if not control["passed"]:
                raise ValueError("dynamic gate failed")
            for case in archive["artifacts"]:
                replay(case["report"], case["release"], key)
            raw = [json.loads(line) for line in receipts.read_text().splitlines()]
            signed = corroborate(archive["trace"], raw)
            # Mark provenance only after independent service-side digest corroboration.
            archive["trace"]["illustrative_only"] = False
        finally:
            p.terminate()
            p.wait(timeout=5)
    control.update(
        receipt_source="independent loopback HTTP service + examiner join",
        service_receipts=len(raw),
    )
    files = {
        "trace": archive["trace"],
        "receipts": signed,
        "service": raw,
        "runs": archive["artifacts"],
        "acceptance": control,
    }
    out.mkdir(parents=True, exist_ok=False)
    for name, data in files.items():
        write(out / (name + ".json"), data)
    private = Ed25519PrivateKey.generate()
    manifest = {name: digest(data) for name, data in files.items()}
    write(
        out / "manifest.json",
        dict(
            files=manifest,
            public=private.public_key().public_bytes_raw().hex(),
            signature=private.sign(bytes.fromhex(digest(manifest))).hex(),
        ),
    )
    verify_archive(out)
    return control


def verify_archive(out: Path, public: str | None = None) -> Row:
    """No external dispatch. The reviewer's trusted key may be pinned out of band."""

    def read(name: str) -> Any:
        return json.loads((out / (name + ".json")).read_text(encoding="utf8"))

    m = read("manifest")
    if public and public != m["public"]:
        raise ValueError("untrusted signing identity")
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(m["public"])).verify(
        bytes.fromhex(m["signature"]), bytes.fromhex(digest(m["files"]))
    )
    data = {
        name: read(name)
        for name in ("trace", "receipts", "service", "runs", "acceptance")
    }
    if {k: digest(x) for k, x in data.items()} != m["files"]:
        raise ValueError("artifact substitution")
    if corroborate(data["trace"], data["service"]) != data["receipts"]:
        raise ValueError("receipt mismatch")
    count = 0
    if [case["arm"] for case in data["runs"]] != list("ABCD"):
        raise ValueError("wrong arms")
    for case in data["runs"]:
        r, report = case["release"], case["report"]
        b = r["bundle"]
        if (
            digest(b) != report["release_digest"]
            or _trace(r, report) != data["trace"]["arms"][case["arm"]]
        ):
            raise ValueError("trace mismatch")
        rebuilt = sign(build(b["scenario"], **b["spec"]), token_bytes(32))
        if digest(b) != rebuilt["digest"]:
            raise ValueError("source or validator changed")
        for t, row in zip(b["tasks"], report["rows"], strict=True):
            wire = packet(branch(b["scenario"], t), t)
            if (
                row["item"] != t["id"]
                or digest(wire) != row["request_digest"]
                or grade(t["reference"], row["answer"]) != row["verdict"]
            ):
                raise ValueError("replay drift")
            count += 1
        if summarize(report["rows"], b["tasks"]) != report["metrics"]:
            raise ValueError("metric mismatch")
    return dict(
        regraded=count,
        external_calls=0,
        release_rebuilds=len(data["runs"]),
        public_key=m["public"],
    )
