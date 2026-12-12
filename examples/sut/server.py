"""Loopback HTTP example. Does not need the benchmark, a model or third-party code."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .baselines import answer

_RECEIPT_LOCK = threading.Lock()


def canonical(obj: Any) -> bytes:
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def save_receipt(invocation: str, request: bytes, submission: bytes) -> None:
    path = os.environ.get("DBE_RECEIPTS")
    if not path:
        return
    record = canonical(
        {
            "invocation": invocation,
            "request_digest": hashlib.sha256(request).hexdigest(),
            "submission_digest": hashlib.sha256(submission).hexdigest(),
        }
    )
    with _RECEIPT_LOCK:
        fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "ab") as out:
            out.write(record + b"\n")
            out.flush()
            os.fsync(out.fileno())


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        # The service receipt above is the only retained log.
        return

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(5)

    def respond(self, code: int, payload: bytes = b"{}") -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        self.respond(200 if self.path in ("/health", "/healthz") else 404)

    def do_POST(self) -> None:
        if self.path not in ("/", "/context"):
            self.respond(404)
            return
        invocation = self.headers.get("X-Invocation-Id", "")
        if not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", invocation):
            self.respond(400)
            return
        if self.headers.get_content_type() != "application/json":
            self.respond(415)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 2_097_152:
                self.respond(413)
                return
            packet = json.loads(self.rfile.read(size).decode("utf-8"))
            request = canonical(packet)
            submission = canonical(answer(packet))
            save_receipt(invocation, request, submission)
        except (
            KeyError,
            TypeError,
            ValueError,
            AttributeError,
            RecursionError,
            OverflowError,
        ):
            self.respond(400)
            return
        except OSError:
            self.respond(503)
            return
        self.respond(200, submission)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=9077)
    args = ap.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        print(f"http://127.0.0.1:{server.server_port}/context", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
