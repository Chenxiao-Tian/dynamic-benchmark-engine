"""Bounded POSIX stdio for trusted external adapters.

This is a resource guard, not a hostile-code sandbox. A process that deliberately
escapes its session, writes other files or talks to a remote service still needs
deployment isolation. No child stream is collected with unbounded communicate().
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
import os
import selectors
import signal
import subprocess
import time


@dataclass
class ProcessCapture:
    stdout: bytes
    stderr: bytes
    returncode: int | None
    reason: str | None
    receipt: dict


def run_bounded(argv, payload, *, cwd, env, timeout, limit=2_000_000):
    """Retain at most limit bytes per stream; kill on overflow or wall timeout.

    Only POSIX is supported: nonblocking pipe selection and process-group killing
    are part of this contract. On timeout/overflow we close our pipes without an
    unbounded drain, even if a descendant holds one open. Receipts describe bytes
    actually observed, never an invented complete length after early termination.
    """
    if os.name != "posix":
        raise OSError("Bounded external adapters require a POSIX execution host")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Adapter timeout must be finite and positive")
    if type(limit) is not int or limit <= 0:
        raise ValueError("Stream limit must be a positive integer")
    if not isinstance(payload, bytes):
        raise TypeError("Adapter input must be bytes")
    started = time.monotonic()
    deadline = started + timeout
    retained = {name: bytearray() for name in ("stdout", "stderr")}
    counts = {name: 0 for name in retained}
    hashes = {name: hashlib.sha256() for name in retained}
    ended = set()
    reason = None
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            cwd=cwd, env=env, start_new_session=True, bufsize=0)

    def terminate_group():
        # Kill the session group even when the immediate process has exited but
        # its descendants still hold stdout/stderr. Escaped sessions are outside
        # this resource guard and require OS/container isolation.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    try:
        with selectors.DefaultSelector() as selector:
            for name in ("stdin", "stdout", "stderr"):
                stream = getattr(proc, name)
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, selectors.EVENT_WRITE if name == "stdin" else selectors.EVENT_READ, name)
            offset = 0
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    reason = "timeout"
                    break
                for key, _ in selector.select(remaining):
                    stream, name = key.fileobj, key.data
                    if name == "stdin":
                        try:
                            offset += os.write(stream.fileno(), payload[offset:offset + 65536])
                        except BlockingIOError:
                            continue
                        except BrokenPipeError:
                            offset = len(payload)
                        if offset == len(payload):
                            selector.unregister(stream)
                            stream.close()
                        continue
                    try:
                        chunk = os.read(stream.fileno(), 65536)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        ended.add(name)
                        selector.unregister(stream)
                        stream.close()
                        continue
                    hashes[name].update(chunk)
                    counts[name] += len(chunk)
                    retained[name].extend(chunk[:max(0, limit - len(retained[name]))])
                    if counts[name] > limit:
                        reason = name + "_limit"
                        break
                if reason:
                    break
            if reason is None:
                try:
                    proc.wait(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    reason = "timeout"
            if reason:
                terminate_group()
    except BaseException:
        terminate_group()
        raise
    finally:
        # FileIO pipes have no buffered-reader lock and are never drained here.
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if not stream.closed:
                stream.close()
        if proc.poll() is None:
            terminate_group()
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            # The return receipt explicitly says whether the child was reaped.
            # An uninterruptible kernel state must not hang the benchmark.
            pass
    complete = ended == {"stdout", "stderr"}
    receipt = {
        "capture_schema_version": "2",
        "hash_scope": "observed stream bytes; incomplete streams are prefixes",
        "length_scope": "observed bytes, not total bytes emitted after termination",
        "retained_limit_bytes_each": limit,
        "capture_complete": complete,
        "termination_reason": reason,
        "returncode": proc.returncode,
        "process_reaped": proc.returncode is not None,
        "truncated": any(counts[name] > limit for name in retained),
    }
    for name in retained:
        receipt[name + "_bytes"] = counts[name]
        receipt[name + "_sha256"] = hashes[name].hexdigest()
        receipt[name + "_retained_bytes"] = len(retained[name])
        receipt[name + "_retained_sha256"] = hashlib.sha256(retained[name]).hexdigest()
        receipt[name + "_complete"] = name in ended
    return ProcessCapture(bytes(retained["stdout"]), bytes(retained["stderr"]), proc.returncode, reason, receipt)
