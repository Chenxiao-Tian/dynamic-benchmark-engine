"""Bounded R3.2 integration at an already connected local process boundary.

Only the host may choose the private, single-use Unix stream and attest the
peer. No discovery, network destination, credentials, fallback or retries.
The payload carries the existing D1 source projection. Never pass an exam.
"""

from __future__ import annotations

import json
import socket
import struct
from dataclasses import dataclass
from time import monotonic
from typing import Any, Literal

from pydantic import Field

from .models import Closed
from .r3_contract import Batch, ProviderRequest
from .wire import digest

MAX_BYTES = 1024 * 1024


class Request(Closed):
    schema_version: Literal["d1-shadow/1"] = "d1-shadow/1"
    body: ProviderRequest


class Response(Closed):
    schema_version: Literal["d1-shadow/1"] = "d1-shadow/1"
    request_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    batch: Batch


def _remaining(end: float) -> float:
    remaining = end - monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


def _exact(conn: socket.socket, size: int, end: float) -> bytes:
    data = bytearray()
    while len(data) < size:
        conn.settimeout(_remaining(end))
        buf = conn.recv(size - len(data))
        if not buf:
            raise ValueError("incomplete frame")
        data.extend(buf)
    return bytes(data)


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("ambiguous field")
    return obj


def read_frame(conn: socket.socket, end: float) -> dict[str, Any]:
    length = struct.unpack("!I", _exact(conn, 4, end))[0]
    if not 1 <= length <= MAX_BYTES:
        raise ValueError("invalid frame size")
    obj = json.loads(
        _exact(conn, length, end).decode("utf-8"), object_pairs_hook=_unique
    )
    if not isinstance(obj, dict) or "schema_version" not in obj:
        raise ValueError("invalid envelope")
    return obj


def write_frame(conn: socket.socket, obj: Closed, end: float) -> None:
    data = obj.model_dump_json().encode()
    if not 1 <= len(data) <= MAX_BYTES:
        raise ValueError("invalid frame size")
    conn.settimeout(_remaining(end))
    conn.sendall(struct.pack("!I", len(data)) + data)


@dataclass(frozen=True)
class LocalProvider:
    """One request per preconnected socket. Owns the socket when called."""

    connection: socket.socket
    timeout_ms: int = 1000

    def __call__(self, req: ProviderRequest) -> Batch:
        with self.connection as conn:
            if (
                conn.family != socket.AF_UNIX
                or conn.type != socket.SOCK_STREAM
                or type(self.timeout_ms) is not int
                or not 1 <= self.timeout_ms <= 5000
            ):
                raise ValueError("expected a bounded local stream")
            end = monotonic() + self.timeout_ms / 1000
            request = Request(body=req)
            stamp = digest(request.model_dump())
            write_frame(conn, request, end)
            response = Response.model_validate(read_frame(conn, end))
            if (
                response.request_digest != stamp
                or response.batch.binding != req.binding
                or len(response.batch.candidates) > req.limit
            ):
                raise ValueError("stale or oversized reply")
            _remaining(end)
            return response.batch
