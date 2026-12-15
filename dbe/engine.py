"""Trusted application service. A proposal cannot be dispatched before signing."""

from __future__ import annotations

import hmac
import platform
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import detect, grading, oracle, runtime
from .admission import adjudicate
from .metrics import quality, summarize
from .models import EvaluationSpec, TaskCandidate
from .planner import branch, plan
from .scenarios import compile_scenario
from .wire import digest

Row = dict[str, Any]
VERSION = "dbe/2.0.0rc1"


@lru_cache(maxsize=1)
def dependencies() -> dict[str, str]:
    libs = {}
    for name in (
        "pydantic",
        "fastapi",
        "uvicorn",
        "cryptography",
        "psycopg",
        "starlette",
    ):
        try:
            libs[name] = version(name)
        except PackageNotFoundError:
            continue
    return libs


def _validate(s: Row, t: Row, old: Row | None = None) -> Row:
    view = branch(s, t)
    k, v = t["at"], t["valid_at"]
    ref = old["reference"] if old else oracle.reference(view, k, v)
    is_variant = t["channel"] in ("counterfactual", "metamorphic")
    verdict = grading.validate(view, dict(t, trigger=None) if is_variant else t, ref)
    if is_variant:
        changed = ref["fields"] != oracle.reference(s, k, v)["fields"]
        if changed != (t["channel"] == "counterfactual"):
            verdict["passed"] = False
            verdict["checks"]["counterfactual"] = False
            verdict["reasons"].append("variant_relation")
    status = (
        "VALIDATED"
        if verdict["passed"]
        else "PENDING_REVIEW"
        if ref["review"]
        else "REJECTED"
    )
    history = [
        dict(at=k, status=state, reason=reason)
        for state, reason in [
            ("DRAFT", "proposal"),
            ("GENERATED", t["rationale"]),
            ("VALIDATING", grading.VERSION),
            (status, ", ".join(verdict["reasons"]) or "checks_passed"),
        ]
    ]
    return dict(
        t,
        reference=ref,
        dependencies=ref["dependencies"],
        validation=verdict,
        status=status,
        history=history,
        reference_digest=digest(ref),
        public_digest=digest(oracle.packet(view, t)),
    )


def build(
    s: Row,
    strategy: str = "dynamic",
    detector: bool = True,
    budget: Row | None = None,
    **options: Any,
) -> Row:
    scenario = compile_scenario(s)
    spec = EvaluationSpec.model_validate(
        dict(strategy=strategy, detector=detector, budget=budget or {}, **options)
    ).model_dump()
    if set(spec["valid_times"]) - set(scenario["fixed"]):
        raise ValueError("valid time override without checkpoint")
    gold = oracle.targets(scenario)
    changes = detect.detect(scenario, spec["detection"]) if detector else []
    tasks, losses = plan(scenario, changes, spec)
    for t in tasks:
        TaskCandidate.model_validate(t)
    b = dict(
        version=VERSION,
        profile="data_context",
        mode="synthetic_batch_replay",
        scenario=scenario,
        spec=spec,
        strategy=strategy,
        detector=detector,
        targets=gold,
        changes=changes,
        losses=losses,
        tasks=[_validate(scenario, t) for t in tasks],
        invalidations=[],
    )
    b["quality"] = quality(b)
    return b


def revise(bundle: Row, new_scenario: Row) -> Row:
    """Dirty-prefix index includes additions, absence and policies. A full recompile is the parity witness."""
    s = compile_scenario(new_scenario)
    old = bundle["scenario"]
    change_all = any(
        old[k] != s[k]
        for k in (
            "id",
            "entity",
            "principal",
            "recipient",
            "purpose",
            "question",
            "fields",
        )
    )

    def index(stream: Row) -> dict[str, Row]:
        return {o["id"]: o for o in stream["observations"]}

    a, b = index(old), index(s)
    changed = [
        o
        for i in a.keys() | b.keys()
        if a.get(i) != b.get(i)
        for o in [a.get(i), b.get(i)]
        if o
    ]
    earliest = min(
        (max(o["observed_at"], o["available_at"]) for o in changed), default=None
    )
    invalid = []
    previous = {}
    for t in bundle["tasks"]:
        previous[t["id"]] = t
        if (
            change_all
            or (earliest and earliest <= t["at"])
            or (t["channel"] == "fixed" and t["at"] not in s["fixed"])
        ):
            invalid.append(
                dict(
                    id=t["id"],
                    status="INVALIDATED",
                    at=earliest or t["at"],
                    reason="prefix_or_policy_changed",
                    prior=t["reference_digest"],
                )
            )
    fresh = build(s, **bundle["spec"])
    dirty = {e["id"] for e in invalid}
    proposed, _ = plan(s, fresh["changes"], fresh["spec"])
    incremental = [
        _validate(s, t, None if t["id"] in dirty else previous.get(t["id"]))
        for t in proposed
    ]
    if digest(incremental) != digest(fresh["tasks"]):
        raise ValueError("reference reconstruction disagreement")
    fresh.update(invalidations=invalid, predecessor=digest(bundle), rebuild_equal=True)
    return fresh


def seal(key: bytes, scope: str, payload: Any) -> str:
    if not isinstance(key, bytes) or len(key) < 32:
        raise ValueError("signing key too short")
    return hmac.digest(key, (scope + ":" + digest(payload)).encode(), "sha256").hex()


def sign(bundle: Row, key: bytes) -> Row:
    b = deepcopy(bundle)
    if not b["tasks"]:
        raise ValueError("empty release")
    for t in b["tasks"]:
        checks = t["validation"]["checks"]
        if (
            t["status"] != "VALIDATED"
            or t["validation"]["passed"] is not True
            or set(checks) != set(grading.REQUIRED)
            or not all(v is True for v in checks.values())
        ):
            raise ValueError("admission failed")
    rebuilt = build(b["scenario"], **b["spec"])
    if any(
        digest(b.get(k)) != digest(v)
        for k, v in rebuilt.items()
        if k != "invalidations"
    ):
        raise ValueError("stale or substituted task")
    adjudicate(b)
    for t in b["tasks"]:
        t["status"] = "PUBLISHED"
        t["history"].append(
            dict(at=t["at"], status="PUBLISHED", reason="signed_manifest")
        )
    b["quality"] = quality(b)
    h = digest(b)
    return dict(
        id="rel_" + h[:24], digest=h, signature=seal(key, "release", b), bundle=b
    )


def verify(release: Row, key: bytes) -> bool:
    try:
        b = release["bundle"]
        h = digest(b)
        return bool(
            b["tasks"]
            and release["digest"] == h
            and release["id"] == "rel_" + h[:24]
            and hmac.compare_digest(seal(key, "release", b), release["signature"])
            and b["version"] == VERSION
            and all(t["status"] == "PUBLISHED" for t in b["tasks"])
        )
    except (KeyError, TypeError, ValueError):
        return False


def _signed_report(result: Row, key: bytes) -> Row:
    return dict(result, seal=seal(key, "run", result))


def _environment() -> Row:
    return dict(
        python=platform.python_version(),
        system=platform.system(),
        architecture=platform.machine(),
        engine=VERSION,
        scorer=grading.VERSION,
        policy=oracle.POLICY,
        libraries=dependencies(),
        model=None,
    )


@lru_cache(maxsize=1)
def execution_fingerprint() -> str:
    """Resume within a matching installed build, even between patch releases."""
    import hashlib

    from examples.sut import baselines

    files = [
        Path(__file__).with_name(name + ".py")
        for name in (
            "engine",
            "runtime",
            "metrics",
            "oracle",
            "planner",
            "grading",
            "question_alignment",
            "context_profiles",
            "selection",
            "intent",
            "worker",
        )
    ]
    files.append(Path(baselines.__file__))
    return digest(
        [_environment(), [hashlib.sha256(f.read_bytes()).hexdigest() for f in files]]
    )


def run(
    release: Row,
    name: str,
    key: bytes,
    on_row: Callable[[Row], None] | None = None,
    *,
    mode: str = "snapshot",
    only: str | None = None,
    before_item: Callable[[], None] | None = None,
    before_dispatch: Callable[[str], None] | None = None,
    _verified_prefix: list[Row] | None = None,
) -> Row:
    if not verify(release, key):
        raise ValueError("invalid or empty release")
    if mode not in ("snapshot", "push", "pull"):
        raise ValueError("invalid replay mode")
    if name not in runtime.names():
        raise ValueError("unknown adapter")
    b = deepcopy(release["bundle"])
    s = b["scenario"]
    tasks = [t for t in b["tasks"] if only is None or only == t["id"]]
    if not tasks:
        raise ValueError("unknown item")
    session = None
    if mode != "snapshot":
        from examples.sut.baselines import Context

        if name in ("http", "subprocess"):
            raise ValueError("external protocol is snapshot-only")
        session = runtime.Session(Context(name), pull=mode == "pull")
    # Only the worker passes rows authenticated by the job's signed cursor.
    # Check every prior item against the current release before any new call.
    rows = deepcopy(_verified_prefix or [])
    if rows and (mode != "snapshot" or len(rows) > len(tasks)):
        raise ValueError("invalid resume mode or progress")
    for t, previous in zip(tasks[: len(rows)], rows, strict=True):
        if (
            previous["item"] != t["id"]
            or previous["request_digest"] != t["public_digest"]
            or previous["reference_digest"] != t["reference_digest"]
            or previous["reference"] != t["reference"]
            or previous["submission_digest"] != digest(previous["answer"])
            or previous["verdict"] != grading.grade(t["reference"], previous["answer"])
        ):
            raise ValueError("checkpoint does not match release")
    for t in tasks[len(rows) :]:
        if before_item:
            before_item()
        public = oracle.packet(branch(s, t), t)
        if digest(public) != t["public_digest"]:
            raise ValueError("projection mismatch")
        invocation = uuid4().hex
        if before_dispatch:
            before_dispatch(invocation)
        result = runtime.invoke(name, public, invocation=invocation, session=session)
        verdict = grading.grade(t["reference"], result["answer"])
        row = dict(
            item=t["id"],
            at=t["at"],
            channel=t["channel"],
            reference=t["reference"],
            verdict=verdict,
            request_digest=t["public_digest"],
            reference_digest=t["reference_digest"],
            submission_digest=digest(result["answer"]),
            **result,
        )
        rows.append(row)
        if on_row:
            on_row(deepcopy(row))
    report = dict(
        id=uuid4().hex,
        release_id=release["id"],
        release_digest=release["digest"],
        candidate=name,
        mode=mode,
        only=only,
        created_at=datetime.now(UTC).isoformat(),
        rows=rows,
        metrics=summarize(rows, tasks),
        quality=quality(b, rows),
        environment=_environment(),
    )
    return _signed_report(report, key)


def replay(report: Row, release: Row, key: bytes) -> Row:
    """Regrade sealed answers only. No network, no new attempt or billing."""
    if not verify(release, key) or report.get("release_digest") != release["digest"]:
        raise ValueError("wrong release")
    data = deepcopy(report)
    if not hmac.compare_digest(data.pop("seal", ""), seal(key, "run", data)):
        raise ValueError("invalid run seal")
    tasks = [t for t in release["bundle"]["tasks"] if data["only"] in (None, t["id"])]
    for t, row in zip(tasks, data["rows"], strict=True):
        if row["item"] != t["id"] or digest(row["answer"]) != row["submission_digest"]:
            raise ValueError("broken chain")
        verdict = grading.grade(t["reference"], row["answer"])
        if verdict != row["verdict"]:
            raise ValueError("verdict drift")
    if summarize(data["rows"], tasks) != data["metrics"]:
        raise ValueError("metric drift")
    return _signed_report(data, key)
