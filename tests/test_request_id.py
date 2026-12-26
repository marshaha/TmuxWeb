"""request_id 贯穿: X-Request-Id 生成/透传、日志带 id、500 详情带 id。

The id a client sends (or the server mints) must come back on every
response -- including early returns and unhandled 500s -- and must be
the id in the server log lines for that request, so an iOS net-log
line greps straight to the server side.
"""
import asyncio
import logging
import re
import time
import unittest
from pathlib import Path

from fastapi import Request
from fastapi.testclient import TestClient

from tests.fake_terminal import FakeTerminalFactory
from tests.test_tmux_web import FakeRemoteStore, FakeSSHRunner, FakeTmux
from tmux_web import create_app
from tmuxweb import request_id as rid

GENERATED = re.compile(r"^[0-9a-f]{16}$")


class Capture(logging.Handler):
    """Records with the request-id filter applied, as the real handler does."""

    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.addFilter(rid.RequestIdLogFilter())
        self.records = []

    def emit(self, record):
        self.records.append(record)


class ResolveTests(unittest.TestCase):
    def test_well_formed_inbound_id_passes_through(self):
        headers = [(b"host", b"x"), (b"x-request-id", b"Test-Req_1234.abc")]
        self.assertEqual(rid.resolve_request_id(headers), "Test-Req_1234.abc")

    def test_uuid_from_ios_passes_through(self):
        value = "123E4567-E89B-12D3-A456-426614174000"
        headers = [(b"X-Request-Id", value.encode())]
        self.assertEqual(rid.resolve_request_id(headers), value)

    def test_missing_or_malformed_id_is_replaced(self):
        for headers in ([], [(b"x-request-id", b"")],
                        [(b"x-request-id", b"short")],
                        [(b"x-request-id", b"bad id with spaces")],
                        [(b"x-request-id", b"-leading-dash-1234")],
                        [(b"x-request-id", b"x" * 200)]):
            resolved = rid.resolve_request_id(headers)
            self.assertRegex(resolved, GENERATED, headers)

    def test_generated_ids_differ(self):
        self.assertNotEqual(rid.new_request_id(), rid.new_request_id())


class LogFilterTests(unittest.TestCase):
    def test_filter_stamps_context_id_and_dash_outside(self):
        capture = Capture()
        logger = logging.getLogger("tmux_web.test_request_id")
        logger.addHandler(capture)
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        self.addCleanup(logger.removeHandler, capture)
        logger.info("outside")
        with rid.request_id_context("ctx-id-12345678"):
            logger.info("inside")
        self.assertEqual([r.request_id for r in capture.records],
                         ["-", "ctx-id-12345678"])

    def test_install_logging_is_idempotent_and_formats_the_id(self):
        # force: under a test runner install_logging sets only the
        # level, so the suite output is not flooded with log lines
        rid.install_logging(force=True)
        rid.install_logging(force=True)

        def marked(name):
            return [h for h in logging.getLogger(name).handlers
                    if getattr(h, rid._HANDLER_MARKER, False)]

        for name in ("tmux_web", "tmuxweb", "federation", "relay_device"):
            self.assertEqual(len(marked(name)), 1, name)
            for handler in marked(name):
                self.addCleanup(logging.getLogger(name).removeHandler,
                                handler)
        handler = marked("tmux_web")[0]
        record = logging.LogRecord("tmux_web", logging.INFO, __file__, 1,
                                   "hello", (), None)
        with rid.request_id_context("fmt-id-12345678"):
            for log_filter in handler.filters:
                log_filter.filter(record)
        self.assertIn("[fmt-id-12345678] hello", handler.format(record))


class MiddlewareAsgiTests(unittest.TestCase):
    """Pure-ASGI behaviour TestClient cannot show (websocket accept)."""

    def run_middleware(self, scope, messages):
        async def app(scope, receive, send):
            for message in messages:
                await send(message)

        sent = []

        async def send(message):
            sent.append(message)

        asyncio.run(rid.RequestIdMiddleware(app)(scope, None, send))
        return sent

    def test_websocket_accept_carries_the_id(self):
        scope = {"type": "websocket", "path": "/ws/x",
                 "headers": [(b"x-request-id", b"ws-req-12345678")]}
        sent = self.run_middleware(scope, [{"type": "websocket.accept",
                                            "headers": []},
                                           {"type": "websocket.close",
                                            "code": 1000}])
        self.assertIn((b"x-request-id", b"ws-req-12345678"),
                      sent[0]["headers"])
        self.assertEqual(scope["state"]["request_id"], "ws-req-12345678")

    def test_completion_log_policy(self):
        # mutations/failures/slow reads log; fast successful polling
        # GETs and clean websocket closes do not (log flood)
        capture = Capture()
        logger = logging.getLogger("tmux_web")
        logger.addHandler(capture)
        self.addCleanup(logger.removeHandler, capture)
        now = time.monotonic()
        log = rid.RequestIdMiddleware._log_completion
        with rid.request_id_context("policy-req-123456"):
            log({"type": "http", "method": "GET", "path": "/poll"}, 200, now)
            log({"type": "websocket", "path": "/ws/x"}, 1000, now)
            self.assertEqual([r for r in capture.records
                              if r.request_id == "policy-req-123456"], [])
            log({"type": "http", "method": "GET", "path": "/slow"}, 200,
                now - 3)
            log({"type": "http", "method": "GET", "path": "/gone"}, 404, now)
            log({"type": "http", "method": "POST", "path": "/send"}, 200, now)
            log({"type": "websocket", "path": "/ws/x"}, 4403, now)
        mine = [r for r in capture.records
                if r.request_id == "policy-req-123456"]
        self.assertEqual(
            [r.getMessage().split(" ->")[0] for r in mine],
            ["GET /slow", "GET /gone", "POST /send", "WS /ws/x"])

    def test_existing_response_id_is_replaced_not_duplicated(self):
        scope = {"type": "http", "method": "GET", "path": "/x",
                 "headers": []}
        sent = self.run_middleware(scope, [{
            "type": "http.response.start", "status": 200,
            "headers": [(b"x-request-id", b"stale-id-1234567")]}])
        ids = [v for n, v in sent[0]["headers"] if n == b"x-request-id"]
        self.assertEqual(len(ids), 1)
        self.assertRegex(ids[0].decode(), GENERATED)


class RequestIdHttpTests(unittest.TestCase):
    def setUp(self):
        app = create_app(
            FakeTmux(), password="unit-test-admin-password",
            session_secret="unit-test-session-secret",
            terminal_factory=FakeTerminalFactory(),
            share_db=":memory:", queue_db=":memory:",
            needs_you_inbox_db=":memory:", calls_db=":memory:",
            remote_store=FakeRemoteStore(),
            remote_runner_factory=FakeSSHRunner)

        @app.get("/api/test-echo-request-id")
        async def echo(request: Request):
            logging.getLogger("tmux_web").warning("echo-marker")
            return {"state": request.state.request_id,
                    "context": rid.current_request_id()}

        @app.get("/api/test-boom")
        async def boom():
            raise RuntimeError("kaboom token=supersecretvalue")

        self.client = TestClient(app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.capture = Capture()
        logger = logging.getLogger("tmux_web")
        logger.addHandler(self.capture)
        self.addCleanup(logger.removeHandler, self.capture)

    def test_response_gets_a_generated_id(self):
        first = self.client.get("/api/test-echo-request-id")
        second = self.client.get("/api/test-echo-request-id")
        self.assertRegex(first.headers["x-request-id"], GENERATED)
        self.assertNotEqual(first.headers["x-request-id"],
                            second.headers["x-request-id"])
        # state and contextvar agree with the response header
        self.assertEqual(first.json()["state"], first.headers["x-request-id"])
        self.assertEqual(first.json()["context"], first.headers["x-request-id"])

    def test_inbound_id_is_echoed(self):
        resp = self.client.get("/api/test-echo-request-id",
                               headers={"X-Request-Id": "ios-req-12345678"})
        self.assertEqual(resp.headers["x-request-id"], "ios-req-12345678")
        self.assertEqual(resp.json()["state"], "ios-req-12345678")

    def test_malformed_inbound_id_is_replaced(self):
        resp = self.client.get("/api/test-echo-request-id",
                               headers={"X-Request-Id": "bad id!"})
        self.assertRegex(resp.headers["x-request-id"], GENERATED)

    def test_log_lines_during_the_request_carry_the_id(self):
        resp = self.client.get("/api/test-echo-request-id",
                               headers={"X-Request-Id": "log-req-12345678"})
        marker = [r for r in self.capture.records
                  if r.getMessage() == "echo-marker"]
        self.assertEqual(len(marker), 1)
        self.assertEqual(marker[0].request_id, "log-req-12345678")
        self.assertEqual(resp.headers["x-request-id"], "log-req-12345678")

    def test_mutation_completion_log_carries_the_id(self):
        resp = self.client.post(
            "/login", data={"password": "unit-test-admin-password"},
            headers={"X-Request-Id": "login-req-1234567"},
            follow_redirects=False)
        self.assertEqual(resp.headers["x-request-id"], "login-req-1234567")
        lines = [r for r in self.capture.records
                 if r.getMessage().startswith("POST /login ->")]
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0].request_id, "login-req-1234567")

    def test_http_error_response_carries_the_id(self):
        resp = self.client.get("/api/version",
                               headers={"X-Request-Id": "auth-req-1234567"})
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.headers["x-request-id"], "auth-req-1234567")

    def test_unhandled_500_detail_body_header_and_log_agree(self):
        resp = self.client.get("/api/test-boom",
                               headers={"X-Request-Id": "boom-req-1234567"})
        self.assertEqual(resp.status_code, 500)
        self.assertEqual(resp.headers["x-request-id"], "boom-req-1234567")
        body = resp.json()
        self.assertEqual(body["request_id"], "boom-req-1234567")
        self.assertIn("request_id=boom-req-1234567", body["detail"])
        self.assertNotIn("supersecretvalue", body["detail"])
        errors = [r for r in self.capture.records
                  if r.getMessage().startswith("unhandled error GET")]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].request_id, "boom-req-1234567")
        completions = [r for r in self.capture.records
                       if r.getMessage().startswith("GET /api/test-boom -> 500")]
        self.assertEqual(len(completions), 1)
        self.assertEqual(completions[0].request_id, "boom-req-1234567")

    def test_unhandled_500_without_inbound_id_mints_one(self):
        resp = self.client.get("/api/test-boom")
        self.assertEqual(resp.status_code, 500)
        self.assertRegex(resp.headers["x-request-id"], GENERATED)
        self.assertEqual(resp.json()["request_id"],
                         resp.headers["x-request-id"])

    def test_transfer_cors_early_return_carries_and_exposes_the_id(self):
        resp = self.client.options(
            "/t/some-ticket", headers={"Origin": "https://example.com",
                                       "X-Request-Id": "cors-req-1234567"})
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(resp.headers["x-request-id"], "cors-req-1234567")
        self.assertIn("X-Request-Id",
                      resp.headers["access-control-expose-headers"])


class IosNetLogTests(unittest.TestCase):
    def test_ios_logged_data_sends_and_records_the_id(self):
        source = (Path(__file__).resolve().parent.parent
                  / "clients/ios/TmuxWeb/APIClient.swift").read_text(
                      encoding="utf-8")
        # minted at the choke point, response id recorded in the net log
        self.assertIn('setValue(sentId, forHTTPHeaderField: "X-Request-Id")',
                      source)
        self.assertIn('value(forHTTPHeaderField: "X-Request-Id")', source)
        self.assertIn("rid=\\(rid)", source)
        self.assertIn("rid=\\(sentId)", source)


if __name__ == "__main__":
    unittest.main()
