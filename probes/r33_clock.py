"""Deterministic, local multi-tenant scheduler witness. Synthetic data only."""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Any

from dbe.scenarios import _at
from dbe.shadow_runner import ShadowRunner
from probes.r32_clock import timeline


def run() -> dict[str, Any]:
    if not __debug__:
        raise RuntimeError("run with checks enabled")
    with TemporaryDirectory() as directory:
        path = Path(directory) / "clock.sqlite"
        key = secrets.token_bytes(32)
        source = timeline()
        late = source.observations.pop()
        one = ShadowRunner(path, key)
        one.submit("alpha", "meeting", source)
        one.submit("beta", "meeting", timeline())
        other = timeline()
        other.observations = other.observations[:-2]
        other.observations[0].valid_to = _at(26)
        one.submit("alpha", "expires", other)
        assert len(one.tick("alpha", _at(21))) == 2
        assert one.next_due("alpha") == _at(22)
        assert not one.clock.history("beta", source.principal, "meeting")
        resumed = ShadowRunner(path, key)
        stop = Event()

        def clock() -> str:
            stop.set()
            return _at(35)

        resumed.serve("alpha", stop, now=clock)
        recovered = resumed.clock.history("alpha", source.principal, "meeting")
        assert [d.at for d in recovered] == [_at(i) for i in (0, 20, 22, 24)]
        expired = resumed.clock.history("alpha", source.principal, "expires")[-1]
        assert expired.action == "stop" and expired.at == _at(26)
        source.observations.append(late)
        resumed.submit("alpha", "meeting", source)
        corrected = resumed.tick("alpha", _at(35))[0].scan
        assert (
            corrected
            and corrected.rebuilt
            and corrected.decisions[-1].reason == "revoked"
        )
        assert not resumed.submit("alpha", "meeting", source)
        assert not resumed.tick("alpha", _at(35))
        assert len(resumed.tick("beta", _at(35))) == 1
        return dict(
            mode="local_synthetic",
            tenants=2,
            registered=3,
            recovered_window=[d.at for d in recovered[-2:]],
            expiry_action=expired.action,
            late_generation=corrected.generation,
            late_reason=corrected.decisions[-1].reason,
            duplicate_scans=0,
            alpha=resumed.stats("alpha"),
            beta=resumed.stats("beta"),
            dispatch_allowed=False,
            external_calls=0,
        )


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
