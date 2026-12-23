import base64
import http.client
import importlib.machinery
import importlib.util
import io
import json
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory


PACKAGE = Path(__file__).resolve().parents[1]
CALLEE_AUTH = PACKAGE / "assets" / "console" / "callee_auth.py"


def load_callee_auth():
    loader = importlib.machinery.SourceFileLoader("console_callee_auth", str(CALLEE_AUTH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class BackendHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        self.server.requests.append({
            "path": self.path,
            "authorization": self.headers.get("Authorization"),
        })
        expected = "Bearer " + self.server.token
        if self.headers.get("Authorization") != expected:
            body = b'{"error":"unauthorized"}'
            self.send_response(401)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        delay = getattr(self.server, "delay", 0)
        if delay:
            time.sleep(delay)
        status = getattr(self.server, "status_code", 200)
        if status != 200:
            body = b'{"error":"backend"}'
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        tools = getattr(self.server, "tools", None) or [{
            "name": "transcribe_audio",
            "description": "ASR",
        }]
        body = json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"tools": tools},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class McpTypeHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        if self.headers.get("Cookie") != "session=ok":
            self.send_response(401)
            self.end_headers()
            return
        if self.path.rstrip("/") == "/v1/service-sources":
            body = json.dumps({
                "success": True,
                "data": self.server.sources,
                "total": len(self.server.sources),
                "pageNum": 1,
                "pageSize": len(self.server.sources),
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        name = self.path.rstrip("/").rsplit("/", 1)[-1]
        server_type = self.server.types.get(name)
        if not server_type:
            self.send_response(404)
            self.end_headers()
            return
        detail = {"name": name, "type": server_type}
        if server_type == "DIRECT_ROUTE":
            detail["services"] = [{"name": getattr(self.server, "service_name", "jenkins-asr.static"), "port": 80}]
            detail["directRouteConfig"] = {"path": getattr(self.server, "route_path", "/mcp")}
        body = json.dumps({
            "success": True,
            "data": detail,
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class IdentityHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        if self.path != "/identity":
            self.send_response(404)
            self.end_headers()
            return
        if self.headers.get("Cookie") != "session=ok":
            self.send_response(401)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("X-Audit-Actor", "synthetic-admin")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")


class CalleeAuthTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.module = load_callee_auth()
        self.store = self.module.GovernanceStore(
            data_dir=self.root / "governance",
            audit_log=self.root / "governance.jsonl",
        )
        self.backend = ThreadingHTTPServer(("127.0.0.1", 0), BackendHandler)
        self.backend.token = "backend-secret"
        self.backend.requests = []
        self.identity = ThreadingHTTPServer(("127.0.0.1", 0), IdentityHandler)
        self.mcp_types = ThreadingHTTPServer(("127.0.0.1", 0), McpTypeHandler)
        self.mcp_types.types = {"asr": "DIRECT_ROUTE", "openapi-demo": "OPEN_API"}
        self.mcp_types.service_name = "jenkins-asr.static"
        self.mcp_types.route_path = "/mcp"
        self.mcp_types.sources = [{
            "name": "jenkins-asr",
            "type": "static",
            "domain": "127.0.0.1:%d" % self.backend.server_address[1],
            "port": 80,
        }]
        self.servers = []
        self.start_server(self.backend)
        self.start_server(self.identity)
        self.start_server(self.mcp_types)
        policy, secrets_doc = self.store.snapshot()
        policy["servers"]["asr"]["backend_url"] = "http://127.0.0.1:%d/mcp" % (
            self.backend.server_address[1]
        )
        self.module.write_json(self.store.policy_path, policy)
        secrets_doc["asr"]["backend"] = "backend-secret"
        secrets_doc["asr"]["entry"] = "entry-secret"
        self.module.write_json(self.store.secrets_path, secrets_doc)
        self.admin = self.module.make_admin_server(
            self.store,
            port=0,
            identity_url="http://127.0.0.1:%d/identity" % self.identity.server_address[1],
            mcp_server_url="http://127.0.0.1:%d/v1/mcpServer/" % self.mcp_types.server_address[1],
            service_sources_url="http://127.0.0.1:%d/v1/service-sources" % self.mcp_types.server_address[1],
        )
        self.auth = self.module.make_auth_server(self.store, port=0)
        self.proxy = self.module.make_proxy_server(self.store, port=0)
        self.start_server(self.admin)
        self.start_server(self.auth)
        self.start_server(self.proxy)

    def tearDown(self):
        for server in reversed(self.servers):
            server.shutdown()
            server.server_close()
        self.temporary.cleanup()

    def start_server(self, server):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.servers.append(server)

    def request(self, port, path, method="GET", body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        payload = None if body is None else json.dumps(body).encode()
        request_headers = dict(headers or {})
        if payload is not None:
            request_headers["Content-Type"] = "application/json"
            request_headers["Content-Length"] = str(len(payload))
        connection.request(method, path, body=payload, headers=request_headers)
        response = connection.getresponse()
        raw = response.read()
        result = response.status, dict(response.headers), raw
        connection.close()
        return result

    def test_discover_uses_backend_credential_and_hides_secrets(self):
        status, _headers, body = self.request(
            self.admin.server_address[1],
            "/servers/asr/discover",
            method="POST",
            headers={"Cookie": "session=ok"},
        )
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["tools"][0]["name"], "transcribe_audio")
        self.assertTrue(payload["backend_credential_configured"])
        self.assertNotIn("backend-secret", body.decode())
        self.assertNotIn("entry-secret", body.decode())
        self.assertEqual(self.backend.requests[0]["authorization"], "Bearer backend-secret")

    def test_new_direct_route_server_can_save_credentials_and_discover(self):
        self.mcp_types.types["created-asr"] = "DIRECT_ROUTE"
        status, _headers, body = self.request(
            self.admin.server_address[1],
            "/servers/created-asr",
            headers={"Cookie": "session=ok"},
        )
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertFalse(payload["backend_credential_configured"])
        self.assertFalse(payload["entry_credential_configured"])
        self.assertNotIn("backend-secret", body.decode())

        status, _headers, body = self.request(
            self.admin.server_address[1],
            "/servers/created-asr/credentials",
            method="PUT",
            headers={"Cookie": "session=ok"},
            body={"backend": "backend-secret", "entry": "entry-secret"},
        )
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertTrue(payload["backend_credential_configured"])
        self.assertTrue(payload["entry_credential_configured"])
        self.assertNotIn("backend-secret", body.decode())
        self.assertNotIn("entry-secret", body.decode())

        status, _headers, body = self.request(
            self.admin.server_address[1],
            "/servers/created-asr/discover",
            method="POST",
            headers={"Cookie": "session=ok"},
            body={},
        )
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["tools"][0]["name"], "transcribe_audio")
        self.assertEqual(self.backend.requests[-1]["authorization"], "Bearer backend-secret")

    def test_unrestricted_tool_allows_and_records_user_id(self):
        self.store.discover("asr")
        status, headers, _body = self.request(
            self.auth.server_address[1],
            "/authorize/asr",
            method="POST",
            body={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "transcribe_audio",
                    "_meta": {"io.geekclaw/authContext": {"user_id": "user-a"}},
                },
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("x-mcp-user"), "user-a")
        records = [
            json.loads(line)
            for line in (self.root / "governance.jsonl").read_text().splitlines()
        ]
        self.assertEqual(records[-1]["user_id"], "user-a")
        self.assertEqual(records[-1]["decision"], "allow")

    def test_role_restricted_tool_denies_unknown_user_and_allows_role_member(self):
        self.store.discover("asr")
        self.store.save_roles([{"name": "asr-user", "users": ["user-a"]}])
        self.store.save_server("asr", {
            "tool_roles": {"transcribe_audio": ["asr-user"]},
        })
        denied = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "transcribe_audio",
                "_meta": {"io.geekclaw/authContext": {"user_id": "user-b"}},
            },
        }
        status, _headers, body = self.request(
            self.auth.server_address[1], "/authorize/asr", method="POST", body=denied
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body), {"error": "tool_denied"})

        allowed = dict(denied)
        allowed["params"] = {
            "name": "transcribe_audio",
            "_meta": {"io.geekclaw/authContext": {"user_id": "user-a"}},
        }
        status, headers, _body = self.request(
            self.auth.server_address[1], "/authorize/asr", method="POST", body=allowed
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("x-mcp-user"), "user-a")
        self.assertEqual(headers.get("x-mvp-user"), "user-a")

    def test_tools_list_keeps_backend_credential_when_entry_mismatches(self):
        status, headers, _body = self.request(
            self.auth.server_address[1],
            "/authorize/asr",
            method="POST",
            body={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Authorization"), "Bearer backend-secret")

        status, headers, _body = self.request(
            self.auth.server_address[1],
            "/authorize/asr",
            method="POST",
            body={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": "Bearer entry-secret"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Authorization"), "Bearer backend-secret")

    def test_front_destination_keeps_real_backend_url(self):
        original = "http://127.0.0.1:%d/mcp" % self.backend.server_address[1]
        self.mcp_types.service_name = "mcp-callee-front.static"
        self.mcp_types.route_path = "/mcp/asr"
        self.mcp_types.sources = [{
            "name": "mcp-callee-front",
            "type": "static",
            "domain": "127.0.0.1:19185",
            "port": 80,
        }]
        status, _headers, body = self.request(
            self.admin.server_address[1],
            "/servers/asr",
            headers={"Cookie": "session=ok"},
        )
        self.assertEqual(status, 200)
        policy, _secrets = self.store.snapshot()
        self.assertEqual(policy["servers"]["asr"]["backend_url"], self.module.DEFAULT_SERVERS["asr"])
        self.store.ensure_server("asr", original)
        policy, _secrets = self.store.snapshot()
        self.assertEqual(policy["servers"]["asr"]["backend_url"], original)
        self.store.ensure_server("asr", "http://127.0.0.1:19185/mcp/asr")
        policy, _secrets = self.store.snapshot()
        self.assertEqual(policy["servers"]["asr"]["backend_url"], self.module.DEFAULT_SERVERS["asr"])

    def test_initialize_forwards_backend_credential(self):
        status, _headers, _body = self.request(
            self.proxy.server_address[1],
            "/mcp/asr",
            method="POST",
            headers={"Authorization": "Bearer entry-secret"},
            body={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "probe", "version": "0"},
                },
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.backend.requests[-1]["authorization"], "Bearer backend-secret")

    def test_tools_call_forwards_caller_authorization(self):
        self.store.discover("asr")
        status, _headers, _body = self.request(
            self.proxy.server_address[1],
            "/mcp/asr",
            method="POST",
            headers={"Authorization": "Bearer caller-jwt"},
            body={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "transcribe_audio",
                    "_meta": {"io.geekclaw/authContext": {"user_id": "user-a"}},
                },
            },
        )
        self.assertEqual(status, 401)
        self.assertEqual(self.backend.requests[-1]["authorization"], "Bearer caller-jwt")

    def test_admin_requires_console_identity(self):
        status, _headers, body = self.request(self.admin.server_address[1], "/roles")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body), {"error": "unauthorized"})

    def test_openapi_backend_cannot_use_backend_discovery_credential(self):
        policy, secrets_doc = self.store.snapshot()
        policy["servers"]["openapi-demo"] = {
            "backend_url": "http://127.0.0.1:%d/mcp" % self.backend.server_address[1],
            "tools": [{"name": "list_items", "description": "OpenAPI"}],
            "tool_roles": {},
            "discovered_at": "",
            "protection": {},
        }
        self.module.write_json(self.store.policy_path, policy)
        secrets_doc["openapi-demo"] = {"backend": "backend-secret", "entry": "entry-secret"}
        self.module.write_json(self.store.secrets_path, secrets_doc)

        status, _headers, body = self.request(
            self.admin.server_address[1],
            "/servers/openapi-demo/credentials",
            method="PUT",
            headers={"Cookie": "session=ok"},
            body={"backend": "should-not-save"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "backend_discovery_unsupported"})

        status, _headers, body = self.request(
            self.admin.server_address[1],
            "/servers/openapi-demo/discover",
            method="POST",
            headers={"Cookie": "session=ok"},
            body={},
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "backend_discovery_unsupported"})

        status, _headers, body = self.request(
            self.admin.server_address[1],
            "/servers/openapi-demo/credentials",
            method="PUT",
            headers={"Cookie": "session=ok"},
            body={"entry": "entry-updated"},
        )
        self.assertEqual(status, 200)
        self.assertNotIn("entry-updated", body.decode())
        self.assertNotIn("should-not-save", body.decode())

    def test_save_protection_roundtrip_without_secrets(self):
        status, _headers, body = self.request(
            self.admin.server_address[1],
            "/servers/asr",
            method="PUT",
            headers={"Cookie": "session=ok"},
            body={
                "protection": {
                    "max_connections": 8,
                    "max_requests": 4,
                    "max_pending_requests": 2,
                    "consecutive_5xx": 3,
                    "interval_seconds": 2,
                    "ejection_seconds": 10,
                }
            },
        )
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["protection"]["max_requests"], 4)
        self.assertEqual(payload["protection"]["consecutive_5xx"], 3)
        self.assertNotIn("backend-secret", body.decode())

    def test_tool_rate_limit_returns_429(self):
        self.store.discover("asr")
        self.store.save_server("asr", {"tool_limits": {"transcribe_audio": {"qps": 1}}})
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "transcribe_audio",
                "_meta": {"io.geekclaw/authContext": {"user_id": "user-a"}},
            },
        }
        first, _headers, _raw = self.request(self.auth.server_address[1], "/authorize/asr", method="POST", body=body)
        second, _headers, raw = self.request(self.auth.server_address[1], "/authorize/asr", method="POST", body=body)
        self.assertEqual(first, 200)
        self.assertEqual(second, 429)
        self.assertEqual(json.loads(raw), {"error": "rate_limited"})

    def test_matched_tools_list_returns_saved_catalog(self):
        self.store.discover("asr")
        before = len(self.backend.requests)
        status, _headers, raw = self.request(
            self.proxy.server_address[1],
            "/mcp/asr",
            method="POST",
            headers={"Authorization": "Bearer entry-secret"},
            body={"jsonrpc": "2.0", "id": 7, "method": "tools/list"},
        )
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertEqual(payload["id"], 7)
        self.assertEqual(payload["result"]["tools"][0]["name"], "transcribe_audio")
        self.assertEqual(len(self.backend.requests), before)

    def test_matched_tools_list_keeps_input_schema(self):
        schema = {
            "type": "object",
            "properties": {
                "secret_env_keys": {"type": "array", "items": {"type": "string"}},
            },
        }
        self.backend.tools = [{
            "name": "transcribe_audio",
            "description": "ASR",
            "inputSchema": schema,
        }]
        self.store.discover("asr")
        status, _headers, raw = self.request(
            self.proxy.server_address[1],
            "/mcp/asr",
            method="POST",
            headers={"Authorization": "Bearer entry-secret"},
            body={"jsonrpc": "2.0", "id": 8, "method": "tools/list"},
        )
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertEqual(payload["result"]["tools"][0]["inputSchema"], schema)

    def test_tool_concurrency_limit_returns_429(self):
        self.store.discover("asr")
        self.store.save_server("asr", {"tool_limits": {"transcribe_audio": {"max_concurrent": 1}}})
        self.backend.delay = 0.4
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "transcribe_audio", "_meta": {"io.geekclaw/authContext": {"user_id": "user-a"}}},
        }
        results = []

        def call():
            status, _headers, raw = self.request(
                self.proxy.server_address[1],
                "/mcp/asr",
                method="POST",
                headers={"Authorization": "Bearer backend-secret"},
                body=body,
            )
            results.append((status, json.loads(raw)))

        first = threading.Thread(target=call)
        first.start()
        time.sleep(0.05)
        call()
        first.join(2)
        self.backend.delay = 0
        statuses = sorted(item[0] for item in results)
        self.assertEqual(statuses, [200, 429])
        self.assertIn({"error": "concurrency_limited"}, [item[1] for item in results])

    def test_backend_failures_eject_then_recover(self):
        self.store.discover("asr")
        self.store.save_server("asr", {"protection": {"consecutive_5xx": 2, "ejection_seconds": 1}})
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "transcribe_audio", "_meta": {"io.geekclaw/authContext": {"user_id": "user-a"}}},
        }
        self.backend.status_code = 500
        headers = {"Authorization": "Bearer backend-secret"}
        first, _headers, _raw = self.request(self.proxy.server_address[1], "/mcp/asr", method="POST", headers=headers, body=body)
        second, _headers, _raw = self.request(self.proxy.server_address[1], "/mcp/asr", method="POST", headers=headers, body=body)
        third, _headers, raw = self.request(self.proxy.server_address[1], "/mcp/asr", method="POST", headers=headers, body=body)
        self.assertEqual(first, 500)
        self.assertEqual(second, 500)
        self.assertEqual(third, 503)
        self.assertEqual(json.loads(raw), {"error": "backend_unavailable"})
        time.sleep(1.1)
        self.backend.status_code = 200
        recovered, _headers, _raw = self.request(self.proxy.server_address[1], "/mcp/asr", method="POST", headers=headers, body=body)
        self.assertEqual(recovered, 200)

    def test_user_catalog_and_excel_import(self):
        status, _headers, body = self.request(
            self.admin.server_address[1],
            "/users",
            method="PUT",
            headers={"Cookie": "session=ok"},
            body={"users": [{"name": "张三", "user_id": "user-a"}]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["users"], [{"name": "张三", "user_id": "user-a"}])

        csv_bytes = "邮箱,用户ID\nlisi@example.com,user-b\n".encode("utf-8")
        status, _headers, body = self.request(
            self.admin.server_address[1],
            "/users/import",
            method="POST",
            headers={"Cookie": "session=ok"},
            body={"filename": "users.csv", "content_base64": base64.b64encode(csv_bytes).decode()},
        )
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["imported"], 1)
        self.assertEqual(
            sorted(payload["users"], key=lambda item: item["user_id"]),
            [{"name": "张三", "user_id": "user-a"}, {"name": "lisi@example.com", "user_id": "user-b"}],
        )

        workbook = io.BytesIO()
        with zipfile.ZipFile(workbook, "w") as archive:
            archive.writestr(
                "xl/worksheets/sheet1.xml",
                """<?xml version="1.0" encoding="UTF-8"?>
                <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
                  <sheetData>
                    <row r="1"><c r="A1" t="inlineStr"><is><t>名称</t></is></c><c r="B1" t="inlineStr"><is><t>用户ID</t></is></c></row>
                    <row r="2"><c r="A2" t="inlineStr"><is><t>王五</t></is></c><c r="B2" t="inlineStr"><is><t>user-c</t></is></c></row>
                  </sheetData>
                </worksheet>""",
            )
        status, _headers, body = self.request(
            self.admin.server_address[1],
            "/users/import",
            method="POST",
            headers={"Cookie": "session=ok"},
            body={"filename": "users.xlsx", "content_base64": base64.b64encode(workbook.getvalue()).decode()},
        )
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["imported"], 1)
        self.assertIn({"name": "王五", "user_id": "user-c"}, payload["users"])

        self.store.save_roles([
            {"name": "asr-user", "users": ["user-a", "user-c"]},
            {"name": "vitaclaw产研", "users": ["user-a"]},
        ])
        self.assertEqual(
            self.store.public_roles(),
            [
                {"name": "asr-user", "users": ["user-a", "user-c"]},
                {"name": "vitaclaw产研", "users": ["user-a"]},
            ],
        )
        status, _headers, body = self.request(
            self.admin.server_address[1],
            "/users",
            method="PUT",
            headers={"Cookie": "session=ok"},
            body={"users": [{"name": "张三", "user_id": "user-a"}]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            self.store.public_roles(),
            [
                {"name": "asr-user", "users": ["user-a"]},
                {"name": "vitaclaw产研", "users": ["user-a"]},
            ],
        )


if __name__ == "__main__":
    unittest.main()
