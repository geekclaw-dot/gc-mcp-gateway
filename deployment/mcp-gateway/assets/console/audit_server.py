#!/usr/bin/env python3
"""Loopback-only MCP audit query service for the Console."""

import hashlib
import http.client
import json
import os
import re
import sqlite3
import stat
import threading
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit


LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = 19181
USER_INFO_URL = "http://127.0.0.1:18002/user/info"
DATA_DIR = Path("/data/mcp-audit")
GATEWAY_LOG = DATA_DIR / "calls.jsonl"
GOVERNANCE_LOG = DATA_DIR / "governance.jsonl"
DEFAULT_LIMIT = 100
MAX_LIMIT = 500
MAX_LINE = 1024 * 1024
MAX_IDENTITY_RESPONSE = 64 * 1024
MAX_CREDENTIAL_HEADER = 8192
HEAD_SAMPLE = 512
AUTH_TIMEOUT = 3.0
GATEWAY_HOST = "127.0.0.1"
GATEWAY_PORT = 8080
TOOLS_TIMEOUT = 8.0
MAX_TOOLS_RESPONSE = 2 * 1024 * 1024
UNKNOWN = "unknown"
OUTCOMES = {"success", "denied", "error", "unknown"}
ACCESS_TYPES = {"config", "call", "discovery"}
DISCOVERY_ACTIONS = ("initialize", "notifications/initialized", "tools/list")
CONFIG_SUMMARY_FIELDS = ("后端", "域名", "描述", "认证", "工具配置", "授权名单")
CONFIG_SUMMARY_ALLOWED = set(CONFIG_SUMMARY_FIELDS)
IDENTIFIER_RE = re.compile(r"[A-Za-z0-9._:@-]{1,128}")


class AuthRejected(Exception):
    pass


class AuthUnavailable(Exception):
    pass


class QueryError(Exception):
    pass


def safe_header_text(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_CREDENTIAL_HEADER
        and all(ord(char) >= 32 and ord(char) != 127 for char in value)
    )


def safe_identifier(value):
    return (
        isinstance(value, str)
        and IDENTIFIER_RE.fullmatch(value.strip()) is not None
    )


def safe_label(value):
    if not isinstance(value, str):
        return UNKNOWN
    value = value.strip()
    if (
        not value
        or len(value) > 128
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        return UNKNOWN
    return value


def status_number(value):
    if type(value) is bool:
        return None
    if isinstance(value, int):
        status = value
    elif isinstance(value, str) and value.strip().isdigit():
        status = int(value.strip())
    else:
        return None
    return status if 100 <= status <= 599 else None


def duration_number(value):
    if type(value) is bool or value in (None, "", "-"):
        return None
    try:
        duration = float(value)
    except (TypeError, ValueError):
        return None
    if duration < 0 or duration > 86400000:
        return None
    duration = round(duration, 3)
    return int(duration) if duration.is_integer() else duration


def canonical_time(value):
    if not isinstance(value, str) or not value.strip():
        return UNKNOWN
    raw = value.strip()
    if len(raw) > 64:
        return UNKNOWN
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return UNKNOWN
    if parsed.tzinfo is None:
        return UNKNOWN
    parsed = parsed.astimezone(timezone.utc)
    return parsed.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def outcome_from_statuses(statuses, explicit=None):
    if isinstance(explicit, str) and explicit.strip().lower() in OUTCOMES:
        return explicit.strip().lower()
    values = [status for status in statuses if status is not None]
    if any(status in (401, 403) for status in values):
        return "denied"
    if any(status >= 400 for status in values):
        return "error"
    return "success" if values else UNKNOWN


def path_without_query(value):
    if not isinstance(value, str):
        return ""
    return value.split("?", 1)[0].split("#", 1)[0]


def protected_ingress_path(record):
    value = record.get("audit_path")
    if not isinstance(value, str) or not value.strip():
        return ""
    path = path_without_query(value)
    if (
        path == "/mcp"
        or path.startswith("/mcp/")
        or path.startswith("/mcp-servers/")
    ):
        return path
    return ""


def service_from_path(path):
    prefix = "/mcp-servers/"
    if not path.startswith(prefix):
        return UNKNOWN
    name = path[len(prefix):].split("/", 1)[0]
    if not name:
        return UNKNOWN
    name = unquote(name)
    return name if safe_identifier(name) else UNKNOWN


def config_summary(value):
    if isinstance(value, str):
        candidates = value.split("、")
    elif isinstance(value, dict):
        candidates = value.keys()
    elif isinstance(value, (list, tuple)):
        candidates = value
    else:
        return []
    selected = {
        item.strip()
        for item in candidates
        if isinstance(item, str) and item.strip() in CONFIG_SUMMARY_ALLOWED
    }
    return [field for field in CONFIG_SUMMARY_FIELDS if field in selected]


def is_mcp_access(record):
    if protected_ingress_path(record):
        return True
    if not record.get("audit_path"):
        path = path_without_query(record.get("path"))
        if path == "/mcp" or path.startswith("/mcp/") or "/mcp-servers/" in path:
            return True
    return any(
        record.get(name) not in (None, "", "-")
        for name in (
            "audit_consumer",
            "audit_tool",
            "audit_method",
            "audit_outcome",
            "mcp_user",
            "mcp_tool",
            "mcp_method",
        )
    )


def governance_event(record):
    if not isinstance(record, dict):
        return None
    service = safe_label(record.get("service"))
    if service != UNKNOWN and not safe_identifier(service):
        service = UNKNOWN
    user_id = safe_label(record.get("user_id"))
    if user_id != UNKNOWN and not safe_identifier(user_id):
        user_id = UNKNOWN
    method = safe_label(record.get("method"))
    reason = safe_label(record.get("reason"))
    decision = record.get("decision")
    status = status_number(record.get("status"))
    if decision == "deny" or (status in (401, 403, 429, 503) and decision != "observe"):
        outcome = "denied"
    elif decision in ("allow", "observe"):
        outcome = "success"
    else:
        outcome = UNKNOWN
    action = method if reason in (UNKNOWN, "") else method + " / " + reason
    request_id = safe_label(record.get("request_id"))
    if request_id != UNKNOWN and not safe_identifier(request_id):
        request_id = UNKNOWN
    return {
        "time": canonical_time(record.get("time")),
        "kind": "mcp",
        "actor": user_id,
        "service": service,
        "tool": safe_label(record.get("tool")),
        "action": action,
        "outcome": outcome,
        "status": status,
        "request_id": request_id,
        "duration_ms": duration_number(record.get("elapsed_ms")),
        "resource": "",
        "phase": "",
        "summary": [],
    }


def gateway_event(record):
    if not isinstance(record, dict) or not is_mcp_access(record):
        return None
    ingress_path = protected_ingress_path(record)
    response_status = status_number(record.get("response_code"))
    before_mcp = status_number(record.get("http_status_before_mcp"))
    explicit_outcome = record.get("audit_outcome")
    if isinstance(explicit_outcome, str) and explicit_outcome.strip().lower() in OUTCOMES:
        outcome = explicit_outcome.strip().lower()
    elif response_status in (401, 403) or before_mcp in (401, 403):
        outcome = "denied"
    elif any(
        status is not None and status >= 400
        for status in (response_status, before_mcp)
    ):
        outcome = "error"
    else:
        outcome = UNKNOWN

    actor = UNKNOWN
    if ingress_path:
        audit_consumer = safe_label(record.get("audit_consumer"))
        mcp_user = safe_label(record.get("mcp_user"))
        if audit_consumer != UNKNOWN and safe_identifier(audit_consumer):
            actor = audit_consumer
        elif mcp_user != UNKNOWN and safe_identifier(mcp_user):
            actor = mcp_user
    if actor != UNKNOWN and not safe_identifier(actor):
        actor = UNKNOWN
    request_id = safe_label(record.get("request_id"))
    if request_id != UNKNOWN and not safe_identifier(request_id):
        request_id = UNKNOWN
    duration_ms = duration_number(record.get("duration"))
    return {
        "time": canonical_time(record.get("start_time")),
        "kind": "mcp",
        "actor": actor,
        "service": service_from_path(ingress_path),
        "tool": safe_label(
            record.get("audit_tool")
            if record.get("audit_tool") not in (None, "", "-")
            else record.get("mcp_tool")
        ),
        "action": safe_label(
            record.get("audit_method")
            if record.get("audit_method") not in (None, "", "-")
            else record.get("mcp_method")
        ),
        "outcome": outcome,
        "status": response_status if response_status is not None else (
            before_mcp if before_mcp is not None else UNKNOWN
        ),
        "request_id": request_id,
        "duration_ms": duration_ms if duration_ms is not None else UNKNOWN,
        "resource": safe_label(record.get("resource")),
        "summary": [],
    }


def config_event(record):
    if not isinstance(record, dict) or record.get("kind") != "config":
        return None
    status = status_number(record.get("status"))
    phase = record.get("phase")
    if phase not in ("start", "finish"):
        phase = ""
    outcome = (
        UNKNOWN
        if phase == "start"
        else outcome_from_statuses((status,), record.get("outcome"))
    )
    actor = safe_label(record.get("actor"))
    if actor != UNKNOWN and not safe_identifier(actor):
        actor = UNKNOWN
    request_id = safe_label(record.get("request_id"))
    if request_id != UNKNOWN and not safe_identifier(request_id):
        request_id = UNKNOWN
    action = record.get("action")
    if action in (None, "", "-"):
        action = record.get("method")
    duration_ms = duration_number(record.get("duration_ms"))
    summary = config_summary(record.get("summary"))
    return {
        "time": canonical_time(record.get("time")),
        "kind": "config",
        "actor": actor,
        "service": safe_label(record.get("service")),
        "tool": safe_label(record.get("tool")),
        "action": safe_label(action),
        "outcome": outcome,
        "status": status if status is not None else UNKNOWN,
        "request_id": request_id,
        "duration_ms": duration_ms if duration_ms is not None else UNKNOWN,
        "resource": safe_label(record.get("resource")),
        "summary": summary,
        "_phase": phase,
    }


def verify_identity(cookie, authorization, user_info_url=USER_INFO_URL,
                    timeout=AUTH_TIMEOUT):
    if cookie is not None and (
        not cookie.strip() or not safe_header_text(cookie)
    ):
        raise AuthRejected
    if authorization is not None and (
        not authorization.strip() or not safe_header_text(authorization)
    ):
        raise AuthRejected
    if not cookie and not authorization:
        raise AuthRejected

    parsed = urlsplit(user_info_url)
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or parsed.username
        or parsed.query
        or parsed.fragment
        or parsed.path != "/user/info"
    ):
        raise AuthUnavailable
    connection = http.client.HTTPConnection(
        "127.0.0.1",
        parsed.port or 80,
        timeout=timeout,
    )
    headers = {"Accept": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    if authorization:
        headers["Authorization"] = authorization
    try:
        connection.request("GET", "/user/info", headers=headers)
        response = connection.getresponse()
        if response.status in (401, 403):
            raise AuthRejected
        if response.status != 200:
            raise AuthUnavailable
        content_length = response.getheader("Content-Length")
        if content_length is not None:
            try:
                length = int(content_length)
            except ValueError:
                raise AuthUnavailable
            if length < 0 or length > MAX_IDENTITY_RESPONSE:
                raise AuthUnavailable
        raw = response.read(MAX_IDENTITY_RESPONSE + 1)
        if len(raw) > MAX_IDENTITY_RESPONSE:
            raise AuthUnavailable
        value = json.loads(raw)
    except AuthRejected:
        raise
    except (OSError, http.client.HTTPException, ValueError, UnicodeDecodeError,
            json.JSONDecodeError):
        raise AuthUnavailable
    finally:
        connection.close()

    if not isinstance(value, dict) or value.get("success") is not True:
        raise AuthUnavailable
    data = value.get("data")
    actor = data.get("name") if isinstance(data, dict) else None
    if not safe_identifier(actor):
        raise AuthRejected
    return actor.strip()


def parse_tools_payload(raw):
    text = raw.decode("utf-8")
    candidates = []
    stripped = text.strip()
    if stripped.startswith("{"):
        candidates.append(stripped)
    for line in text.splitlines():
        if line.startswith("data:"):
            candidates.append(line[5:].strip())
    for candidate in candidates:
        if not candidate:
            continue
        payload = json.loads(candidate)
        tools = payload.get("result", {}).get("tools") if isinstance(payload, dict) else None
        if isinstance(tools, list):
            parsed = []
            for tool in tools:
                if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
                    continue
                name = tool["name"].strip()
                if not name or len(name) > 128:
                    continue
                description = tool.get("description")
                if not isinstance(description, str):
                    description = ""
                parsed.append({
                    "name": name,
                    "description": description.strip()[:500],
                })
            return parsed
    raise ValueError("tools response missing")


def list_live_tools(name, gateway_port=GATEWAY_PORT, timeout=TOOLS_TIMEOUT):
    if not safe_identifier(name):
        raise QueryError
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
    connection = http.client.HTTPConnection(GATEWAY_HOST, gateway_port, timeout=timeout)
    try:
        connection.request(
            "POST",
            "/mcp-servers/" + name,
            body=body,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
        )
        response = connection.getresponse()
        raw = response.read(MAX_TOOLS_RESPONSE + 1)
        if response.status != 200 or len(raw) > MAX_TOOLS_RESPONSE:
            raise OSError("tools unavailable")
        return parse_tools_payload(raw)
    finally:
        connection.close()


class AuditStore:
    def __init__(self, data_dir=DATA_DIR, gateway_log=GATEWAY_LOG,
                 admin_log=None, governance_log=None):
        self.data_dir = Path(data_dir)
        self.gateway_log = Path(gateway_log)
        self.admin_log = Path(admin_log) if admin_log else self.data_dir / "admin.jsonl"
        self.governance_log = Path(governance_log) if governance_log else self.data_dir / "governance.jsonl"
        self.database = self.data_dir / "audit.sqlite3"
        self.lock = threading.RLock()
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._initialize()

    def _connect(self):
        connection = sqlite3.connect(
            str(self.database),
            timeout=5,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def _initialize(self):
        with self.lock, closing(self._connect()) as connection:
            with connection:
                connection.execute("PRAGMA journal_mode = WAL")
                connection.executescript(
                    """
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY,
                    fingerprint TEXT NOT NULL UNIQUE,
                    time TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    service TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    action TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    status INTEGER,
                    request_id TEXT NOT NULL,
                    duration_ms REAL,
                    resource TEXT NOT NULL,
                    phase TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT '[]'
                );
                CREATE INDEX IF NOT EXISTS events_time_idx ON events(time, id);
                CREATE INDEX IF NOT EXISTS events_actor_idx ON events(actor);
                CREATE INDEX IF NOT EXISTS events_service_idx ON events(service);
                CREATE INDEX IF NOT EXISTS events_tool_idx ON events(tool);
                CREATE INDEX IF NOT EXISTS events_outcome_idx ON events(outcome);
                CREATE INDEX IF NOT EXISTS events_request_idx ON events(request_id);
                CREATE TABLE IF NOT EXISTS sources (
                    source_key TEXT PRIMARY KEY,
                    offset INTEGER NOT NULL,
                    head_digest TEXT NOT NULL
                );
                    """
                )
                columns = {
                    row[1]
                    for row in connection.execute("PRAGMA table_info(events)")
                }
                if "phase" not in columns:
                    connection.execute(
                        "ALTER TABLE events ADD COLUMN phase TEXT NOT NULL DEFAULT ''"
                    )
                if "summary" not in columns:
                    connection.execute(
                        "ALTER TABLE events ADD COLUMN summary TEXT NOT NULL DEFAULT '[]'"
                    )

    def sync(self):
        with self.lock:
            self._sync_file(self.admin_log, "config", config_event)
            self._sync_file(self.gateway_log, "mcp", gateway_event)
            self._sync_file(self.governance_log, "governance", governance_event)

    def _source_paths(self, source_path):
        paths = []
        if source_path.is_file():
            paths.append(source_path)
        rotated = source_path.parent.glob(source_path.name + ".*")
        paths.extend(
            path for path in rotated
            if path.is_file() and not path.name.endswith(".gz")
        )
        return sorted(set(paths), key=lambda path: (path.name != source_path.name, path.name))

    def _sync_file(self, source_path, source_kind, converter):
        for path in self._source_paths(source_path):
            try:
                file_stat = path.stat()
            except OSError:
                continue
            if not stat.S_ISREG(file_stat.st_mode):
                continue
            source_key = "%s:%s:%s" % (
                source_kind,
                file_stat.st_dev,
                file_stat.st_ino,
            )
            self._read_source(path, source_key, converter)

    def _read_source(self, path, source_key, converter):
        try:
            stream = path.open("rb")
        except OSError:
            return
        with stream:
            file_stat = os.fstat(stream.fileno())
            head_digest = hashlib.sha256(stream.read(HEAD_SAMPLE)).hexdigest()
            with self.lock, closing(self._connect()) as connection:
                with connection:
                    row = connection.execute(
                        """
                        SELECT offset, head_digest
                        FROM sources
                        WHERE source_key = ?
                        """,
                        (source_key,),
                    ).fetchone()
                    offset = row["offset"] if row else 0
                    if (
                        offset < 0
                        or offset > file_stat.st_size
                        or (
                            row is not None
                            and row["head_digest"] != head_digest
                        )
                    ):
                        offset = 0
                    stream.seek(offset)
                    while True:
                        line = stream.readline(MAX_LINE + 1)
                        if not line:
                            break
                        if len(line) > MAX_LINE:
                            while line and not line.endswith(b"\n"):
                                line = stream.readline(MAX_LINE + 1)
                            offset = stream.tell()
                            continue
                        if not line.endswith(b"\n"):
                            break
                        offset = stream.tell()
                        try:
                            record = json.loads(line.decode("utf-8"))
                        except (UnicodeDecodeError, json.JSONDecodeError):
                            continue
                        event = converter(record)
                        if event is None:
                            continue
                        encoded = json.dumps(
                            event,
                            sort_keys=True,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ).encode("utf-8")
                        fingerprint = hashlib.sha256(encoded).hexdigest()
                        connection.execute(
                            """
                            INSERT OR IGNORE INTO events
                            (fingerprint, time, kind, actor, service, tool, action,
                             outcome, status, request_id, duration_ms, resource,
                             phase, summary)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                fingerprint,
                                event["time"],
                                event["kind"],
                                event["actor"],
                                event["service"],
                                event["tool"],
                                event["action"],
                                event["outcome"],
                                (
                                    event["status"]
                                    if type(event["status"]) is int
                                    else None
                                ),
                                event["request_id"],
                                (
                                    event["duration_ms"]
                                    if type(event["duration_ms"]) in (int, float)
                                    else None
                                ),
                                event["resource"],
                                event.get("_phase", ""),
                                json.dumps(
                                    event["summary"],
                                    ensure_ascii=False,
                                    separators=(",", ":"),
                                ),
                            ),
                        )
                    connection.execute(
                        """
                        INSERT OR REPLACE INTO sources
                        (source_key, offset, head_digest)
                        VALUES (?, ?, ?)
                        """,
                        (source_key, offset, head_digest),
                    )

    @staticmethod
    def _query_text(query, name):
        values = query.get(name)
        if values is None:
            return None
        if len(values) != 1 or not safe_header_text(values[0]):
            raise QueryError
        return values[0].strip() or None

    def query(self, query):
        clauses = []
        parameters = []
        time_from = self._query_text(query, "from")
        time_to = self._query_text(query, "to")
        if time_from is not None:
            start = canonical_time(time_from)
            if start == UNKNOWN:
                raise QueryError
            clauses.append("time >= ?")
            parameters.append(start)
        if time_to is not None:
            end = canonical_time(time_to)
            if end == UNKNOWN:
                raise QueryError
            clauses.append("time < ?")
            parameters.append(end)

        for parameter, column in (
            ("actor", "actor"),
            ("service", "service"),
            ("tool", "tool"),
            ("request_id", "request_id"),
        ):
            value = self._query_text(query, parameter)
            if value is not None:
                clauses.append(column + " = ?")
                parameters.append(value)

        outcome_values = query.get("outcome", [])
        result_values = query.get("result", [])
        if (
            len(outcome_values) > 1
            or len(result_values) > 1
            or (outcome_values and result_values)
        ):
            raise QueryError
        outcome = (outcome_values or result_values or [None])[0]
        if outcome is not None:
            if outcome not in OUTCOMES:
                raise QueryError
            clauses.append("outcome = ?")
            parameters.append(outcome)

        access_type = self._query_text(query, "type")
        if access_type is not None:
            if access_type not in ACCESS_TYPES:
                raise QueryError
            if access_type == "config":
                clauses.append("kind = ?")
                parameters.append("config")
            elif access_type == "call":
                clauses.append("(kind = ? AND (action = ? OR action LIKE ?))")
                parameters.extend(("mcp", "tools/call", "tools/call / %"))
            else:
                clauses.append(
                    "(kind = ? AND (action IN (?, ?, ?) OR action LIKE ? OR action LIKE ? OR action LIKE ?))"
                )
                parameters.extend((
                    "mcp",
                    *DISCOVERY_ACTIONS,
                    "initialize / %",
                    "notifications/initialized / %",
                    "tools/list / %",
                ))

        limit_values = query.get("limit", [])
        if not limit_values:
            limit = DEFAULT_LIMIT
        else:
            if len(limit_values) != 1:
                raise QueryError
            try:
                limit = int(limit_values[0])
            except ValueError:
                raise QueryError
            if limit < 1:
                raise QueryError
            limit = min(limit, MAX_LIMIT)

        allowed = {
            "from", "to", "actor", "service", "tool", "outcome", "result",
            "request_id", "limit", "type",
        }
        if any(name not in allowed for name in query):
            raise QueryError

        sql = """
            SELECT time, kind, actor, service, tool, action, outcome, status,
                   request_id, duration_ms, resource, summary
            FROM events AS e
        """
        canonical = """
            AND (
                (
                    e.phase = 'finish'
                    AND (
                        e.request_id = 'unknown'
                        OR NOT EXISTS (
                            SELECT 1
                            FROM events AS newer
                            WHERE newer.kind = 'config'
                              AND newer.phase = 'finish'
                              AND newer.request_id = e.request_id
                              AND newer.id > e.id
                        )
                    )
                )
                OR (
                    e.phase = 'start'
                    AND (
                        e.request_id = 'unknown'
                        OR NOT EXISTS (
                            SELECT 1
                            FROM events AS ended
                            WHERE ended.kind = 'config'
                              AND ended.phase = 'finish'
                              AND ended.request_id = e.request_id
                        )
                    )
                )
                OR e.phase NOT IN ('start', 'finish')
            )
            AND NOT (
                e.kind = 'mcp'
                AND e.request_id <> 'unknown'
                AND instr(e.action, ' / ') = 0
                AND EXISTS (
                    SELECT 1
                    FROM events AS decided
                    WHERE decided.kind = 'mcp'
                      AND decided.request_id = e.request_id
                      AND instr(decided.action, ' / ') > 0
                )
            )
        """
        if clauses:
            sql += " WHERE " + " AND ".join(clauses) + canonical
        else:
            sql += " WHERE true " + canonical
        sql += (
            " ORDER BY CASE WHEN time = 'unknown' THEN 1 ELSE 0 END,"
            " time DESC, id DESC LIMIT ?"
        )
        parameters.append(limit)
        with self.lock, closing(self._connect()) as connection:
            rows = connection.execute(sql, parameters).fetchall()
        events = []
        for row in rows:
            event = dict(row)
            if event["status"] is None:
                event["status"] = UNKNOWN
            if event["duration_ms"] is None:
                event["duration_ms"] = UNKNOWN
            try:
                event["summary"] = config_summary(json.loads(event["summary"]))
            except (TypeError, ValueError, json.JSONDecodeError):
                event["summary"] = []
            events.append(event)
        return events


class AuditHandler(BaseHTTPRequestHandler):
    server_version = "MCPAudit"
    sys_version = ""

    def log_message(self, fmt, *args):
        return

    def send_json(self, status, value, headers=None):
        body = json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def authenticate(self):
        cookie = self.headers.get("Cookie")
        authorization = self.headers.get("Authorization")
        try:
            return verify_identity(
                cookie,
                authorization,
                self.server.user_info_url,
                self.server.auth_timeout,
            )
        except AuthRejected:
            self.send_json(401, {"error": "unauthorized"})
        except AuthUnavailable:
            self.send_json(503, {"error": "identity_unavailable"})
        return None

    def do_GET(self):
        parsed = urlsplit(self.path)
        if parsed.path not in ("/identity", "/events", "/tools"):
            return self.send_json(404, {"error": "not_found"})
        actor = self.authenticate()
        if actor is None:
            return
        if parsed.path == "/identity":
            return self.send_json(
                200,
                {"actor": actor},
                {"X-Audit-Actor": actor},
            )
        if parsed.path == "/tools":
            names = parse_qs(parsed.query, keep_blank_values=True).get("name", [])
            name = names[0].strip() if len(names) == 1 else ""
            try:
                tools = list_live_tools(
                    name,
                    getattr(self.server, "gateway_port", GATEWAY_PORT),
                    getattr(self.server, "tools_timeout", TOOLS_TIMEOUT),
                )
            except QueryError:
                return self.send_json(400, {"error": "invalid_query"})
            except (OSError, http.client.HTTPException, ValueError, UnicodeDecodeError, json.JSONDecodeError):
                return self.send_json(503, {"error": "tools_unavailable"})
            return self.send_json(200, {"name": name, "tools": tools}, {"X-Audit-Actor": actor})
        try:
            self.server.store.sync()
            events = self.server.store.query(
                parse_qs(parsed.query, keep_blank_values=True)
            )
        except QueryError:
            return self.send_json(400, {"error": "invalid_query"})
        except (OSError, sqlite3.Error):
            return self.send_json(503, {"error": "audit_unavailable"})
        self.send_json(200, {"events": events}, {"X-Audit-Actor": actor})

    def do_POST(self):
        return self.send_json(405, {"error": "method_not_allowed"})

    def do_PUT(self):
        return self.send_json(405, {"error": "method_not_allowed"})

    def do_DELETE(self):
        return self.send_json(405, {"error": "method_not_allowed"})


def make_server(port=LISTEN_PORT, data_dir=DATA_DIR, gateway_log=GATEWAY_LOG,
                admin_log=None, user_info_url=USER_INFO_URL,
                auth_timeout=AUTH_TIMEOUT, gateway_port=GATEWAY_PORT,
                tools_timeout=TOOLS_TIMEOUT):
    store = AuditStore(data_dir, gateway_log, admin_log)
    store.sync()
    httpd = ThreadingHTTPServer((LISTEN_HOST, port), AuditHandler)
    httpd.daemon_threads = True
    httpd.store = store
    httpd.user_info_url = user_info_url
    httpd.auth_timeout = auth_timeout
    httpd.gateway_port = gateway_port
    httpd.tools_timeout = tools_timeout
    return httpd


def main():
    httpd = make_server()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
