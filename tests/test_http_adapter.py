import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import unittest
from copy import deepcopy
from unittest.mock import patch

from totem_bench.http_adapter import TransportError, _strict_json, _validate_endpoint, call_endpoint
from totem_bench.scenarios import compile_recipe, recipes, scenario_for_instance


class ContextTransportTests(unittest.TestCase):
    def setUp(self):
        self.instance = compile_recipe(recipes("dinner")[0])
        self.world = scenario_for_instance(self.instance).public_world(self.instance)

    def endpoint(self, body, *, status=200, redirect=None, headers=None, delay=0):
        captured = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                captured.append({"headers": dict(self.headers), "body": self.rfile.read(int(self.headers["Content-Length"]))})
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                if redirect:
                    self.send_header("Location", redirect)
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                try:
                    if delay:
                        for chunk in body:
                            self.wfile.write(bytes([chunk]))
                            self.wfile.flush()
                            time.sleep(delay)
                    else:
                        self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def stop():
            server.shutdown()
            server.server_close()
            thread.join()
        self.addCleanup(stop)
        return f"http://127.0.0.1:{server.server_port}/context", captured

    def test_actual_loopback_post_sends_only_public_world_and_retains_usage(self):
        context = scenario_for_instance(self.instance).build_context(self.world)
        envelope = {"context": context, "telemetry": {"input_tokens": 120, "output_tokens": 80,
                    "model_calls": 1, "retrieval_calls": 2, "cost_usd": None, "request_id": "mock-request"}}
        endpoint, captured = self.endpoint(json.dumps(envelope).encode())
        result = call_endpoint(self.world, endpoint, token="test-token", allow_local_http=True)
        self.assertEqual(result, envelope)
        self.assertEqual(json.loads(captured[0]["body"]), self.world)
        self.assertEqual(captured[0]["headers"]["Authorization"], "Bearer test-token")
        self.assertNotIn("gold", json.loads(captured[0]["body"]))

    def test_https_and_no_embedded_credentials_or_query_are_required(self):
        for url in ("http://example.com/context", "http://127.0.0.1/context", "https://u:p@example.com/context",
                    "https://example.com/context?token=secret", "https://example.com/#fragment"):
            with self.subTest(url=url), self.assertRaises(TransportError):
                _validate_endpoint(url)
        _validate_endpoint("https://example.com/context")
        _validate_endpoint("http://127.0.0.1/context", True)
        with self.assertRaises(TransportError):
            _validate_endpoint("http://localhost/context", True)

    def test_full_private_instance_is_never_transmitted(self):
        with self.assertRaisesRegex(TransportError, "public world"):
            call_endpoint(self.instance, "https://example.com/context")

    def test_unknown_public_or_nested_fields_are_blocked_before_transport(self):
        top = deepcopy(self.world)
        top["private_answer"] = "hidden"
        nested = deepcopy(self.world)
        nested["records"][0]["payload"]["private_answer"] = "hidden"
        for world in (top, nested):
            with self.subTest(world=world), patch("urllib.request.build_opener") as opener:
                with self.assertRaisesRegex(TransportError, "closed public-world"):
                    call_endpoint(world, "https://example.com/context")
                opener.assert_not_called()

    def test_server_error_body_never_appears_in_error(self):
        endpoint, _ = self.endpoint(b"sensitive-server-trace", status=500)
        with self.assertRaises(TransportError) as caught:
            call_endpoint(self.world, endpoint, allow_local_http=True)
        self.assertEqual(str(caught.exception), "Endpoint returned HTTP 500")

    def test_redirects_do_not_forward_authorization(self):
        endpoint, captured = self.endpoint(b"", status=307, redirect="https://example.com/collect")
        with self.assertRaises(TransportError):
            call_endpoint(self.world, endpoint, token="test-token", allow_local_http=True)
        self.assertEqual(len(captured), 1)

    def test_bad_usage_and_duplicate_json_are_rejected(self):
        for body in [b'{"context":{},"telemetry":{},"context":{}}',
                     b'{"context":{},"telemetry":{"input_tokens":-1}}',
                     b'{"context":{},"telemetry":{"cost_usd":NaN}}',
                     b'{"context":{},"telemetry":{"input_tokens":true}}']:
            with self.subTest(body=body):
                endpoint, _ = self.endpoint(body)
                with self.assertRaises(TransportError):
                    call_endpoint(self.world, endpoint, allow_local_http=True)

    def test_numeric_overflow_and_excessive_nesting_are_rejected(self):
        for payload in ('{"a": 1e999}', '{"a": -1e999}', '[' * 2000 + '0' + ']' * 2000):
            with self.subTest(payload=payload[:30]), self.assertRaises(ValueError):
                _strict_json(payload)

    def test_ambient_proxy_is_not_used(self):
        import urllib.request
        original = urllib.request.build_opener
        endpoint, _ = self.endpoint(b'{"context":{},"telemetry":{}}')
        with patch.dict("os.environ", {"HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}), patch("urllib.request.build_opener", wraps=original) as build:
            self.assertEqual(call_endpoint(self.world, endpoint, allow_local_http=True)["telemetry"], {})
            self.assertEqual(build.call_args.args[0].proxies, {})

    def test_input_and_response_controls_fail_without_leaking_values(self):
        for endpoint in ("https://@example.com/context", "https://example.com:0/context", " https://example.com", "https://example.com/\nsecret"):
            with self.subTest(endpoint=endpoint), self.assertRaises(TransportError):
                _validate_endpoint(endpoint)
        for token in ("", "has space", "secret\nvalue", "secreté", False):
            with self.subTest(token=token), self.assertRaisesRegex(TransportError, "Invalid authorization token"):
                call_endpoint(self.world, "https://example.com", token=token)
        for headers in ({"Content-Length": "2000001"}, {"Content-Encoding": "gzip"}):
            endpoint, _ = self.endpoint(b"sensitive-body", headers=headers)
            with self.assertRaises(TransportError) as caught:
                call_endpoint(self.world, endpoint, allow_local_http=True)
            self.assertNotIn("sensitive", str(caught.exception))

    def test_slow_drip_body_cannot_extend_the_body_deadline(self):
        endpoint, _ = self.endpoint(b'{"context":{},"telemetry":{}}', delay=0.02)
        started = time.monotonic()
        with self.assertRaisesRegex(TransportError, "timed out"):
            call_endpoint(self.world, endpoint, timeout=0.12, allow_local_http=True)
        self.assertLess(time.monotonic() - started, 0.45)


if __name__ == "__main__":
    unittest.main()
