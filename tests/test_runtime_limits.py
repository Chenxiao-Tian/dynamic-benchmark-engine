"""Real local subprocess guards. These tests never contact a Totem service."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from totem_bench.campaign import _invoke
from totem_bench.cli import AdapterError, AdapterTimeout, InvalidContextError, _strict_json, invoke_adapter
from totem_bench.process_io import run_bounded


@unittest.skipUnless(os.name == "posix", "External adapter execution has a POSIX contract")
class BoundedAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def source(self, text):
        script = self.root / "candidate.py"
        script.write_text(text)
        return {"command": shlex.join([sys.executable, str(script)]), "protocol": "context_v1"}

    def capture(self, text, *, payload=b"{}", timeout=2, limit=32768):
        source = self.source(text)
        return run_bounded(shlex.split(source["command"]), payload, cwd=self.root,
                           env={"PATH": os.environ.get("PATH", "")}, timeout=timeout, limit=limit)

    def test_valid_io_hashes_and_large_stdin_are_exact(self):
        payload = b"x" * 300000
        result = self.capture("import sys\ndata=sys.stdin.buffer.read()\nsys.stdout.buffer.write(str(len(data)).encode())\nsys.stderr.buffer.write(b'log')\n", payload=payload)
        self.assertEqual(result.stdout, b"300000")
        self.assertEqual(result.stderr, b"log")
        self.assertIsNone(result.reason)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.receipt["returncode"], 0)
        self.assertTrue(result.receipt["capture_complete"])
        self.assertTrue(result.receipt["process_reaped"])
        for name in ("stdout", "stderr"):
            value = getattr(result, name)
            self.assertEqual(result.receipt[name + "_sha256"], hashlib.sha256(value).hexdigest())
            self.assertEqual(result.receipt[name + "_bytes"], len(value))

    def test_both_streams_abort_at_limit_without_unbounded_capture(self):
        for fd, stream in ((1, "stdout"), (2, "stderr")):
            with self.subTest(stream=stream):
                result = self.capture(f"import os\nwhile True: os.write({fd}, b'x'*65536)\n")
                self.assertEqual(result.reason, stream + "_limit")
                self.assertEqual(len(getattr(result, stream)), 32768)
                self.assertLessEqual(result.receipt[stream + "_bytes"], 32768 + 65536)
                self.assertTrue(result.receipt["truncated"])
                self.assertFalse(result.receipt["capture_complete"])
                self.assertTrue(result.receipt["process_reaped"])

    def test_timeout_applies_when_child_does_not_read_stdin(self):
        started = time.monotonic()
        result = self.capture("import time\ntime.sleep(5)\n", payload=b"x" * 300000, timeout=0.1)
        self.assertEqual(result.reason, "timeout")
        self.assertLess(time.monotonic() - started, 1.5)

    def test_descendant_pipe_does_not_hang_and_same_group_is_terminated(self):
        marker = self.root / "descendant_finished"
        code = "import os,time\nfrom pathlib import Path\nif os.fork()==0:\n time.sleep(.4)\n Path(" + repr(str(marker)) + ").write_text('unexpected')\n os._exit(0)\nos._exit(0)\n"
        started = time.monotonic()
        result = self.capture(code, timeout=0.12)
        self.assertEqual(result.reason, "timeout")
        self.assertLess(time.monotonic() - started, 1.5)
        time.sleep(0.45)
        self.assertFalse(marker.exists())

    def test_campaign_keeps_bounded_failure_receipts(self):
        for fd, error in ((1, InvalidContextError), (2, AdapterError)):
            with self.subTest(fd=fd):
                source = self.source(f"import os\nwhile True: os.write({fd}, b'x'*65536)\n")
                out = self.root / str(fd)
                with patch("totem_bench.campaign._LIMIT", 32768), self.assertRaises(error):
                    _invoke(source, {"public": "only"}, 2, out)
                receipt = json.loads((out / "stdio.json").read_text())
                for name in ("stdout", "stderr"):
                    retained = (out / (name + ".bin")).read_bytes()
                    self.assertLessEqual(len(retained), 32768)
                    self.assertEqual(receipt[name + "_retained_sha256"], hashlib.sha256(retained).hexdigest())
                self.assertFalse(receipt["capture_complete"])

    def test_timeout_and_spawn_failure_remain_classified(self):
        source = self.source("import time\ntime.sleep(5)\n")
        with self.assertRaises(AdapterTimeout):
            _invoke(source, {}, 0.08, self.root / "timeout")
        missing = {"command": "/missing-sensitive-command", "protocol": "context_v1"}
        with self.assertRaises(AdapterError) as caught:
            _invoke(missing, {}, 1, self.root / "missing")
        self.assertNotIn("sensitive", str(caught.exception))
        self.assertEqual(json.loads((self.root / "missing/stdio.json").read_text())["termination_reason"], "invocation_failed")

    def test_legacy_entry_point_shares_limits_and_redacts_stderr(self):
        source = self.source("import sys\nprint('secret-token',file=sys.stderr)\nsys.exit(7)\n")
        with self.assertRaises(AdapterError) as caught:
            invoke_adapter(source["command"], {}, timeout=1)
        self.assertNotIn("secret", str(caught.exception))
        source = self.source("import os\nwhile True: os.write(1,b'x'*65536)\n")
        with self.assertRaises(InvalidContextError):
            invoke_adapter(source["command"], {}, timeout=2)

    def test_overflow_json_numbers_and_nesting_never_enter_context(self):
        for raw in ('{"value":1e999}', '{"value":-1e999}', '[' * 2000 + '0' + ']' * 2000):
            with self.subTest(raw=raw[:30]), self.assertRaises(ValueError):
                _strict_json(raw)

    def test_unsupported_os_refuses_to_spawn(self):
        with patch("totem_bench.process_io.os.name", "nt"), patch("totem_bench.process_io.subprocess.Popen") as spawn:
            with self.assertRaisesRegex(OSError, "POSIX"):
                run_bounded(["anything"], b"", cwd=self.root, env={}, timeout=1)
            spawn.assert_not_called()
