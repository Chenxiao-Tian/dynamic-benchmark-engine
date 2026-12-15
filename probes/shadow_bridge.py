"""A separate local synthetic provider process, no API endpoint or real recipient."""

from __future__ import annotations

import json
import multiprocessing
import socket
from time import monotonic
from typing import Any

from dbe.r3_contract import Batch
from dbe.shadow_bridge import LocalProvider, Request, Response, read_frame, write_frame
from dbe.wire import digest


def serve_once(conn: socket.socket) -> None:
    from dbe.context_provider import provide

    with conn:
        end = monotonic() + 5
        req = Request.model_validate(read_frame(conn, end))
        supply = provide(req.body)
        if supply.status not in {"ok", "partial", "no_facts"}:
            raise ValueError("synthetic source unavailable")
        batch = Batch(binding=supply.binding, candidates=supply.candidates)
        write_frame(
            conn, Response(request_digest=digest(req.model_dump()), batch=batch), end
        )


def example() -> dict[str, Any]:
    from dbe.context_demo import fixture
    from dbe.context_flow import run
    from dbe.context_types import Demo
    from dbe.exam import freeze

    x = fixture(Demo(count=1))
    exam = freeze(x.task)
    with_parent, child = socket.socketpair()
    process = multiprocessing.get_context("spawn").Process(
        target=serve_once, args=(child,)
    )
    with child, with_parent:
        process.start()
        child.close()
        try:
            decision = run(
                x, provider=LocalProvider(with_parent, 5000), expected_exam=exam
            )
        finally:
            process.join(6)
            if process.is_alive():
                process.terminate()
                process.join()
    assert process.exitcode == 0 and decision.permit
    assert (
        decision.internal["exam_id"] == exam.exam_id
        and decision.permit.projection["minutes"] == "20"
    )
    return dict(
        version="d1-shadow/1",
        kind="local_synthetic_child",
        external_calls=0,
        exam=exam.exam_id,
        fields=sorted(decision.permit.projection),
        status=decision.internal["status"],
        candidates=len(decision.internal["packages"]),
        dispatched=0,
    )


if __name__ == "__main__":
    print(json.dumps(example(), indent=2))
