import http.client
import importlib.machinery
import importlib.util
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode


PACKAGE = Path(__file__).resolve().parents[1]
AUDIT_SERVER = PACKAGE / "assets" / "console" / "audit_server.py"


def load_audit_server():
    loader = importlib.machinery.SourceFileLoader(
        "console_audit_server",
        str(AUDIT_SERVER),
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class UserInfoHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def send_body(self, status, body, headers=None):
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.requests.append({
            "path": self.path,
            "cookie": self.headers.get("Cookie"),
            "authorization": self.headers.get("Authorization"),
            "x_test_nonsecret": self.headers.get("X-Test-Nonsecret"),
        })
        if self.path != "/user/info":
            return self.send_body(404, b"{}")
        if self.server.mode == "redirect":
            return self.send_body(
                302,
                b"{}",
                {"Location": "http://127.0.0.1:9/redirected"},
            )
        if self.server.mode == "error":
            return self.send_body(503, b"{}")
        if self.server.mode == "malformed":
            return self.send_body(200, b"not-json")
        if self.server.mode == "reject":
            return self.send_body(401, b"{}")
        body = json.dumps({
            "success": True,
            "message": "ok",
            "data": {
                "name": self.server.actor,
                "password": "must-not-leave",
                "displayName": "Synthetic Admin",
                "avatarUrl": "/synthetic.png",
            },
        }).encode()
        self.send_body(200, body)


class ConsoleAuditTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.data_dir = self.root / "data"
        self.gateway_log = self.root / "gateway.log"
        self.admin_log = self.data_dir / "admin.jsonl"
        self.data_dir.mkdir()
        self.admin_log.write_text("", encoding="utf-8")
        self.gateway_log.write_text("", encoding="utf-8")
        self.servers = []

        self.user_info = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            UserInfoHandler,
        )
        self.user_info.actor = "synthetic-admin"
        self.user_info.mode = "ok"
        self.user_info.requests = []
        self.start_server(self.user_info)
        self.user_info_url = "http://127.0.0.1:%d/user/info" % (
            self.user_info.server_address[1]
        )
        self.audit_server = load_audit_server()
        self.audit = self.audit_server.make_server(
            port=0,
            data_dir=self.data_dir,
            gateway_log=self.gateway_log,
            admin_log=self.admin_log,
            user_info_url=self.user_info_url,
            auth_timeout=0.5,
        )
        self.start_server(self.audit)

    def tearDown(self):
        for server in reversed(self.servers):
            server.shutdown()
            server.server_close()
        self.temporary.cleanup()

    def start_server(self, server):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        server.thread = thread
        self.servers.append(server)

    def request(self, path, method="GET", headers=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1",
            self.audit.server_address[1],
            timeout=2,
        )
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        return response.status, dict(response.getheaders()), raw

    def authenticated_request(self, path):
        return self.request(path, headers={
            "Cookie": "synthetic_session=ok",
            "Authorization": "Session synthetic-auth",
            "X-Test-Nonsecret": "not-proof",
        })

    def write_json_line(self, path, value, mode="a"):
        with path.open(mode, encoding="utf-8") as stream:
            stream.write(json.dumps(value, separators=(",", ":")) + "\n")

    def test_default_gateway_source_is_the_persistent_envoy_stream(self):
        self.assertEqual(
            self.audit_server.GATEWAY_LOG,
            Path("/data/mcp-audit/calls.jsonl"),
        )
        self.assertEqual(
            self.audit_server.GATEWAY_LOG.parent,
            self.audit_server.DATA_DIR,
        )
        self.assertNotEqual(
            self.audit_server.GATEWAY_LOG,
            Path("/var/log/higress/gateway.log"),
        )

    def test_identity_requires_server_confirmation_and_forwards_only_credentials(self):
        status, headers, body = self.request("/identity")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body), {"error": "unauthorized"})
        self.assertEqual(self.user_info.requests, [])

        status, headers, body = self.authenticated_request("/identity")
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-Audit-Actor"], "synthetic-admin")
        self.assertEqual(json.loads(body), {"actor": "synthetic-admin"})
        self.assertEqual(self.user_info.requests, [{
            "path": "/user/info",
            "cookie": "synthetic_session=ok",
            "authorization": "Session synthetic-auth",
            "x_test_nonsecret": None,
        }])
        self.assertNotIn(b"must-not-leave", body)

    def test_identity_rejects_failures_and_never_follows_redirects(self):
        for mode in ("reject", "error", "malformed", "redirect"):
            self.user_info.mode = mode
            status, headers, body = self.authenticated_request("/identity")
            expected = 401 if mode == "reject" else 503
            self.assertEqual(status, expected, mode)
            self.assertNotIn("X-Audit-Actor", headers)
        self.assertEqual(len(self.user_info.requests), 4)

    def test_events_require_valid_session_before_query(self):
        status, headers, body = self.request("/events")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body), {"error": "unauthorized"})
        self.assertNotIn("X-Audit-Actor", headers)

        status, headers, body = self.authenticated_request("/events")
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-Audit-Actor"], "synthetic-admin")
        self.assertEqual(json.loads(body), {"events": []})

    def test_ingestion_redaction_filters_restart_rotation_and_deduplication(self):
        config = {
            "kind": "config",
            "time": "2026-12-02T10:00:00Z",
            "actor": "admin",
            "method": "POST",
            "uri": "/admin/config?token=CONFIG_SECRET",
            "status": 200,
            "request_id": "cfg-1",
            "service": "mcp-gateway",
            "action": "publish",
            "outcome": "success",
            "resource": "demo-service",
            "summary": [
                "工具配置",
                "后端",
                "RAW_SECRET",
                "后端=RAW_SECRET",
            ],
            "authorization": "Bearer CONFIG_SECRET",
            "body": "CONFIG_SECRET",
        }
        success = {
            "start_time": "2026-12-02T10:01:00.123Z",
            "request_id": "11111111-1111-4111-8111-111111111111",
            "mcp_user": "employee-a",
            "mcp_tool": "raw-tool",
            "mcp_method": "tools/call",
            "response_code": "200",
            "http_status_before_mcp": "201",
            "duration": "26",
            "path": "/rewritten?token=PATH_SECRET",
            "audit_path": "/mcp-servers/catalog/tools?token=PATH_SECRET",
            "audit_consumer": "trusted-consumer",
            "audit_tool": "read_case",
            "audit_method": "tools/call",
            "audit_outcome": "success",
            "Authorization": "Bearer LOG_SECRET",
            "request_body": "LOG_SECRET",
        }
        denied = {
            "start_time": "2026-12-02T10:02:00Z",
            "request_id": "22222222-2222-4222-8222-222222222222",
            "response_code": "403",
            "http_status_before_mcp": "403",
            "path": "/mcp?token=PATH_SECRET",
            "audit_consumer": "catalog",
            "audit_tool": "write_case",
            "audit_method": "tools/call",
        }
        error = {
            "start_time": "2026-12-02T10:03:00Z",
            "request_id": "33333333-3333-4333-8333-333333333333",
            "mcp_user": "employee-b",
            "response_code": "200",
            "http_status_before_mcp": "409",
            "path": "/mcp",
            "audit_consumer": "records",
            "audit_tool": "create_record",
            "audit_method": "tools/call",
        }
        unknown = {
            "start_time": "2026-12-02T10:04:00Z",
            "request_id": "44444444-4444-4444-8444-444444444444",
            "mcp_user": "employee-c",
            "response_code": "200",
            "http_status_before_mcp": "-",
            "path": "/mcp",
            "audit_consumer": "records",
            "audit_tool": "read_record",
            "audit_method": "tools/call",
        }
        missing_response = {
            "start_time": "2026-12-02T10:04:30Z",
            "request_id": "66666666-6666-4666-8666-666666666666",
            "mcp_user": "employee-c",
            "http_status_before_mcp": "201",
            "path": "/mcp",
            "audit_consumer": "records",
            "audit_tool": "read_record",
            "audit_method": "tools/call",
        }
        self.write_json_line(self.admin_log, config)
        for record in (success, denied, error, unknown, missing_response):
            self.write_json_line(self.gateway_log, record)
        self.write_json_line(self.gateway_log, {
            "start_time": "2026-12-02T10:05:00Z",
            "path": "/healthz",
            "response_code": "200",
        })
        with self.gateway_log.open("a", encoding="utf-8") as stream:
            stream.write("not-json\n")

        status, headers, body = self.authenticated_request("/events?limit=999")
        self.assertEqual(status, 200)
        events = json.loads(body)["events"]
        self.assertEqual(len(events), 6)
        self.assertLessEqual(len(events), self.audit_server.MAX_LIMIT)
        self.assertEqual(
            set(events[0]),
            {
                "time", "kind", "actor", "service", "tool", "action",
                "outcome", "status", "request_id", "duration_ms", "resource",
                "summary",
            },
        )
        by_request = {event["request_id"]: event for event in events}
        self.assertEqual(by_request["cfg-1"]["kind"], "config")
        self.assertEqual(by_request["cfg-1"]["resource"], "demo-service")
        self.assertEqual(by_request["cfg-1"]["summary"], ["后端", "工具配置"])
        success_event = by_request[success["request_id"]]
        self.assertEqual(success_event["actor"], "trusted-consumer")
        self.assertEqual(success_event["service"], "catalog")
        self.assertEqual(success_event["tool"], "read_case")
        self.assertEqual(success_event["action"], "tools/call")
        self.assertEqual(success_event["outcome"], "success")
        self.assertEqual(success_event["duration_ms"], 26)
        self.assertEqual(by_request[denied["request_id"]]["outcome"], "denied")
        self.assertEqual(by_request[error["request_id"]]["outcome"], "error")
        self.assertEqual(by_request[unknown["request_id"]]["outcome"], "unknown")
        self.assertEqual(
            by_request[missing_response["request_id"]]["outcome"],
            "unknown",
        )
        for secret in (
            "CONFIG_SECRET", "PATH_SECRET", "LOG_SECRET", "RAW_SECRET",
            "must-not-leave",
        ):
            self.assertNotIn(secret, body.decode())

        filtered_path = "/events?" + urlencode({
            "actor": "trusted-consumer",
            "service": "catalog",
            "tool": "read_case",
            "result": "success",
            "request_id": success["request_id"],
            "from": "2026-12-02T10:01:00Z",
            "to": "2026-12-02T10:02:00Z",
        })
        status, headers, body = self.authenticated_request(filtered_path)
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(body)["events"]), 1)

        self.write_json_line(self.admin_log, config)
        self.write_json_line(self.gateway_log, success)
        status, headers, body = self.authenticated_request("/events")
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(body)["events"]), 6)

        restarted = self.audit_server.AuditStore(
            data_dir=self.data_dir,
            gateway_log=self.gateway_log,
            admin_log=self.admin_log,
        )
        restarted.sync()
        self.assertEqual(len(restarted.query({})), 6)
        self.write_json_line(self.admin_log, {
            "kind": "config",
            "time": "2026-12-02T10:06:00Z",
            "actor": "admin",
            "status": 200,
            "request_id": "cfg-2",
            "service": "mcp-gateway",
            "action": "update",
            "outcome": "success",
            "resource": "demo-service",
        })
        restarted.sync()
        self.assertEqual(len(restarted.query({})), 7)

        rotated = self.root / "gateway.log.1"
        self.gateway_log.rename(rotated)
        self.gateway_log.write_text("", encoding="utf-8")
        self.write_json_line(self.gateway_log, {
            "start_time": "2026-12-02T10:07:00Z",
            "request_id": "55555555-5555-4555-8555-555555555555",
            "mcp_user": "employee-d",
            "response_code": "200",
            "http_status_before_mcp": "200",
            "path": "/mcp",
            "audit_consumer": "catalog",
            "audit_tool": "read_case",
            "audit_method": "tools/call",
        })
        restarted.sync()
        restarted.sync()
        self.assertEqual(len(restarted.query({})), 8)

        self.gateway_log.write_text(
            json.dumps({
                "start_time": "2026-12-02T10:08:00Z",
                "request_id": "77777777-7777-4777-8777-777777777777",
                "mcp_user": "employee-e",
                "response_code": "200",
                "http_status_before_mcp": "200",
                "path": "/mcp",
                "audit_consumer": "catalog",
                "audit_tool": "read_case",
                "audit_method": "tools/call",
                "ignored_padding": "x" * 1024,
            }, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        restarted.sync()
        self.assertEqual(len(restarted.query({})), 9)

    def test_type_filter_separates_call_discovery_and_config(self):
        self.write_json_line(self.admin_log, {
            "kind": "config",
            "time": "2026-12-02T10:00:00Z",
            "actor": "admin",
            "status": 200,
            "request_id": "cfg-type",
            "service": "mcp-gateway",
            "action": "publish",
            "outcome": "success",
        })
        self.write_json_line(self.gateway_log, {
            "start_time": "2026-12-02T10:01:00Z",
            "request_id": "11111111-1111-4111-8111-111111111111",
            "audit_path": "/mcp-servers/asr",
            "audit_method": "tools/call",
            "audit_tool": "transcribe_audio",
            "mcp_user": "employee-a",
            "response_code": "200",
            "audit_outcome": "success",
        })
        self.write_json_line(self.gateway_log, {
            "start_time": "2026-12-02T10:02:00Z",
            "request_id": "22222222-2222-4222-8222-222222222222",
            "audit_path": "/mcp-servers/asr",
            "audit_method": "tools/list",
            "response_code": "200",
            "audit_outcome": "success",
        })
        status, _headers, body = self.authenticated_request("/events?type=call")
        self.assertEqual(status, 200)
        calls = json.loads(body)["events"]
        self.assertEqual([event["action"] for event in calls], ["tools/call"])
        status, _headers, body = self.authenticated_request("/events?type=discovery")
        self.assertEqual(status, 200)
        discoveries = json.loads(body)["events"]
        self.assertEqual([event["action"] for event in discoveries], ["tools/list"])
        status, _headers, body = self.authenticated_request("/events?type=config")
        self.assertEqual(status, 200)
        configs = json.loads(body)["events"]
        self.assertEqual([event["kind"] for event in configs], ["config"])
        status, _headers, body = self.authenticated_request("/events?type=visit")
        self.assertEqual(status, 400)

    def test_tools_call_keeps_governance_actor_when_access_log_has_none(self):
        request_id = "ad835cf8-f8e5-450c-8e9c-d0674baf01c2"
        self.write_json_line(self.gateway_log, {
            "start_time": "2026-12-22T12:33:18.613Z",
            "request_id": request_id,
            "audit_path": "/mcp-servers/asr",
            "audit_method": "tools/call",
            "audit_tool": "transcribe_audio",
            "response_code": "200",
            "audit_outcome": "success",
        })
        self.write_json_line(self.data_dir / "governance.jsonl", {
            "time": "2026-12-22T12:33:24.134Z",
            "request_id": request_id,
            "service": "asr",
            "method": "tools/call",
            "tool": "transcribe_audio",
            "user_id": "employee-a",
            "decision": "allow",
            "reason": "authorized",
            "status": 200,
            "elapsed_ms": 5520.001,
        })
        status, _headers, body = self.authenticated_request(
            "/events?request_id=" + request_id
        )
        self.assertEqual(status, 200)
        events = json.loads(body)["events"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["actor"], "employee-a")
        self.assertEqual(events[0]["action"], "tools/call / authorized")
        self.assertEqual(events[0]["tool"], "transcribe_audio")
        status, _headers, body = self.authenticated_request("/events?actor=unknown")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["events"], [])

    def test_invalid_query_and_method_are_rejected(self):
        status, headers, body = self.authenticated_request("/events?limit=zero")
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "invalid_query"})

        status, headers, body = self.request(
            "/events",
            method="POST",
            headers={
                "Cookie": "synthetic_session=ok",
                "Authorization": "Session synthetic-auth",
            },
        )
        self.assertEqual(status, 405)

    def test_mcp_identity_precedence_legacy_records_and_unknown_success(self):
        records = [
            {
                "start_time": "2026-12-02T11:00:00Z",
                "request_id": "81818181-8181-4181-8181-818181818181",
                "audit_path": "/mcp-servers/catalog/tools",
                "audit_consumer": "key-consumer",
                "mcp_user": "employee-a",
                "response_code": "200",
                "http_status_before_mcp": "200",
                "audit_tool": "read_case",
                "audit_method": "tools/call",
            },
            {
                "start_time": "2026-12-02T11:01:00Z",
                "request_id": "91919191-9191-4191-8191-919191919191",
                "audit_path": "/mcp",
                "mcp_user": "employee-b",
                "response_code": "200",
                "http_status_before_mcp": "200",
                "audit_tool": "read_case",
                "audit_method": "tools/call",
                "audit_outcome": "success",
            },
            {
                "start_time": "2026-12-02T11:02:00Z",
                "request_id": "02020202-0202-4202-8202-020202020202",
                "path": "/mcp",
                "audit_consumer": "legacy-consumer",
                "mcp_user": "legacy-employee",
                "response_code": "403",
                "http_status_before_mcp": "403",
                "audit_tool": "write_case",
                "audit_method": "tools/call",
            },
        ]
        for record in records:
            self.write_json_line(self.gateway_log, record)

        status, headers, body = self.authenticated_request("/events")
        self.assertEqual(status, 200)
        events = json.loads(body)["events"]
        by_request = {event["request_id"]: event for event in events}
        self.assertEqual(
            by_request[records[0]["request_id"]]["actor"],
            "key-consumer",
        )
        self.assertEqual(
            by_request[records[0]["request_id"]]["service"],
            "catalog",
        )
        self.assertEqual(
            by_request[records[0]["request_id"]]["outcome"],
            "unknown",
        )
        self.assertEqual(
            by_request[records[1]["request_id"]]["actor"],
            "employee-b",
        )
        self.assertEqual(
            by_request[records[1]["request_id"]]["service"],
            "unknown",
        )
        self.assertEqual(
            by_request[records[1]["request_id"]]["outcome"],
            "success",
        )
        self.assertEqual(
            by_request[records[2]["request_id"]]["actor"],
            "unknown",
        )
        self.assertEqual(
            by_request[records[2]["request_id"]]["service"],
            "unknown",
        )
        self.assertEqual(
            by_request[records[2]["request_id"]]["outcome"],
            "denied",
        )

    def test_config_start_and_finish_show_last_finish_and_orphan_unknown(self):
        request_id = "cfg-paired"
        self.write_json_line(self.admin_log, {
            "kind": "config",
            "phase": "start",
            "time": "2026-12-02T12:00:00Z",
            "actor": "admin",
            "status": 202,
            "request_id": request_id,
            "service": "catalog",
            "action": "publish-start",
            "outcome": "success",
            "resource": "casebook",
        })
        self.write_json_line(self.admin_log, {
            "kind": "config",
            "phase": "finish",
            "time": "2026-12-02T12:00:01Z",
            "actor": "admin",
            "status": 200,
            "request_id": request_id,
            "service": "catalog",
            "action": "publish",
            "outcome": "error",
            "resource": "casebook",
        })
        self.write_json_line(self.admin_log, {
            "kind": "config",
            "phase": "finish",
            "time": "2026-12-02T12:00:02Z",
            "actor": "admin",
            "status": 200,
            "request_id": request_id,
            "service": "catalog",
            "action": "publish",
            "outcome": "success",
            "resource": "casebook",
        })
        self.write_json_line(self.admin_log, {
            "kind": "config",
            "phase": "start",
            "time": "2026-12-02T12:01:00Z",
            "actor": "admin",
            "status": 202,
            "request_id": "cfg-orphan",
            "service": "catalog",
            "action": "update",
            "outcome": "success",
            "resource": "casebook",
        })

        status, headers, body = self.authenticated_request("/events")
        self.assertEqual(status, 200)
        events = json.loads(body)["events"]
        paired = [
            event for event in events
            if event["request_id"] == request_id
        ]
        self.assertEqual(len(paired), 1)
        self.assertEqual(paired[0]["time"], "2026-12-02T12:00:02.000Z")
        self.assertEqual(paired[0]["action"], "publish")
        self.assertEqual(paired[0]["outcome"], "success")

        orphan = [
            event for event in events
            if event["request_id"] == "cfg-orphan"
        ]
        self.assertEqual(len(orphan), 1)
        self.assertEqual(orphan[0]["action"], "update")
        self.assertEqual(orphan[0]["outcome"], "unknown")

    def test_parse_tools_payload_accepts_json_and_sse(self):
        json_body = json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "tools": [
                    {"name": "transcribe_audio", "description": "Turn audio into text"},
                    {"name": "", "description": "ignored"},
                ]
            },
        }).encode()
        self.assertEqual(
            self.audit_server.parse_tools_payload(json_body),
            [{"name": "transcribe_audio", "description": "Turn audio into text"}],
        )
        sse_body = (
            b"event: message\n"
            b'data: {"jsonrpc":"2.0","id":1,"result":{"tools":[{"name":"ocr_parse_document","description":"Parse"}]}}\n\n'
        )
        self.assertEqual(
            self.audit_server.parse_tools_payload(sse_body),
            [{"name": "ocr_parse_document", "description": "Parse"}],
        )

    def test_tools_require_session_and_return_backend_names(self):
        class ToolsHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                if self.path != "/mcp-servers/asr":
                    self.send_response(404)
                    self.end_headers()
                    return
                body = json.dumps({
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "tools": [
                            {"name": "transcribe_audio", "description": "Turn audio into text"}
                        ]
                    },
                }).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        gateway = ThreadingHTTPServer(("127.0.0.1", 0), ToolsHandler)
        self.start_server(gateway)
        self.audit.gateway_port = gateway.server_address[1]

        status, headers, body = self.request("/tools?name=asr")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body), {"error": "unauthorized"})
        self.assertNotIn("X-Audit-Actor", headers)

        status, headers, body = self.authenticated_request("/tools?name=asr")
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-Audit-Actor"], "synthetic-admin")
        self.assertEqual(json.loads(body), {
            "name": "asr",
            "tools": [
                {"name": "transcribe_audio", "description": "Turn audio into text"}
            ],
        })

        status, headers, body = self.authenticated_request("/tools?name=../asr")
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "invalid_query"})


if __name__ == "__main__":
    unittest.main()
