#!/usr/bin/env python3
"""Synthetic SSO and REST backend fixture for local gateway experiments."""
import argparse
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

MAX_BODY = 64 * 1024
BODY_READ_TIMEOUT = 1
SYSTEM_CODE = "mvp-platform"


def secret_value(name, default):
    path = os.environ.get(name + "_FILE")
    if not path:
        return default
    try:
        with open(path, "r", encoding="utf-8") as stream:
            value = stream.read(4097).rstrip("\r\n")
    except (OSError, UnicodeDecodeError):
        raise ValueError("%s secret file is unreadable" % name)
    if not value or len(value) > 4096:
        raise ValueError("%s secret file is invalid" % name)
    return value


SYSTEM_CREDENTIAL = secret_value(
    "SYSTEM_CREDENTIAL", "__SYNTHETIC_EXAMPLE_VALUE__"
)
TOKENS = {
    "demo-user-a": {"user_id": "user-a", "roles": ["reviewer"]},
    "demo-user-b": {"user_id": "user-b", "roles": ["approver"]},
}
MATERIALS = [{"material_id": "mat-001", "name": "合成申请表", "status": "received"},
             {"material_id": "mat-002", "name": "合成证明文件", "status": "missing"}]
STATUS = {"case_id": "demo-001", "status": "awaiting_supplement"}
STATE = {"business_requests": 0, "records": [], "operations": {}}
STATE_LOCK = threading.Lock()
INVALID_BODY = object()


def load_object_acl(path):
    try:
        with open(path, encoding="utf-8") as policy_file:
            policy = json.load(policy_file)
    except json.JSONDecodeError as error:
        raise ValueError("object ACL is not valid JSON at line %d, column %d" %
                         (error.lineno, error.colno)) from error
    except UnicodeDecodeError as error:
        raise ValueError("object ACL must be UTF-8 JSON") from error
    except OSError as error:
        raise ValueError("cannot read object ACL: %s" % error) from error
    if not isinstance(policy, dict):
        raise ValueError("object ACL must be a JSON object")
    acl = {}
    for principal, case_ids in policy.items():
        if not isinstance(principal, str) or not principal:
            raise ValueError("object ACL principal IDs must be non-empty strings")
        if (not isinstance(case_ids, list) or
                any(not isinstance(case_id, str) or not case_id for case_id in case_ids)):
            raise ValueError("object ACL case IDs for %s must be a list of non-empty strings" %
                             principal)
        acl[principal] = frozenset(case_ids)
    return acl


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # Request paths and headers are deliberately excluded to prevent credential leakage.
        return

    def reply(self, status, value):
        body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        lengths = self.headers.get_all("Content-Length", [])
        encodings = self.headers.get_all("Transfer-Encoding", [])
        if len(lengths) > 1 or len(encodings) > 1 or (lengths and encodings):
            raise ValueError
        if encodings:
            if encodings[0].strip().lower() != "chunked":
                raise ValueError
            raw = bytearray()
            while True:
                line = self.rfile.readline(32)
                digits = line[:-2]
                if not line.endswith(b"\r\n") or not digits or any(c not in b"0123456789abcdefABCDEF" for c in digits):
                    raise ValueError
                size = int(digits, 16)
                if len(raw) + size > MAX_BODY:
                    raise OverflowError
                chunk = self.rfile.read(size)
                if len(chunk) != size or self.rfile.read(2) != b"\r\n":
                    raise ValueError
                if size == 0:
                    return bytes(raw)
                raw.extend(chunk)
        length = lengths[0] if lengths else "0"
        if not length or any(c not in "0123456789" for c in length):
            raise ValueError
        size = int(length)
        if size > MAX_BODY:
            raise OverflowError
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise ValueError
        return raw

    def body(self):
        previous_timeout = self.connection.gettimeout()
        self.connection.settimeout(BODY_READ_TIMEOUT)
        try:
            raw = self.read_body()
        except (ValueError, OverflowError, TimeoutError) as error:
            if isinstance(error, OverflowError):
                status, reason = 413, "body_too_large"
            elif isinstance(error, TimeoutError):
                status, reason = 400, "request_body_timeout"
            else:
                status, reason = 400, "invalid_body_framing"
            self.reply(status, {"error": reason})
            return INVALID_BODY
        finally:
            self.connection.settimeout(previous_timeout)
        try:
            value = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.reply(400, {"error": "invalid_json"})
            return INVALID_BODY
        if not isinstance(value, dict):
            self.reply(400, {"error": "invalid_request"})
            return INVALID_BODY
        return value

    def do_POST(self):
        path = urlsplit(self.path).path
        if path == "/sso/verify":
            data = self.body()
            if data is INVALID_BODY:
                return
            token = data.get("token")
            if not isinstance(token, str):
                return self.reply(400, {"error": "invalid_request"})
            if token == "demo-sso-unavailable":
                return self.reply(503, {"error": "sso_unavailable"})
            if token in TOKENS:
                return self.reply(200, {"active": True, **TOKENS[token]})
            return self.reply(401, {"error": "invalid_token"})
        if path == "/__test__/reset":
            with STATE_LOCK:
                STATE.update(business_requests=0, records=[], operations={})
            return self.reply(200, {"reset": True})
        if path not in ("/api/supplement-requests",):
            return self.reply(404, {"error": "not_found"})
        authenticated, principal = self.backend_auth(path)
        if not authenticated:
            return
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        try:
            delay_values = query.get("reply_delay_ms", ["0"])
            if len(delay_values) != 1:
                raise ValueError
            reply_delay = min(1000, max(0, int(delay_values[0])))
        except ValueError:
            return self.reply(400, {"error": "invalid_reply_delay_ms"})
        data = self.body()
        if data is INVALID_BODY:
            return
        object_acl = getattr(self.server, "object_acl", None)
        if (not all(k in data for k in ("operation_id", "case_id", "items")) or
                not isinstance(data["operation_id"], str) or
                not isinstance(data["case_id"], str) or
                (object_acl is None and data["case_id"] != "demo-001") or
                not isinstance(data["items"], list) or
                any(not isinstance(item, str) for item in data["items"])):
            return self.reply(400, {"error": "invalid_request"})
        if not self.object_allowed(principal, data["case_id"]):
            return self.reply(403, {"error": "forbidden"})
        key = data["operation_id"]
        encoded = json.dumps(data, sort_keys=True, ensure_ascii=False)
        with STATE_LOCK:
            old = STATE["operations"].get(key)
            if old:
                conflict = old["payload"] != encoded
                receipt = old["receipt"]
            else:
                conflict = False
                receipt = {"receipt_id": "receipt-" + str(len(STATE["operations"]) + 1),
                           "operation_id": key, "case_id": data["case_id"], "status": "accepted"}
                STATE["operations"][key] = {"payload": encoded, "receipt": receipt}
        if conflict:
            return self.reply(409, {"error": "operation_id_conflict"})
        if reply_delay:
            time.sleep(reply_delay / 1000)
        return self.reply(200 if old else 201, receipt)

    def do_GET(self):
        parsed = urlsplit(self.path)
        if parsed.path == "/__test__/stats":
            with STATE_LOCK:
                stats = {"business_requests": STATE["business_requests"],
                         "operation_count": len(STATE["operations"]),
                         "records": list(STATE["records"])}
            return self.reply(200, stats)
        if parsed.path.startswith("/api/operations/"):
            authenticated, principal = self.backend_auth(parsed.path)
            if not authenticated:
                return
            operation = parsed.path.rsplit("/", 1)[-1]
            with STATE_LOCK:
                entry = STATE["operations"].get(operation)
            if not entry:
                return self.reply(404, {"error": "not_found"})
            if not self.object_allowed(principal, entry["receipt"]["case_id"]):
                return self.reply(403, {"error": "forbidden"})
            return self.reply(200, entry["receipt"])
        if parsed.path not in ("/api/materials", "/api/supplement-status"):
            return self.reply(404, {"error": "not_found"})
        authenticated, principal = self.backend_auth(parsed.path)
        if not authenticated:
            return
        query = parse_qs(parsed.query)
        case_ids = query.get("case_id")
        if (not case_ids or len(case_ids) != 1 or
                (getattr(self.server, "object_acl", None) is None and case_ids != ["demo-001"])):
            return self.reply(400, {"error": "invalid_case_id"})
        case_id = case_ids[0]
        if not self.object_allowed(principal, case_id):
            return self.reply(403, {"error": "forbidden"})
        if query.get("fault") == ["500"]:
            return self.reply(500, {"error": "synthetic_backend_failure"})
        try:
            delay = min(1000, max(0, int(query.get("delay_ms", ["0"])[0])))
        except ValueError:
            return self.reply(400, {"error": "invalid_delay_ms"})
        if delay:
            time.sleep(delay / 1000)
        value = MATERIALS if parsed.path.endswith("materials") else {**STATUS, "case_id": case_id}
        return self.reply(200, value)

    def backend_auth(self, path):
        principal = self.headers.get("X-Mvp-User")
        request_id = self.headers.get("X-Request-ID")
        leaked = "Authorization" in self.headers
        with STATE_LOCK:
            STATE["business_requests"] += 1
            record = {"path": path, "credential_leak": leaked}
            STATE["records"].append(record)
        if leaked:
            self.reply(401, {"error": "employee_credential_leak"})
            return False, None
        if (self.headers.get("X-System-Code") != SYSTEM_CODE or
                self.headers.get("X-System-Credential") != SYSTEM_CREDENTIAL):
            self.reply(401, {"error": "invalid_system_credential"})
            return False, None
        if principal is not None:
            with STATE_LOCK:
                record["verified_user"] = principal
        if request_id is not None:
            with STATE_LOCK:
                record["request_id"] = request_id
        return True, principal

    def object_allowed(self, principal, case_id):
        object_acl = getattr(self.server, "object_acl", None)
        return (object_acl is None or
                (isinstance(principal, str) and principal in object_acl and
                 case_id in object_acl[principal]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--object-acl",
                        help="JSON file mapping principal IDs to allowed case ID lists")
    args = parser.parse_args()
    object_acl = None
    if args.object_acl:
        try:
            object_acl = load_object_acl(args.object_acl)
        except ValueError as error:
            parser.error(str(error))
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.object_acl = object_acl
    print("fixture listening on %s:%s" % server.server_address, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
