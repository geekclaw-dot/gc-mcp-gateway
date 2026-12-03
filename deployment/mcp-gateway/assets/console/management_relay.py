"""Audit the console's JSON configuration writes. Only nginx can reach this loopback listener."""
import http.client
import json
import os
import re
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import uuid4


LOG = Path("/data/mcp-audit/admin.jsonl")
# A configuration request is bounded at the same limit as the nginx listener.
LIMIT = 16 * 1024 * 1024
ID = re.compile(r"[\w.-]{1,128}\Z", re.ASCII)
HOP = {"host", "connection", "proxy-connection", "keep-alive", "te", "trailer",
       "transfer-encoding", "upgrade", "content-length", "accept-encoding"}


def append(event):
    line = json.dumps(dict(event, time=datetime.now(timezone.utc).isoformat()),
                      separators=(",", ":")).encode() + b"\n"
    fd = os.open(str(LOG), os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    try:
        if os.write(fd, line) != len(line):
            raise OSError("short audit write")
        os.fsync(fd)
    finally:
        os.close(fd)


def identify(headers):
    conn = http.client.HTTPConnection("127.0.0.1", 19181, timeout=4)
    try:
        conn.request("GET", "/identity", headers={k: headers[k] for k in ("Cookie", "Authorization") if headers.get(k)})
        response = conn.getresponse()
        return response.status, response.getheader("X-Audit-Actor", "")
    finally:
        conn.close()


def descriptor(path, method, body):
    parts = path.strip("/").split("/")
    kind = parts[1] if len(parts) > 1 else ""
    name = parts[2] if len(parts) > 2 and ID.fullmatch(parts[2]) else ""
    try:
        payload = json.loads(body) if body else {}
    except (ValueError, UnicodeError, RecursionError):
        payload = {}
    if isinstance(payload, dict) and (not name or name == "consumers"):
        candidate = payload.get("mcpServerName") or payload.get("name")
        if isinstance(candidate, str) and ID.fullmatch(candidate):
            name = candidate
    action = {"POST": "create", "PUT": "update", "PATCH": "update", "DELETE": "delete"}[method]
    if kind == "mcpServer":
        if method in ("POST","PUT") and len(parts) == 2:
            action = "publish"
        elif method == "DELETE" and len(parts) == 3 and parts[2] != "consumers":
            action = "withdraw"
        elif any("auth" in part.lower() or "consumer" in part.lower() for part in parts[2:]):
            action = "revoke_access" if method == "DELETE" else "authorize"
    # Keep only which configuration sections were submitted, never their values.
    fields = {"services":"后端", "domains":"域名", "consumerAuthInfo":"认证",
              "rawConfigurations":"工具配置", "allowedConsumers":"授权名单", "consumers":"授权名单"}
    changed = [label for key,label in fields.items() if isinstance(payload, dict) and key in payload]
    return {"summary": "、".join(changed), "resource": name, "service": name if kind == "mcpServer" else "", "action": action}


def existing_mcp(name, headers):
    """Read an authorized pre-change snapshot. Use it only to classify the write."""
    conn = http.client.HTTPConnection("127.0.0.1", 18002, timeout=5)
    try:
        conn.request("GET", "/v1/mcpServer/" + quote(name, safe=""), headers=headers)
        response = conn.getresponse()
        if response.status == 404:
            return False, {}
        if response.status not in (200, 502):
            return None, {}
        data = response.read(LIMIT + 1)
        if len(data) > LIMIT:
            return None, {}
        doc = json.loads(data)
        if response.status == 502 and isinstance(doc, dict) and doc.get("success") is False:
            if str(doc.get("message", "")).startswith("com.alibaba.higress.sdk.exception.NotFoundException:"):
                return False, {}
        if response.status == 200 and isinstance(doc, dict) and doc.get("success") is True:
            entity = doc.get("data")
            return (True, entity) if isinstance(entity, dict) else (False, {})
        return None, {}
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return None, {}
    finally:
        conn.close()


class Relay(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def write_config(self):
        path = urlsplit(self.path)
        if path.scheme or path.netloc or not path.path.startswith("/v1/"):
            return self.send_error(404)
        try:
            size = int(self.headers.get("Content-Length", 0))
        except ValueError:
            return self.send_error(400)
        if size < 0 or size > LIMIT or self.headers.get("Transfer-Encoding"):
            return self.send_error(413)
        body = self.rfile.read(size)
        # Persist only resource categories and validated resource identifiers.
        details = descriptor(path.path, self.command, body)
        category = path.path.split("/")[2]
        route = "/v1/" + (category if ID.fullmatch(category) else "unknown")
        if details["resource"]:
            route += "/" + details["resource"]
        event = dict(details, kind="config", method=self.command, uri=route, request_id=uuid4().hex, actor="unknown")
        upstream = http.client.HTTPConnection("127.0.0.1", 18002, timeout=60)
        try:
            status, actor = identify(self.headers)
            if status != 200 and status != 204:
                code = status if status in (401, 403) else 503
                append(dict(event, status=code, outcome="denied" if code < 500 else "error"))
                return self.send_error(code)
            if not actor:
                return self.send_error(503)
            event["actor"] = actor
            blocked = HOP | {x.strip().lower() for x in self.headers.get("Connection","").split(",")}
            headers = {k:v for k,v in self.headers.items() if k.lower() not in blocked}
            headers["Host"] = self.headers.get("Host", "localhost")
            headers["X-Request-ID"] = event["request_id"]
            if event["service"] and path.path.rstrip("/") == "/v1/mcpServer":
                present, before = existing_mcp(event["service"], headers)
                if present is True:
                    payload = json.loads(body)
                    sections = {"services":"后端", "domains":"域名", "description":"描述",
                                "consumerAuthInfo":"认证", "rawConfigurations":"工具配置"}
                    changed = [label for key,label in sections.items() if key in payload and payload[key] != before.get(key)]
                    event.update(action="authorize" if changed == ["认证"] else "update",
                                 summary="、".join(changed))
                elif present is None:
                    event["action"] = "save"
            append(dict(event, status=0, outcome="unknown", phase="start"))
            upstream.request(self.command, self.path, body=body, headers=headers)
            response = upstream.getresponse()
            data = response.read(LIMIT + 1)
            if len(data) > LIMIT:
                raise OSError("oversize management response")
            code = response.status
            outcome = "denied" if code in (401,403) else "error" if code >= 400 else "unknown"
            if 200 <= code < 300:
                try:
                    result = json.loads(data) if data else None
                except (UnicodeError, ValueError, RecursionError):
                    result = None
                if isinstance(result, dict) and isinstance(result.get("success"), bool):
                    outcome = "success" if result["success"] else "error"
                elif isinstance(result, dict) and event["resource"] and result.get("name") == event["resource"]:
                    outcome = "success"
                elif data.strip() in (b"", b"null") and code in (200,201,204):
                    outcome = "success"
            append(dict(event,status=code,outcome=outcome,phase="finish"))
            self.send_response(code)
            for k,v in response.getheaders():
                if k.lower() not in HOP | {"server","date","x-request-id"}:
                    self.send_header(k,v)
            self.send_header("X-Request-ID",event["request_id"])
            self.send_header("Content-Length",str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (OSError, http.client.HTTPException):
            self.send_error(503, "Management request unavailable; verify the saved state before retrying")
        finally:
            upstream.close()

    do_POST = do_PUT = do_PATCH = do_DELETE = write_config


if __name__ == "__main__":
    LOG.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    ThreadingHTTPServer(("127.0.0.1",19182),Relay).serve_forever()
