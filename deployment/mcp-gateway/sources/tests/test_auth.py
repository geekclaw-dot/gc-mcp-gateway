import base64
import hashlib
import http.client
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

MVP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MVP_DIR))

from auth import server as auth_server
from fixtures import server as fixture_server


ALL_TOOLS = [
    "get_materials",
    "get_supplement_status",
    "register_supplement",
    "get_operation",
]
REVIEWER_TOOLS = ["get_materials", "get_supplement_status", "get_operation"]
POLICY = {
    "platform_token": "__SYNTHETIC_EXAMPLE_VALUE__",
    "tools": ALL_TOOLS,
    "roles": {
        "reviewer": REVIEWER_TOOLS,
        "approver": ALL_TOOLS,
    },
}


class SlowSSOHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_POST(self):
        time.sleep(0.2)
        body = b'{"active":true,"user_id":"slow-user","roles":["reviewer"]}'
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except BrokenPipeError:
            pass


class UnsafeIdentitySSOHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_POST(self):
        body = json.dumps({
            "active": True,
            "user_id": "unsafe\r\nX-Injected: yes",
            "roles": ["reviewer"],
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class IntrospectionHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        self.server.requests.append({
            "body": body,
            "authorization": self.headers.get("Authorization"),
            "content_type": self.headers.get("Content-Type"),
        })
        token = parse_qs(body.decode())["token"][0]
        if token == "rejected-client":
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if token == "inactive-token":
            claims = {"active": False}
        elif token in ("expired-but-active", "malformed-expiry"):
            claims = {"active": True, "sub": "oidc-user", "realm_access": {"roles": ["reviewer"]},
                      "exp": int(time.time()) if token == "expired-but-active" else "not-a-date"}
        elif token == "malformed-token":
            claims = {"active": True, "sub": "bad\r\nuser",
                      "realm_access": {"roles": ["reviewer"]}}
        elif token == "no-realm-access":
            claims = {"active": True, "sub": "user-none"}
        elif token == "empty-realm-access":
            claims = {"active": True, "sub": "user-none", "realm_access": {}}
        elif token == "realm-access-string":
            claims = {"active": True, "sub": "user-none", "realm_access": "reviewer"}
        elif token == "realm-access-null":
            claims = {"active": True, "sub": "user-none", "realm_access": None}
        elif token == "roles-string":
            claims = {"active": True, "sub": "user-none",
                      "realm_access": {"roles": "reviewer"}}
        elif token == "roles-null":
            claims = {"active": True, "sub": "user-none",
                      "realm_access": {"roles": None}}
        else:
            claims = {"active": True, "sub": "oidc-user",
                      "realm_access": {"roles": ["reviewer"]},
                      "sid": "oidc-session"}
        response_body = json.dumps(claims).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response_body)))
        self.end_headers()
        self.wfile.write(response_body)


class VitaClawAuthorityHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def send_json(self, status, value):
        response_body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response_body)))
        self.end_headers()
        self.wfile.write(response_body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        self.server.requests.append({
            "method": "POST",
            "path": self.path,
            "body": body,
            "authorization": self.headers.get("Authorization"),
        })
        token = json.loads(body)["token"]
        if token == "invalid-token":
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if token == "validator-failure":
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        identities = {
            "valid-token": ("verified-user", "tenant-1", "session-1"),
            "optional-audit-missing": ("optional-user", "tenant-1", None),
            "missing-persona": ("missing-user", "tenant-1", "session-1"),
            "malformed-persona": ("malformed-user", "tenant-1", "session-1"),
            "failed-persona": ("failed-user", "tenant-1", "session-1"),
        }
        user_id, tenant_id, session_id = identities[token]
        response = {
            "valid": True,
            "user_id": user_id,
            "tenant_id": tenant_id,
            "roles": ["approver"],
            "is_admin": True,
        }
        if session_id is not None:
            response["session_id"] = session_id
        self.send_json(200, response)

    def do_GET(self):
        parsed = auth_server.urlsplit(self.path)
        self.server.requests.append({
            "method": "GET",
            "path": self.path,
            "body": None,
            "authorization": self.headers.get("Authorization"),
        })
        if parsed.path.startswith("/users/me/agents/"):
            if parsed.path != "/users/me/agents/default/profile-runtime" or parsed.query:
                self.send_json(404, {})
                return
            self.send_json(200, {"agent": {
                "id": getattr(self.server, "profile_agent_id", "default"),
                "template": {"slug": "reviewer"},
            }})
            return
        if "/missing-user/" in parsed.path:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if "/malformed-user/" in parsed.path:
            self.send_json(200, {"template": {"slug": None}})
            return
        if "/failed-user/" in parsed.path:
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_json(200, {"template": {"slug": "reviewer"}})


class AuthContractTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.policy_path = Path(self.tempdir.name) / "policy.json"
        self.write_policy(POLICY)
        self.audit = io.StringIO()
        self.servers = []

        self.sso_url = self.start_sso(fixture_server.Handler)
        self.auth_base = self.start_auth(self.sso_url, timeout=0.5)

    def tearDown(self):
        for httpd, thread in reversed(self.servers):
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)
        self.tempdir.cleanup()

    def start_server(self, handler):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.servers.append((httpd, thread))
        return httpd

    def start_sso(self, handler):
        httpd = self.start_server(handler)
        return "http://127.0.0.1:%d/sso/verify" % httpd.server_address[1]

    def start_introspection(self):
        httpd = self.start_server(IntrospectionHandler)
        httpd.requests = []
        return httpd, "http://127.0.0.1:%d/introspect" % httpd.server_address[1]

    def start_vitaclaw_authority(self):
        httpd = self.start_server(VitaClawAuthorityHandler)
        httpd.requests = []
        base_url = "http://127.0.0.1:%d" % httpd.server_address[1]
        return httpd, base_url + "/auth/validate", base_url + "/internal/users"

    def start_auth(self, sso_url, timeout, **options):
        httpd = auth_server.make_server(
            ("127.0.0.1", 0),
            policy_path=self.policy_path,
            sso_url=sso_url,
            sso_timeout=timeout,
            audit_stream=self.audit,
            **options,
        )
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.servers.append((httpd, thread))
        return "http://127.0.0.1:%d" % httpd.server_address[1]

    def write_policy(self, value):
        next_path = self.policy_path.with_suffix(".next")
        next_path.write_text(json.dumps(value), encoding="utf-8")
        os.replace(next_path, self.policy_path)

    def request(self, method="POST", payload=None, token="__SYNTHETIC_EXAMPLE_VALUE__",
                headers=None, path="/authorize", raw=None):
        body = raw
        if body is None and payload is not None:
            body = json.dumps(payload).encode()
        request_headers = {"Content-Type": "application/json"}
        if token is not None:
            request_headers["Authorization"] = "Bearer " + token
        request_headers.update(headers or {})

        parsed = auth_server.urlsplit(self.auth_base + path)
        connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=2)
        connection.request(method, parsed.path, body=body, headers=request_headers)
        response = connection.getresponse()
        response_body = response.read()
        connection.close()
        return response.status, response.headers, response_body

    def json_request(self, *args, expected=200, **kwargs):
        status, headers, body = self.request(*args, **kwargs)
        self.assertEqual(status, expected, body)
        return json.loads(body), headers

    def call_tool(self, token, tool):
        return {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": tool, "arguments": {}}}

    def test_healthz_and_platform_discovery_contract(self):
        health, _ = self.json_request("GET", token=None, path="/healthz")
        self.assertEqual(health, {"status": "ok"})

        self.json_request(payload={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                   "params": {}})
        self.json_request(payload={"jsonrpc": "2.0", "method": "notifications/initialized"})
        _, headers = self.json_request(payload={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual(headers["X-Mvp-User"], "platform")
        self.assertEqual(headers["X-Mvp-Principal-Type"], "platform")
        self.assertEqual(headers["X-Mvp-Method"], "tools/list")
        self.assertIsNone(headers["X-Mvp-Tool"])
        self.assertEqual(headers["X-Envoy-Allow-Mcp-Tools"], ",".join(ALL_TOOLS))

        self.json_request(
            payload=self.call_tool("__SYNTHETIC_EXAMPLE_VALUE__", "register_supplement"),
            headers={
                "X-Mvp-User": "forged-approver",
                "X-Mvp-Principal-Type": "employee",
                "X-Envoy-Allow-Mcp-Tools": "register_supplement",
            },
            expected=403,
        )

    def test_employee_permissions_are_derived_from_verified_roles(self):
        _, headers = self.json_request(
            payload={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            token="demo-user-a",
        )
        self.assertEqual(headers["X-Mvp-User"], "user-a")
        self.assertEqual(headers["X-Mvp-Principal-Type"], "employee")

        self.json_request(
            payload={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            token="demo-user-a",
            expected=403,
        )
        _, headers = self.json_request(
            payload=self.call_tool("demo-user-a", "get_materials"),
            token="demo-user-a",
            headers={"X-Mvp-Limit-Key": "forged"},
        )
        self.assertEqual(headers["X-Mvp-Tool"], "get_materials")
        self.assertEqual(headers["X-Mvp-Limit-Key"], "user-a:get_materials")
        self.assertEqual(headers["X-Envoy-Allow-Mcp-Tools"], ",".join(REVIEWER_TOOLS))

        self.json_request(
            payload=self.call_tool("demo-user-a", "register_supplement"),
            token="demo-user-a",
            expected=403,
        )
        _, headers = self.json_request(
            payload=self.call_tool("demo-user-b", "register_supplement"),
            token="demo-user-b",
        )
        self.assertEqual(headers["X-Mvp-User"], "user-b")
        self.assertEqual(headers["X-Envoy-Allow-Mcp-Tools"], ",".join(ALL_TOOLS))

    def test_unknown_and_expired_tokens_are_401(self):
        for token in ("demo-expired", "unknown-secret"):
            body, _ = self.json_request(payload=self.call_tool(token, "get_materials"),
                                        token=token, expected=401)
            self.assertEqual(body["error"], "unauthorized")

    def test_sso_unavailable_and_timeout_are_503(self):
        self.json_request(payload=self.call_tool("demo-sso-unavailable", "get_materials"),
                          token="demo-sso-unavailable", expected=503)

        slow_url = self.start_sso(SlowSSOHandler)
        self.auth_base = self.start_auth(slow_url, timeout=0.05)
        started = time.monotonic()
        self.json_request(payload=self.call_tool("slow-token", "get_materials"),
                          token="slow-token", expected=503)
        self.assertLess(time.monotonic() - started, 0.5)

    def test_empty_grants_and_forged_headers_are_denied(self):
        empty_policy = {**POLICY, "roles": {"reviewer": [], "approver": ALL_TOOLS}}
        self.write_policy(empty_policy)
        self.json_request(
            payload=self.call_tool("demo-user-a", "get_materials"),
            token="demo-user-a",
            headers={"X-Envoy-Allow-Mcp-Tools": "get_materials"},
            expected=403,
        )

        self.write_policy(POLICY)
        self.json_request(
            payload=self.call_tool("demo-user-a", "register_supplement"),
            token="demo-user-a",
            headers={
                "X-Mvp-User": "user-b",
                "X-Mvp-Principal-Type": "employee",
                "X-Mvp-Tool": "register_supplement",
                "X-Envoy-Allow-Mcp-Tools": "register_supplement",
            },
            expected=403,
        )
        _, headers = self.json_request(
            payload=self.call_tool("demo-user-a", "get_materials"),
            token="demo-user-a",
            headers={"X-Mvp-User": "forged-user",
                     "X-Envoy-Allow-Mcp-Tools": "register_supplement"},
        )
        self.assertEqual(headers["X-Mvp-User"], "user-a")
        self.assertEqual(headers["X-Envoy-Allow-Mcp-Tools"], ",".join(REVIEWER_TOOLS))

    def test_malformed_json_types_and_oversized_body_are_rejected(self):
        malformed = [
            b"{",
            b"[]",
            b"{}",
            b'{"jsonrpc":"1.0","method":"initialize"}',
            b'{"jsonrpc":"2.0","method":1}',
            b'{"jsonrpc":"2.0","method":"initialize","params":[]}',
            b'{"jsonrpc":"2.0","method":"tools/call"}',
            b'{"jsonrpc":"2.0","method":"tools/call","params":{"name":""}}',
            b'{"jsonrpc":"2.0","method":"tools/call","params":{"name":"   "}}',
        ]
        for raw in malformed:
            body, _ = self.json_request(raw=raw, expected=400)
            self.assertEqual(body["error"], "invalid_request")

        body, _ = self.json_request(raw=b" " * (64 * 1024 + 1), expected=413)
        self.assertEqual(body["error"], "body_too_large")

    def test_policy_atomic_replacement_changes_permissions_per_request(self):
        self.json_request(
            payload=self.call_tool("demo-user-a", "register_supplement"),
            token="demo-user-a",
            expected=403,
        )
        reviewer_with_write = [*REVIEWER_TOOLS, "register_supplement"]
        self.write_policy({**POLICY, "roles": {"reviewer": reviewer_with_write,
                                              "approver": ALL_TOOLS}})
        _, headers = self.json_request(
            payload=self.call_tool("demo-user-a", "register_supplement"),
            token="demo-user-a",
        )
        self.assertEqual(
            headers["X-Envoy-Allow-Mcp-Tools"],
            "get_materials,get_supplement_status,register_supplement,get_operation",
        )

    def test_invalid_or_unreadable_policy_is_503(self):
        self.write_policy({})
        self.json_request(payload={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                          expected=503)

        self.policy_path.unlink()
        self.json_request(payload={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                          expected=503)

    def test_unsafe_sso_identity_is_503(self):
        unsafe_url = self.start_sso(UnsafeIdentitySSOHandler)
        self.auth_base = self.start_auth(unsafe_url, timeout=0.5)
        self.json_request(payload=self.call_tool("unsafe-token", "get_materials"),
                          token="unsafe-token", expected=503)

    def test_oidc_introspection_form_basic_and_identity_roles(self):
        introspection_server, introspection_url = self.start_introspection()
        self.auth_base = self.start_auth(
            introspection_url,
            timeout=0.5,
            verification_mode="oidc-introspection",
            oidc_client_id="mcp-client",
            oidc_client_secret="process-secret",
        )

        _, headers = self.json_request(
            payload=self.call_tool("active-token", "get_materials"),
            token="active-token",
        )
        self.assertEqual(headers["X-Mvp-User"], "oidc-user")
        self.assertEqual(headers["X-Envoy-Allow-Mcp-Tools"], ",".join(REVIEWER_TOOLS))

        request = introspection_server.requests[0]
        self.assertEqual(parse_qs(request["body"].decode()), {"token": ["active-token"]})
        self.assertEqual(
            request["authorization"],
            "Basic " + base64.b64encode(b"mcp-client:process-secret").decode(),
        )
        self.assertEqual(request["content_type"], "application/x-www-form-urlencoded")
        self.assertNotIn("process-secret", self.audit.getvalue())
        record = json.loads(self.audit.getvalue().splitlines()[0])
        self.assertEqual(record["identity_source"], "oidc-introspection")
        self.assertTrue(record["authenticated"])
        self.assertEqual(record["sid"], "oidc-session")

    def test_oidc_inactive_and_malformed_claims_fail_closed(self):
        _, introspection_url = self.start_introspection()
        self.auth_base = self.start_auth(
            introspection_url,
            timeout=0.5,
            verification_mode="oidc-introspection",
            oidc_client_id="mcp-client",
            oidc_client_secret="process-secret",
        )

        self.json_request(
            payload=self.call_tool("inactive-token", "get_materials"),
            token="inactive-token",
            expected=401,
        )
        self.json_request(
            payload=self.call_tool("malformed-token", "get_materials"),
            token="malformed-token",
            expected=503,
        )

        self.json_request(
            payload=self.call_tool("rejected-client", "get_materials"),
            token="rejected-client",
            expected=503,
        )

    def test_oidc_missing_roles_are_empty_and_explicit_bad_types_fail_closed(self):
        _, introspection_url = self.start_introspection()
        self.auth_base = self.start_auth(
            introspection_url,
            timeout=0.5,
            verification_mode="oidc-introspection",
            oidc_client_id="mcp-client",
            oidc_client_secret="process-secret",
        )

        for token in ("no-realm-access", "empty-realm-access"):
            body, _ = self.json_request(
                payload=self.call_tool(token, "get_materials"),
                token=token,
                expected=403,
            )
            self.assertEqual(body["error"], "no_tools_granted")

        for token in (
            "realm-access-string",
            "realm-access-null",
            "roles-string",
            "roles-null",
        ):
            self.json_request(
                payload=self.call_tool(token, "get_materials"),
                token=token,
                expected=503,
            )

        records = [json.loads(line) for line in self.audit.getvalue().splitlines()]
        self.assertEqual([record["status"] for record in records], [403, 403, 503, 503, 503, 503])
        self.assertEqual(records[0]["user_id"], "user-none")
        self.assertEqual(records[1]["user_id"], "user-none")

    def test_oidc_expiry_is_enforced_even_when_authority_says_active(self):
        _, url = self.start_introspection()
        self.auth_base = self.start_auth(url, timeout=0.5,
            verification_mode="oidc-introspection", oidc_client_id="mcp-client",
            oidc_client_secret="process-secret")
        self.json_request(payload=self.call_tool("expired-but-active", "get_materials"),
            token="expired-but-active", expected=401)
        self.json_request(payload=self.call_tool("malformed-expiry", "get_materials"),
            token="malformed-expiry", expected=503)

    def test_oidc_introspection_requires_client_configuration(self):
        with self.assertRaisesRegex(ValueError, "client ID"):
            auth_server.make_server(
                ("127.0.0.1", 0),
                policy_path=self.policy_path,
                verification_mode="oidc-introspection",
                oidc_client_secret="process-secret",
            )
        with self.assertRaisesRegex(ValueError, "OIDC_CLIENT_SECRET"):
            auth_server.make_server(
                ("127.0.0.1", 0),
                policy_path=self.policy_path,
                verification_mode="oidc-introspection",
                oidc_client_id="mcp-client",
            )

    def test_vitaclaw_session_uses_verified_identity_and_persona_slug(self):
        _, validate_url, persona_url = self.start_vitaclaw_authority()
        self.auth_base = self.start_auth(
            validate_url,
            timeout=0.5,
            verification_mode="vitaclaw-session",
            persona_url=persona_url,
            agent_id="configured:agent",
        )
        request_payload = self.call_tool("valid-token", "get_materials")
        request_payload["params"]["arguments"] = {
            "agent_id": "caller-agent",
            "tenant_id": "caller-tenant",
            "role": "approver",
            "operation_id": "get-materials-op",
        }
        server_request_id = str(uuid.uuid4())
        caller_request_id = str(uuid.uuid4())
        request_payload["params"]["_meta"] = {
            "io.geekclaw/authContext": {
                "request_id": caller_request_id,
                "user_id": "forged-user",
                "tenant_id": "forged-tenant",
                "agent_id": "forged-agent",
                "role": "approver",
                "private_value": "meta-must-not-be-logged",
            },
        }

        _, headers = self.json_request(
            payload=request_payload,
            token="valid-token",
            headers={
                "X-Agent-ID": "header-agent",
                "X-Mvp-Agent-ID": "mcp-header-agent",
                "X-Request-ID": server_request_id,
            },
        )
        self.assertEqual(headers["X-Mvp-User"], "verified-user")
        self.assertEqual(headers["X-Envoy-Allow-Mcp-Tools"], ",".join(REVIEWER_TOOLS))
        self.assertEqual(headers["X-Request-ID"], server_request_id)

        authority = self.servers[-2][0]
        self.assertEqual(authority.requests[0], {
            "method": "POST",
            "path": "/auth/validate",
            "body": b'{"token":"valid-token"}',
            "authorization": None,
        })
        self.assertEqual(authority.requests[1], {
            "method": "GET",
            "path": (
                "/internal/users/verified-user/agents/configured%3Aagent"
                "?tenant_id=tenant-1"
            ),
            "body": None,
            "authorization": "Bearer valid-token",
        })
        record = json.loads(self.audit.getvalue().splitlines()[0])
        self.assertEqual(record["request_id"], server_request_id)
        self.assertEqual(record["caller_request_id"], caller_request_id)
        self.assertNotEqual(record["request_id"], record["caller_request_id"])
        self.assertEqual(record["user_id"], "verified-user")
        self.assertEqual(record["tenant_id"], "tenant-1")
        self.assertEqual(record["agent_id"], "configured:agent")
        self.assertEqual(record["session_id"], "session-1")
        self.assertEqual(record["identity_source"], "vitaclaw-session")
        self.assertTrue(record["authenticated"])
        self.assertEqual(record["operation_id"], "get-materials-op")
        output = self.audit.getvalue()
        for value in (
            "caller-agent",
            "caller-tenant",
            "forged-user",
            "forged-tenant",
            "forged-agent",
            "meta-must-not-be-logged",
        ):
            self.assertNotIn(value, output)

    def test_vitaclaw_session_accepts_current_users_profile(self):
        authority, validate_url, persona_url = self.start_vitaclaw_authority()
        self.auth_base = self.start_auth(
            validate_url, timeout=0.5, verification_mode="vitaclaw-session",
            persona_url=persona_url.rsplit("/internal/users", 1)[0] + "/users/me/agents",
            agent_id="default",
        )
        lookup = self.call_tool("valid-token", "get_materials")
        _, headers = self.json_request(payload=lookup, token="valid-token")
        self.assertEqual(headers["X-Mvp-User"], "verified-user")
        self.assertEqual(headers["X-Envoy-Allow-Mcp-Tools"], ",".join(REVIEWER_TOOLS))
        self.assertEqual(authority.requests[-1]["path"], "/users/me/agents/default/profile-runtime")
        self.assertEqual(authority.requests[-1]["authorization"], "Bearer valid-token")

        authority.profile_agent_id = "some-other-agent"
        self.json_request(payload=lookup, token="valid-token", expected=503)

    def test_vitaclaw_session_restricts_employee_and_tenant_before_reading_profile(self):
        authority, validate_url, persona_url = self.start_vitaclaw_authority()
        self.auth_base = self.start_auth(
            validate_url, timeout=0.5, verification_mode="vitaclaw-session",
            persona_url=persona_url, agent_id="default",
        )
        call = self.call_tool("valid-token", "get_materials")
        for field, wrong in (("user_id", "other-user"), ("tenant_id", "other-tenant")):
            with self.subTest(field=field):
                scope = {"user_id": "verified-user", "tenant_id": "tenant-1"}
                scope[field] = wrong
                self.write_policy(dict(POLICY, employee_scope=scope))
                prior = len(authority.requests)
                self.json_request(payload=call, token="valid-token", expected=403)
                self.assertEqual([r["method"] for r in authority.requests[prior:]], ["POST"])

        self.write_policy(dict(POLICY, employee_scope={"user_id": "verified-user"}))
        self.json_request(payload=call, token="valid-token", expected=503)
        self.write_policy(dict(POLICY, employee_scope={"user_id": "verified-user", "tenant_id": "tenant-1"}))
        self.json_request(payload=call, token="valid-token")

    def test_vitaclaw_session_invalid_identity_and_persona_404(self):
        _, validate_url, persona_url = self.start_vitaclaw_authority()
        self.auth_base = self.start_auth(
            validate_url,
            timeout=0.5,
            verification_mode="vitaclaw-session",
            persona_url=persona_url,
            agent_id="configured-agent",
        )

        self.json_request(
            payload=self.call_tool("invalid-token", "get_materials"),
            token="invalid-token",
            expected=401,
        )
        body, _ = self.json_request(
            payload=self.call_tool("missing-persona", "get_materials"),
            token="missing-persona",
            expected=403,
        )
        self.assertEqual(body["error"], "no_tools_granted")

        authority = self.servers[-2][0]
        self.assertEqual(
            [request["method"] for request in authority.requests],
            ["POST", "POST", "GET"],
        )
        records = [json.loads(line) for line in self.audit.getvalue().splitlines()]
        self.assertNotIn("user_id", records[0])
        self.assertEqual(records[1]["user_id"], "missing-user")
        self.assertEqual(records[1]["tenant_id"], "tenant-1")
        self.assertEqual(records[1]["agent_id"], "configured-agent")
        self.assertEqual(records[1]["session_id"], "session-1")
        self.assertEqual(records[1]["identity_source"], "vitaclaw-session")
        self.assertTrue(records[1]["authenticated"])

    def test_vitaclaw_session_optional_audit_metadata_is_optional(self):
        _, validate_url, persona_url = self.start_vitaclaw_authority()
        self.auth_base = self.start_auth(
            validate_url,
            timeout=0.5,
            verification_mode="vitaclaw-session",
            persona_url=persona_url,
            agent_id="configured-agent",
        )

        self.json_request(
            payload=self.call_tool("optional-audit-missing", "get_materials"),
            token="optional-audit-missing",
        )
        record = json.loads(self.audit.getvalue())
        self.assertEqual(record["user_id"], "optional-user")
        self.assertEqual(record["tenant_id"], "tenant-1")
        self.assertEqual(record["agent_id"], "configured-agent")
        self.assertNotIn("session_id", record)
        self.assertEqual(record["identity_source"], "vitaclaw-session")
        self.assertTrue(record["authenticated"])

    def test_vitaclaw_session_authority_failures_are_503(self):
        _, validate_url, persona_url = self.start_vitaclaw_authority()
        self.auth_base = self.start_auth(
            validate_url,
            timeout=0.5,
            verification_mode="vitaclaw-session",
            persona_url=persona_url,
            agent_id="configured-agent",
        )

        self.json_request(
            payload=self.call_tool("malformed-persona", "get_materials"),
            token="malformed-persona",
            expected=503,
        )
        self.json_request(
            payload=self.call_tool("failed-persona", "get_materials"),
            token="failed-persona",
            expected=503,
        )
        self.json_request(
            payload=self.call_tool("validator-failure", "get_materials"),
            token="validator-failure",
            expected=503,
        )

        records = [json.loads(line) for line in self.audit.getvalue().splitlines()]
        self.assertEqual(records[0]["user_id"], "malformed-user")
        self.assertEqual(records[1]["user_id"], "failed-user")
        self.assertNotIn("user_id", records[2])

    def test_vitaclaw_session_requires_persona_configuration(self):
        with self.assertRaisesRegex(ValueError, "persona-url"):
            auth_server.make_server(
                ("127.0.0.1", 0),
                policy_path=self.policy_path,
                verification_mode="vitaclaw-session",
                agent_id="configured-agent",
            )
        with self.assertRaisesRegex(ValueError, "agent-id"):
            auth_server.make_server(
                ("127.0.0.1", 0),
                policy_path=self.policy_path,
                verification_mode="vitaclaw-session",
                persona_url="http://127.0.0.1:1/internal/users",
            )

    def test_request_id_is_shared_by_audit_and_allowed_and_denied_responses(self):
        request_id = str(uuid.uuid4())
        headers = {"X-Request-ID": request_id}
        _, allowed_headers = self.json_request(
            payload={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers=headers,
        )
        _, denied_headers = self.json_request(
            payload=self.call_tool("__SYNTHETIC_EXAMPLE_VALUE__", "get_materials"),
            headers=headers,
            expected=403,
        )
        _, generated_headers = self.json_request(
            payload={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            headers={"X-Request-ID": "not-a-uuid"},
        )

        self.assertEqual(allowed_headers["X-Request-ID"], request_id)
        self.assertEqual(denied_headers["X-Request-ID"], request_id)
        generated_id = generated_headers["X-Request-ID"]
        self.assertNotEqual(generated_id, "not-a-uuid")
        uuid.UUID(generated_id)
        records = [json.loads(line) for line in self.audit.getvalue().splitlines()]
        self.assertEqual(
            [record["request_id"] for record in records],
            [request_id, request_id, generated_id],
        )

    def test_caller_correlation_and_request_summary_are_bounded(self):
        server_request_id = str(uuid.uuid4())
        caller_request_id = str(uuid.uuid4())
        arguments = {
            "operation_id": "receipt-op",
            "marker": "argument-must-not-be-logged",
            "nested": {"count": 2},
        }
        payload = self.call_tool("demo-user-a", "get_materials")
        payload["params"]["arguments"] = arguments
        payload["params"]["_meta"] = {
            "io.geekclaw/authContext": {
                "request_id": caller_request_id,
                "user_id": "private-meta-user",
                "tenant_id": "private-meta-tenant",
                "agent_id": "private-meta-agent",
                "private_value": "private-meta-marker",
            },
        }

        _, headers = self.json_request(
            payload=payload,
            token="demo-user-a",
            headers={"X-Request-ID": server_request_id},
        )
        self.assertEqual(headers["X-Request-ID"], server_request_id)
        encoded = json.dumps(
            arguments,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        record = json.loads(self.audit.getvalue())
        self.assertEqual(record["request_id"], server_request_id)
        self.assertNotEqual(record["request_id"], record["caller_request_id"])
        self.assertEqual(record["caller_request_id"], caller_request_id)
        self.assertEqual(record["operation_id"], "receipt-op")
        self.assertEqual(record["request_summary"], {
            "bytes": len(encoded),
            "sha256": hashlib.sha256(encoded).hexdigest(),
        })
        self.assertEqual(record["identity_source"], "mock")
        self.assertTrue(record["authenticated"])
        output = self.audit.getvalue()
        for value in (
            "argument-must-not-be-logged",
            "private-meta-user",
            "private-meta-tenant",
            "private-meta-agent",
            "private-meta-marker",
            "io.geekclaw/authContext",
        ):
            self.assertNotIn(value, output)

        invalid_arguments = {
            "operation_id": "x" * 129,
            "marker": "invalid-audit-values-must-not-deny",
        }
        invalid_payload = self.call_tool("demo-user-a", "get_materials")
        invalid_payload["params"]["arguments"] = invalid_arguments
        invalid_payload["params"]["_meta"] = {
            "io.geekclaw/authContext": {"request_id": "not-a-uuid"},
        }
        self.json_request(payload=invalid_payload, token="demo-user-a")
        records = [json.loads(line) for line in self.audit.getvalue().splitlines()]
        self.assertEqual(records[1]["decision"], "allow")
        self.assertNotIn("caller_request_id", records[1])
        self.assertNotIn("operation_id", records[1])
        self.assertIn("request_summary", records[1])

    def test_incomplete_request_body_is_bounded_by_socket_timeout(self):
        self.auth_base = self.start_auth(self.sso_url, timeout=0.5, request_timeout=0.1)
        parsed = auth_server.urlsplit(self.auth_base)
        request = (
            b"POST /authorize HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Authorization: Bearer __SYNTHETIC_EXAMPLE_VALUE__\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: 2\r\n"
            b"Connection: close\r\n\r\n"
            b"{"
        )

        truncated = socket.create_connection((parsed.hostname, parsed.port), timeout=1)
        try:
            truncated.sendall(request)
            truncated.shutdown(socket.SHUT_WR)
            truncated.settimeout(1)
            response = truncated.recv(4096)
        finally:
            truncated.close()
        self.assertIn(b" 400 ", response.split(b"\r\n", 1)[0])

        timed = socket.create_connection((parsed.hostname, parsed.port), timeout=1)
        try:
            timed.sendall(request)
            timed.settimeout(1)
            with timed.makefile("rb") as stream:
                response = stream.read(4096)
        except TimeoutError:
            self.fail("authorize did not enforce its request-body read timeout")
        finally:
            timed.close()
        self.assertIn(b" 408 ", response.split(b"\r\n", 1)[0])
        self.assertIn(b'"error":"request_timeout"', response)

    def test_unknown_methods_and_tools_are_redacted_from_audit(self):
        token_text = "demo-user-a"
        self.json_request(
            payload={"jsonrpc": "2.0", "id": 1, "method": token_text},
            expected=403,
        )
        self.json_request(
            payload=self.call_tool("demo-user-a", token_text),
            token="demo-user-a",
            expected=403,
        )
        self.json_request(
            payload=self.call_tool("demo-user-a", "register_supplement"),
            token="demo-user-a",
            expected=403,
        )

        output = self.audit.getvalue()
        self.assertNotIn(token_text, output)
        records = [json.loads(line) for line in output.splitlines()]
        self.assertEqual(records[0]["method"], "unknown")
        self.assertIsNone(records[0]["tool"])
        self.assertEqual(records[1]["tool"], "unknown")
        self.assertEqual(records[2]["tool"], "register_supplement")

    def test_audit_is_one_safe_json_line_per_authorize_decision(self):
        body_marker = "request-body-must-not-be-logged"
        raw_token = "audit-secret-token"
        self.json_request(
            payload={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                     "params": {"name": "get_materials",
                                "arguments": {"untrusted": body_marker}}},
            token=raw_token,
            expected=401,
        )
        self.json_request(payload=self.call_tool("demo-user-a", "get_materials"),
                          token="demo-user-a")
        self.json_request(payload=self.call_tool("__SYNTHETIC_EXAMPLE_VALUE__", "get_materials"),
                          token="__SYNTHETIC_EXAMPLE_VALUE__", expected=403)

        output = self.audit.getvalue()
        self.assertNotIn(raw_token, output)
        self.assertNotIn(body_marker, output)
        self.assertNotIn("Authorization", output)
        records = [json.loads(line) for line in output.splitlines()]
        self.assertEqual(len(records), 3)
        self.assertEqual(records[0]["status"], 401)
        self.assertEqual(records[1]["user_id"], "user-a")
        self.assertEqual(records[1]["tool"], "get_materials")
        self.assertEqual(records[1]["decision"], "allow")
        self.assertEqual(records[2]["principal_type"], "platform")
        self.assertEqual(records[2]["decision"], "deny")
        for record in records:
            self.assertLessEqual(len(record["request_id"]), 64)
            self.assertIn("elapsed_ms", record)
            self.assertIn("reason", record)
            self.assertIn("method", record)


if __name__ == "__main__":
    unittest.main()
