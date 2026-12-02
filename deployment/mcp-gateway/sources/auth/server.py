#!/usr/bin/env python3
"""Small ext-auth HTTP adapter for the synthetic MCP gateway MVP."""

import argparse
import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit


MAX_BODY = 64 * 1024
MAX_POLICY = 64 * 1024
MAX_SSO_RESPONSE = 16 * 1024
MAX_TOKEN = 4096
DEFAULT_REQUEST_TIMEOUT = 2.0
UNKNOWN_AUDIT_VALUE = "unknown"
DEFAULT_POLICY = Path(__file__).with_name("policy.json")
DEFAULT_SSO_URL = "http://fixtures.mcp.test:8080/sso/verify"
KNOWN_METHODS = {"initialize", "notifications/initialized", "tools/list", "tools/call"}
VERIFICATION_MODES = {"mock", "oidc-introspection", "vitaclaw-session"}
AUTH_RE = re.compile(r"Bearer ([^\s]+)", re.IGNORECASE)
REQUEST_ID_RE = re.compile(
    r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
    r"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
)
IDENTIFIER_RE = re.compile(r"[A-Za-z0-9._:@-]{1,128}")
ROLE_RE = re.compile(r"[A-Za-z0-9._:@-]{1,64}")


class RequestError(Exception):
    def __init__(self, status, reason):
        super().__init__(reason)
        self.status = status
        self.reason = reason


class PolicyError(Exception):
    pass


class SSOError(Exception):
    pass


class PersonaError(SSOError):
    def __init__(self, user_id):
        super().__init__()
        self.user_id = user_id
        self.audit_metadata = {}


def header_text(value, limit):
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and all(ord(char) >= 32 and ord(char) != 127 for char in value)
    )


def read_secret_file(path):
    try:
        with open(path, "r", encoding="utf-8") as stream:
            value = stream.read(MAX_TOKEN + 1)
    except (OSError, UnicodeDecodeError):
        raise ValueError("OIDC client secret file is unreadable")
    if value.endswith("\n"):
        value = value[:-1]
        if value.endswith("\r"):
            value = value[:-1]
    if not value or len(value) > MAX_TOKEN or "\x00" in value or "\n" in value or "\r" in value:
        raise ValueError("OIDC client secret file is invalid")
    return value


def load_policy(path):
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(MAX_POLICY + 1)
        if len(raw) > MAX_POLICY:
            raise PolicyError
        value = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError):
        raise PolicyError

    if not isinstance(value, dict):
        raise PolicyError
    platform_token = value.get("platform_token")
    tools = value.get("tools")
    roles = value.get("roles")
    if (not header_text(platform_token, 1024)
            or not isinstance(tools, list)
            or not tools
            or not isinstance(roles, dict)):
        raise PolicyError
    if (any(not isinstance(tool, str) or not IDENTIFIER_RE.fullmatch(tool) for tool in tools)
            or len(set(tools)) != len(tools)):
        raise PolicyError
    tool_set = set(tools)
    for role, grants in roles.items():
        if (not isinstance(role, str) or not ROLE_RE.fullmatch(role)
                or not isinstance(grants, list)
                or any(not isinstance(tool, str) or tool not in tool_set for tool in grants)
                or len(set(grants)) != len(grants)):
            raise PolicyError
    if "employee_scope" in value:
        scope = value["employee_scope"]
        if (not isinstance(scope, dict)
                or scope.keys() != {"user_id", "tenant_id"}
                or any(not isinstance(identifier, str) or not IDENTIFIER_RE.fullmatch(identifier)
                       for identifier in scope.values())):
            raise PolicyError
    return value


def read_authorization(headers):
    value = headers.get("Authorization")
    if not value:
        return None
    match = AUTH_RE.fullmatch(value)
    if not match or len(match.group(1)) > MAX_TOKEN:
        return None
    return match.group(1)


def read_request_id(headers):
    value = headers.get("X-Request-ID")
    if isinstance(value, str) and REQUEST_ID_RE.fullmatch(value):
        return value
    return str(uuid.uuid4())


def post_verification_request(url, timeout, body, headers):
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username:
        raise SSOError
    connection_type = (
        http.client.HTTPSConnection if parsed.scheme == "https"
        else http.client.HTTPConnection
    )
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        connection = connection_type(parsed.hostname, port, timeout=timeout)
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        connection.request("POST", target, body=body, headers=headers)
        response = connection.getresponse()
        if response.status in (401, 403):
            return None
        if response.status != 200:
            raise SSOError

        content_length = response.getheader("Content-Length")
        if content_length is not None:
            length = int(content_length)
            if length < 0 or length > MAX_SSO_RESPONSE:
                raise SSOError
        raw = response.read(MAX_SSO_RESPONSE + 1)
        if len(raw) > MAX_SSO_RESPONSE:
            raise SSOError
        value = json.loads(raw)
    except (OSError, http.client.HTTPException, ValueError, UnicodeDecodeError,
            json.JSONDecodeError):
        raise SSOError
    finally:
        if "connection" in locals():
            connection.close()
    return value


def verify_sso(token, sso_url, timeout):
    value = post_verification_request(
        sso_url,
        timeout,
        json.dumps({"token": token}, separators=(",", ":")).encode(),
        {"Content-Type": "application/json"},
    )
    if value is None:
        return None

    if not isinstance(value, dict):
        raise SSOError
    if value.get("active") is False:
        return None
    user_id = value.get("user_id")
    roles = value.get("roles")
    if (value.get("active") is not True
            or not isinstance(user_id, str)
            or not IDENTIFIER_RE.fullmatch(user_id)
            or not isinstance(roles, list)
            or any(not isinstance(role, str) or not ROLE_RE.fullmatch(role) for role in roles)):
        raise SSOError
    return user_id, roles, {}


def verify_introspection(token, introspection_url, timeout, client_id, client_secret):
    credentials = base64.b64encode(
        (client_id + ":" + client_secret).encode("utf-8")
    ).decode("ascii")
    value = post_verification_request(
        introspection_url,
        timeout,
        urlencode({"token": token}).encode("ascii"),
        {
            "Authorization": "Basic " + credentials,
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    if value is None:
        raise SSOError

    if not isinstance(value, dict):
        raise SSOError
    if value.get("active") is False:
        return None
    if "exp" in value:
        if type(value["exp"]) is not int:
            raise SSOError
        if value["exp"] <= int(time.time()):
            return None
    user_id = value.get("sub")
    if "realm_access" not in value:
        roles = []
    else:
        realm_access = value["realm_access"]
        if not isinstance(realm_access, dict):
            raise SSOError
        roles = realm_access["roles"] if "roles" in realm_access else []
    if (value.get("active") is not True
            or not isinstance(user_id, str)
            or not IDENTIFIER_RE.fullmatch(user_id)
            or not isinstance(roles, list)
            or any(not isinstance(role, str) or not ROLE_RE.fullmatch(role) for role in roles)):
        raise SSOError
    audit_metadata = {}
    for name in ("sid", "session_id"):
        audit_value = value.get(name)
        if isinstance(audit_value, str) and IDENTIFIER_RE.fullmatch(audit_value):
            audit_metadata[name] = audit_value
    return user_id, roles, audit_metadata


def fetch_persona_role(persona_url, token, user_id, tenant_id, agent_id, timeout):
    parsed = urlsplit(persona_url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username or parsed.query or parsed.fragment):
        raise PersonaError(user_id)
    connection_type = (
        http.client.HTTPSConnection if parsed.scheme == "https"
        else http.client.HTTPConnection
    )
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        connection = connection_type(parsed.hostname, port, timeout=timeout)
        path = parsed.path.rstrip("/")
        public_profile = path.endswith("/users/me/agents")
        if public_profile:
            target = path + "/" + quote(agent_id, safe="") + "/profile-runtime"
        else:
            target = (
                path + "/" + quote(user_id, safe="") + "/agents/" + quote(agent_id, safe="")
                + "?" + urlencode({"tenant_id": tenant_id})
            )
        connection.request("GET", target, headers={
            "Accept": "application/json",
            "Authorization": "Bearer " + token,
        })
        response = connection.getresponse()
        if response.status == 404:
            return []
        if response.status != 200:
            raise PersonaError(user_id)

        content_length = response.getheader("Content-Length")
        if content_length is not None:
            length = int(content_length)
            if length < 0 or length > MAX_SSO_RESPONSE:
                raise PersonaError(user_id)
        raw = response.read(MAX_SSO_RESPONSE + 1)
        if len(raw) > MAX_SSO_RESPONSE:
            raise PersonaError(user_id)
        value = json.loads(raw)
        if public_profile:
            value = value.get("agent") if isinstance(value, dict) else None
            if not isinstance(value, dict) or value.get("id") != agent_id:
                raise PersonaError(user_id)
        template = value.get("template") if isinstance(value, dict) else None
        role = template.get("slug") if isinstance(template, dict) else None
        if not isinstance(role, str) or not ROLE_RE.fullmatch(role):
            raise PersonaError(user_id)
        return [role]
    except (OSError, http.client.HTTPException, ValueError, UnicodeDecodeError,
            json.JSONDecodeError):
        raise PersonaError(user_id)
    finally:
        if "connection" in locals():
            connection.close()


def verify_vitaclaw_session(token, validate_url, persona_url, agent_id, timeout, employee_scope=None):
    value = post_verification_request(
        validate_url,
        timeout,
        json.dumps({"token": token}, separators=(",", ":")).encode(),
        {"Content-Type": "application/json"},
    )
    if value is None:
        return None
    if not isinstance(value, dict):
        raise SSOError
    if value.get("valid") is False:
        return None

    user_id = value.get("user_id")
    tenant_id = value.get("tenant_id")
    if (value.get("valid") is not True
            or not isinstance(user_id, str)
            or not IDENTIFIER_RE.fullmatch(user_id)
            or not isinstance(tenant_id, str)
            or not IDENTIFIER_RE.fullmatch(tenant_id)):
        raise SSOError
    audit_metadata = {"tenant_id": tenant_id, "agent_id": agent_id}
    session_id = value.get("session_id")
    if isinstance(session_id, str) and IDENTIFIER_RE.fullmatch(session_id):
        audit_metadata["session_id"] = session_id
    if employee_scope is not None and (
        user_id != employee_scope["user_id"] or tenant_id != employee_scope["tenant_id"]
    ):
        return user_id, [], audit_metadata
    try:
        roles = fetch_persona_role(
            persona_url, token, user_id, tenant_id, agent_id, timeout
        )
    except PersonaError as error:
        error.audit_metadata = audit_metadata
        raise
    return user_id, roles, audit_metadata


class AuthHandler(BaseHTTPRequestHandler):
    server_version = "MCPAuthMVP"
    sys_version = ""

    def __init__(self, *args, policy_path, sso_url, sso_timeout, request_timeout,
                 verification_mode, oidc_client_id, oidc_client_secret,
                 persona_url, agent_id, audit_stream, audit_lock, **kwargs):
        self.policy_path = policy_path
        self.sso_url = sso_url
        self.sso_timeout = sso_timeout
        self.request_timeout = request_timeout
        self.verification_mode = verification_mode
        self.oidc_client_id = oidc_client_id
        self.oidc_client_secret = oidc_client_secret
        self.persona_url = persona_url
        self.agent_id = agent_id
        self.audit_stream = audit_stream
        self.audit_lock = audit_lock
        super().__init__(*args, **kwargs)

    def log_message(self, fmt, *args):
        return

    def setup(self):
        super().setup()
        self.connection.settimeout(self.request_timeout)

    def send_json(self, status, value, headers=None):
        body = json.dumps(value, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for name, header_value in (headers or {}).items():
            self.send_header(name, header_value)
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def audit(self, request_id, principal_type, user_id, method, tool, decision,
              reason, status, elapsed_ms, identity_source, authenticated,
              request_audit, identity_audit):
        record = {
            "request_id": request_id,
            "principal_type": principal_type,
            "identity_source": identity_source,
            "authenticated": authenticated,
            "method": method,
            "tool": tool,
            "decision": decision,
            "reason": reason,
            "status": status,
            "elapsed_ms": elapsed_ms,
        }
        if user_id is not None:
            record["user_id"] = user_id
        record.update(request_audit)
        record.update(identity_audit)
        line = json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n"
        with self.audit_lock:
            self.audit_stream.write(line)
            self.audit_stream.flush()

    def decide(self, started, status, reason, principal_type="unknown", user_id=None,
               method=None, tool=None, headers=None, identity_source="none",
               authenticated=False, request_audit=None, identity_audit=None):
        request_id = read_request_id(self.headers)
        elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
        self.audit(
            request_id,
            principal_type,
            user_id,
            method,
            tool,
            "allow" if status == 200 else "deny",
            reason,
            status,
            elapsed_ms,
            identity_source,
            authenticated,
            request_audit or {},
            identity_audit or {},
        )
        response_headers = dict(headers or {})
        response_headers["X-Request-ID"] = request_id
        if status == 200:
            self.send_json(200, {"ok": True}, response_headers)
        else:
            self.send_json(status, {"error": reason}, response_headers)

    def do_GET(self):
        if urlsplit(self.path).path == "/healthz":
            return self.send_json(200, {"status": "ok"})
        return self.send_json(404, {"error": "not_found"})

    def do_POST(self):
        started = time.perf_counter()
        if urlsplit(self.path).path != "/authorize":
            return self.send_json(404, {"error": "not_found"})

        method = None
        tool = None
        identity_source = "none"
        authenticated = False
        request_audit = {}
        identity_audit = {}
        try:
            try:
                policy = load_policy(self.policy_path)
            except PolicyError:
                return self.decide(started, 503, "policy_unavailable")

            token = read_authorization(self.headers)
            if token is None:
                return self.decide(started, 401, "unauthorized")

            platform_authenticated = hmac.compare_digest(
                token.encode("utf-8"),
                policy["platform_token"].encode("utf-8"),
            )
            identity_source = (
                "platform" if platform_authenticated else self.verification_mode
            )

            body, method, tool, request_audit = self.read_rpc_request()
            audit_method = method if method in KNOWN_METHODS else UNKNOWN_AUDIT_VALUE
            audit_tool = (
                tool
                if tool is None or tool in policy["tools"]
                else UNKNOWN_AUDIT_VALUE
            )
            if platform_authenticated:
                principal_type = "platform"
                user_id = None
                allowed = list(policy["tools"])
                trusted_user = "platform"
                authenticated = True
            else:
                try:
                    if self.verification_mode == "oidc-introspection":
                        verified = verify_introspection(
                            token,
                            self.sso_url,
                            self.sso_timeout,
                            self.oidc_client_id,
                            self.oidc_client_secret,
                        )
                    elif self.verification_mode == "vitaclaw-session":
                        verified = verify_vitaclaw_session(
                            token,
                            self.sso_url,
                            self.persona_url,
                            self.agent_id,
                            self.sso_timeout,
                            employee_scope=policy.get("employee_scope"),
                        )
                    else:
                        verified = verify_sso(token, self.sso_url, self.sso_timeout)
                except PersonaError as error:
                    return self.decide(
                        started,
                        503,
                        "sso_unavailable",
                        principal_type="employee",
                        user_id=error.user_id,
                        method=audit_method,
                        tool=audit_tool,
                        identity_source=identity_source,
                        authenticated=True,
                        request_audit=request_audit,
                        identity_audit=error.audit_metadata,
                    )
                except SSOError:
                    return self.decide(started, 503, "sso_unavailable",
                                       method=audit_method, tool=audit_tool,
                                       identity_source=identity_source,
                                       request_audit=request_audit)
                if verified is None:
                    return self.decide(started, 401, "unauthorized",
                                       method=audit_method, tool=audit_tool,
                                       identity_source=identity_source,
                                       request_audit=request_audit)
                user_id, roles, identity_audit = verified
                principal_type = "employee"
                authenticated = True
                granted = {
                    item
                    for role in roles
                    for item in policy["roles"].get(role, [])
                }
                allowed = [item for item in policy["tools"] if item in granted]
                trusted_user = user_id

            common = {
                "principal_type": principal_type,
                "user_id": user_id,
                "method": audit_method,
                "tool": audit_tool,
                "identity_source": identity_source,
                "authenticated": authenticated,
                "request_audit": request_audit,
                "identity_audit": identity_audit,
            }
            if not allowed:
                return self.decide(started, 403, "no_tools_granted", **common)
            if method not in KNOWN_METHODS:
                return self.decide(started, 403, "method_denied", **common)
            if method == "tools/list" and principal_type != "platform":
                return self.decide(started, 403, "method_denied", **common)
            if method == "tools/call":
                if principal_type == "platform":
                    return self.decide(started, 403, "method_denied", **common)
                if tool not in allowed:
                    return self.decide(started, 403, "tool_denied", **common)

            headers = {
                "x-mvp-user": trusted_user,
                "x-mvp-principal-type": principal_type,
                "x-mvp-method": method,
                "x-envoy-allow-mcp-tools": ",".join(allowed),
            }
            if method == "tools/call":
                headers["x-mvp-tool"] = tool
                headers["x-mvp-limit-key"] = trusted_user + ":" + tool
            return self.decide(started, 200, "authorized", headers=headers, **common)
        except RequestError as error:
            return self.decide(
                started,
                error.status,
                error.reason,
                method=method,
                tool=tool,
                identity_source=identity_source,
                request_audit=request_audit,
            )
        except Exception:
            return self.decide(
                started,
                503,
                "internal_error",
                method=method,
                tool=tool,
                identity_source=identity_source,
                request_audit=request_audit,
            )

    def read_rpc_request(self):
        content_length = self.headers.get("Content-Length")
        try:
            length = int(content_length) if content_length is not None else -1
        except ValueError:
            raise RequestError(400, "invalid_request")
        if length < 0:
            raise RequestError(400, "invalid_request")
        if length > MAX_BODY:
            raise RequestError(413, "body_too_large")

        try:
            raw = self.rfile.read(length)
        except TimeoutError:
            raise RequestError(408, "request_timeout")
        except OSError:
            raise RequestError(400, "invalid_request")
        if len(raw) != length:
            raise RequestError(400, "invalid_request")
        try:
            body = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RequestError(400, "invalid_request")
        if not isinstance(body, dict):
            raise RequestError(400, "invalid_request")
        if body.get("jsonrpc") != "2.0":
            raise RequestError(400, "invalid_request")
        method = body.get("method")
        if not header_text(method, 128):
            raise RequestError(400, "invalid_request")
        if "params" in body and not isinstance(body["params"], dict):
            raise RequestError(400, "invalid_request")

        tool = None
        if method == "tools/call":
            params = body.get("params")
            tool = params.get("name") if isinstance(params, dict) else None
            if not isinstance(tool, str) or not tool.strip() or not header_text(tool, 128):
                raise RequestError(400, "invalid_request")

        request_audit = {}
        params = body.get("params")
        if isinstance(params, dict):
            meta = params.get("_meta")
            auth_context = (
                meta.get("io.geekclaw/authContext") if isinstance(meta, dict)
                else None
            )
            caller_request_id = (
                auth_context.get("request_id")
                if isinstance(auth_context, dict)
                else None
            )
            if (isinstance(caller_request_id, str)
                    and REQUEST_ID_RE.fullmatch(caller_request_id)):
                request_audit["caller_request_id"] = caller_request_id

            arguments = params.get("arguments")
            if isinstance(arguments, dict):
                encoded = json.dumps(
                    arguments,
                    sort_keys=True,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                request_audit["request_summary"] = {
                    "bytes": len(encoded),
                    "sha256": hashlib.sha256(encoded).hexdigest(),
                }
                operation_id = arguments.get("operation_id")
                if (isinstance(operation_id, str)
                        and IDENTIFIER_RE.fullmatch(operation_id)):
                    request_audit["operation_id"] = operation_id
        return body, method, tool, request_audit


def validate_verification_config(verification_mode, oidc_client_id, oidc_client_secret,
                                 persona_url=None, agent_id=None):
    if verification_mode not in VERIFICATION_MODES:
        raise ValueError("unsupported verification mode")
    if verification_mode == "oidc-introspection":
        if not header_text(oidc_client_id, 1024):
            raise ValueError("OIDC client ID is required")
        if not isinstance(oidc_client_secret, str) or not oidc_client_secret:
            raise ValueError("OIDC_CLIENT_SECRET is required")
    if verification_mode == "vitaclaw-session":
        try:
            parsed_persona = urlsplit(persona_url)
            persona_valid = (
                parsed_persona.scheme in ("http", "https")
                and bool(parsed_persona.hostname)
                and not parsed_persona.username
                and not parsed_persona.query
                and not parsed_persona.fragment
            )
        except (TypeError, ValueError):
            persona_valid = False
        if not persona_valid:
            raise ValueError("--persona-url is required")
        if (not isinstance(agent_id, str)
                or not IDENTIFIER_RE.fullmatch(agent_id)):
            raise ValueError("--agent-id is required")


def make_server(address, policy_path, sso_url=DEFAULT_SSO_URL, sso_timeout=2.0,
                request_timeout=DEFAULT_REQUEST_TIMEOUT, audit_stream=None,
                verification_mode="mock", oidc_client_id=None,
                oidc_client_secret=None, persona_url=None, agent_id=None):
    validate_verification_config(
        verification_mode,
        oidc_client_id,
        oidc_client_secret,
        persona_url,
        agent_id,
    )
    audit_stream = audit_stream or sys.stdout
    audit_lock = threading.Lock()

    def handler(*args, **kwargs):
        return AuthHandler(
            *args,
            policy_path=policy_path,
            sso_url=sso_url,
            sso_timeout=sso_timeout,
            request_timeout=request_timeout,
            verification_mode=verification_mode,
            oidc_client_id=oidc_client_id,
            oidc_client_secret=oidc_client_secret,
            persona_url=persona_url,
            agent_id=agent_id,
            audit_stream=audit_stream,
            audit_lock=audit_lock,
            **kwargs,
        )

    return ThreadingHTTPServer(address, handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--policy", default=str(DEFAULT_POLICY))
    parser.add_argument("--sso-url", default=DEFAULT_SSO_URL)
    parser.add_argument("--sso-timeout", type=float, default=2.0)
    parser.add_argument("--verification-mode", choices=sorted(VERIFICATION_MODES),
                        default="mock")
    parser.add_argument("--oidc-client-id")
    parser.add_argument("--persona-url")
    parser.add_argument("--agent-id")
    args = parser.parse_args()
    if args.sso_timeout <= 0:
        parser.error("--sso-timeout must be positive")

    oidc_client_secret = None
    if args.verification_mode == "oidc-introspection":
        secret_file = os.environ.get("OIDC_CLIENT_SECRET_FILE")
        if secret_file:
            try:
                oidc_client_secret = read_secret_file(secret_file)
            except ValueError as error:
                parser.error(str(error))
        else:
            oidc_client_secret = os.environ.get("OIDC_CLIENT_SECRET")
    try:
        httpd = make_server(
            (args.host, args.port),
            policy_path=args.policy,
            sso_url=args.sso_url,
            sso_timeout=args.sso_timeout,
            verification_mode=args.verification_mode,
            oidc_client_id=args.oidc_client_id,
            oidc_client_secret=oidc_client_secret,
            persona_url=args.persona_url,
            agent_id=args.agent_id,
        )
    except ValueError as error:
        parser.error(str(error))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
