#!/usr/bin/env python3
"""Callee-side authorization for console-published DIRECT_ROUTE MCP servers."""

import base64
import csv
import hmac
import http.client
import io
import json
import os
import re
import secrets
import threading
import time
import uuid
import zipfile
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree


LISTEN_HOST = "127.0.0.1"
ADMIN_PORT = 19183
AUTH_PORT = 19184
PROXY_PORT = 19185
DATA_DIR = Path("/data/mcp-governance")
AUDIT_LOG = Path("/data/mcp-audit/governance.jsonl")
USER_INFO_IDENTITY = "http://127.0.0.1:19181/identity"
CONSOLE_MCP_SERVER = "http://127.0.0.1:18002/v1/mcpServer/"
CONSOLE_SERVICE_SOURCES = "http://127.0.0.1:18002/v1/service-sources"
MAX_BODY = 64 * 1024
MAX_IMPORT_BODY = 2 * 1024 * 1024
MAX_POLICY = 1024 * 1024
MAX_IMPORT_FILE = 1024 * 1024
MAX_TOOLS_RESPONSE = 2 * 1024 * 1024
TOOLS_TIMEOUT = 8.0
AUTH_TIMEOUT = 3.0
IDENTIFIER_RE = re.compile(r"[A-Za-z0-9._:@-]{1,128}")
ROLE_RE = re.compile(r"[A-Za-z0-9._:@-]{1,64}")
SERVER_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
AUTH_RE = re.compile(r"Bearer ([^\s]+)", re.IGNORECASE)
REQUEST_ID_RE = re.compile(
    r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
    r"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
)
DISCOVERY_METHODS = {"initialize", "notifications/initialized", "tools/list"}
DEFAULT_SERVERS = {
    "asr": "http://172.17.0.1:8096/mcp",
    "ocr": "http://172.17.0.1:8097/mcp",
    "custum": "http://172.17.0.1:8095/mcp",
    "bd-mcp": "http://172.17.0.1:8101/mcp",
    "mcp-email": "http://172.17.0.1:8102/mcp",
}
DEFAULT_CLUSTERS = {
    "asr": "outbound|80||jenkins-asr.static",
    "ocr": "outbound|80||jenkins-ocr.static",
    "custum": "outbound|80||jenkins-custum.static",
    "bd-mcp": "outbound|80||jenkins-bd-mcp.static",
    "mcp-email": "outbound|80||jenkins-mcp-email.static",
}
PROTECTION_FIELDS = (
    "max_connections",
    "max_pending_requests",
    "max_requests",
    "consecutive_5xx",
    "interval_seconds",
    "ejection_seconds",
    "route_timeout_seconds",
)
LIVE_CONFIGMAP = Path("/data/configmaps/higress-config.yaml")
STATE_CONFIGMAP = Path("/data/gateway/configmaps/higress-config.yaml")
LIVE_PROTECTION = Path("/data/envoyfilters/mcp-jenkins-backend-protection.yaml")
STATE_PROTECTION = Path("/data/gateway/envoyfilters/mcp-jenkins-backend-protection.yaml")
LIVE_BRIDGE = Path("/data/mcpbridges/default.yaml")
STATE_BRIDGE = Path("/data/gateway/mcpbridges/default.yaml")
LIVE_INGRESS_DIR = Path("/data/ingresses")
STATE_INGRESS_DIR = Path("/data/gateway/ingresses")
MESH_FILE = Path("/etc/istio/config/mesh")
FIXTURE_CLUSTER = "outbound|8080||mvp-fixtures.dns"
FRONT_REGISTRY = {
    "name": "mcp-callee-front",
    "type": "static",
    "domain": "127.0.0.1:19185",
    "port": 80,
}
MAX_FORWARD = 8 * 1024 * 1024
DEFAULT_FORWARD_TIMEOUT = 3600.0


class ConfigError(Exception):
    pass


class AuthRejected(Exception):
    pass


class AuthUnavailable(Exception):
    pass


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def safe_identifier(value, pattern=IDENTIFIER_RE):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def safe_user_name(value):
    return header_text(value, 64)


def safe_role_name(value):
    return header_text(value, 64) and value == value.strip()


def cell_text(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    return str(value).strip()


def normalize_header(value):
    return re.sub(r"\s+", "", cell_text(value)).lower()


def header_indexes(row):
    name_index = None
    id_index = None
    for index, cell in enumerate(row):
        label = normalize_header(cell)
        if label in {"名称", "姓名", "用户名称", "邮箱", "email", "name", "username"}:
            name_index = index
        elif label in {"用户id", "userid", "user_id", "id"}:
            id_index = index
    if name_index is None or id_index is None:
        return None
    return name_index, id_index


def rows_to_users(rows):
    if not rows:
        raise ConfigError("empty_import")
    indexes = header_indexes(rows[0])
    has_header = indexes is not None
    data_rows = rows[1:] if has_header else rows
    if indexes is None:
        indexes = (0, 1)
    users = []
    errors = []
    seen = set()
    for offset, row in enumerate(data_rows, start=2 if has_header else 1):
        if not any(cell_text(cell) for cell in row):
            continue
        name = cell_text(row[indexes[0]] if indexes[0] < len(row) else "")
        user_id = cell_text(row[indexes[1]] if indexes[1] < len(row) else "")
        if not safe_user_name(name) or not safe_identifier(user_id):
            errors.append({"row": offset, "error": "invalid_user"})
            continue
        if user_id in seen:
            errors.append({"row": offset, "error": "duplicate_user_id"})
            continue
        seen.add(user_id)
        users.append({"name": name, "user_id": user_id})
    if not users and errors:
        raise ConfigError("invalid_import")
    return users, errors


def parse_csv_users(raw):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ConfigError("invalid_import") from error
    return rows_to_users(list(csv.reader(io.StringIO(text))))


def xlsx_shared_strings(archive):
    if "xl/sharedStrings.xml" not in archive.namelist():
        return []
    root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
    values = []
    for item in root:
        texts = [node.text or "" for node in item.iter() if node.tag.endswith("}t") or node.tag == "t"]
        values.append("".join(texts))
    return values


def xlsx_cell_value(cell, shared):
    cell_type = cell.attrib.get("t")
    if cell_type == "inlineStr":
        texts = [node.text or "" for node in cell.iter() if node.tag.endswith("}t") or node.tag == "t"]
        return "".join(texts)
    value_node = None
    for child in cell:
        if child.tag.endswith("}v") or child.tag == "v":
            value_node = child
            break
    raw = value_node.text if value_node is not None and value_node.text is not None else ""
    if cell_type == "s":
        try:
            return shared[int(raw)]
        except (ValueError, IndexError):
            return ""
    if re.fullmatch(r"-?\d+\.0+", raw or ""):
        return raw.split(".", 1)[0]
    return raw


def xlsx_col_index(ref):
    letters = "".join(char for char in ref if char.isalpha())
    index = 0
    for char in letters:
        index = index * 26 + (ord(char.upper()) - 64)
    return max(index - 1, 0)


def parse_xlsx_users(raw):
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as error:
        raise ConfigError("invalid_import") from error
    with archive:
        sheets = sorted(
            name for name in archive.namelist()
            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
        )
        if not sheets:
            raise ConfigError("invalid_import")
        shared = xlsx_shared_strings(archive)
        root = ElementTree.fromstring(archive.read(sheets[0]))
        rows = []
        for row in root.iter():
            if not (row.tag.endswith("}row") or row.tag == "row"):
                continue
            values = []
            for cell in row:
                if not (cell.tag.endswith("}c") or cell.tag == "c"):
                    continue
                index = xlsx_col_index(cell.attrib.get("r", "A1"))
                while len(values) <= index:
                    values.append("")
                values[index] = xlsx_cell_value(cell, shared)
            rows.append(values)
    return rows_to_users(rows)


def parse_import_users(filename, raw):
    name = (filename or "").lower()
    if name.endswith(".csv"):
        return parse_csv_users(raw)
    if name.endswith(".xlsx"):
        return parse_xlsx_users(raw)
    raise ConfigError("unsupported_import")


def header_text(value, limit):
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and all(ord(char) >= 32 and ord(char) != 127 for char in value)
    )


def atomic_write(path, text, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name("." + path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(str(temporary), mode)
    os.replace(str(temporary), str(path))


def read_json(path, limit=MAX_POLICY):
    try:
        raw = Path(path).read_bytes()
    except OSError as error:
        raise ConfigError from error
    if len(raw) > limit:
        raise ConfigError
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ConfigError from error
    if not isinstance(value, dict):
        raise ConfigError
    return value


def write_json(path, value, mode=0o600):
    atomic_write(path, json.dumps(value, indent=2, sort_keys=True) + "\n", mode)


def optional_positive_int(value, maximum=1000000):
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError
    if value < 1 or value > maximum:
        raise ConfigError
    return value


def clean_protection(raw):
    source = raw if isinstance(raw, dict) else {}
    cleaned = {}
    for field in PROTECTION_FIELDS:
        cleaned[field] = optional_positive_int(source.get(field), maximum=86400 if field == "route_timeout_seconds" else 1000000)
    return cleaned


def clean_tool_limit(raw):
    source = raw if isinstance(raw, dict) else {}
    user_qps = {}
    raw_users = source.get("user_qps") if isinstance(source.get("user_qps"), dict) else {}
    for user_id, value in raw_users.items():
        if safe_identifier(user_id):
            qps = optional_positive_int(value)
            if qps:
                user_qps[user_id] = qps
    return {
        "qps": optional_positive_int(source.get("qps")),
        "max_concurrent": optional_positive_int(source.get("max_concurrent")),
        "timeout_seconds": optional_positive_int(source.get("timeout_seconds"), maximum=86400),
        "user_qps": user_qps,
    }


def clean_tool_limits(raw, known_tools=None):
    source = raw if isinstance(raw, dict) else {}
    cleaned = {}
    for tool_name, item in source.items():
        if not safe_identifier(tool_name):
            raise ConfigError
        if known_tools is not None and tool_name not in known_tools:
            raise ConfigError
        cleaned[tool_name] = clean_tool_limit(item)
    return cleaned


def tool_limit_for(server, tool, user_id):
    limits = server.get("tool_limits") if isinstance(server.get("tool_limits"), dict) else {}
    item = clean_tool_limit(limits.get(tool) if isinstance(limits.get(tool), dict) else {})
    qps = item["qps"] or optional_positive_int(server.get("default_qps"))
    if user_id and user_id in item["user_qps"]:
        qps = item["user_qps"][user_id]
    timeout = item["timeout_seconds"] or optional_positive_int(
        (server.get("protection") or {}).get("route_timeout_seconds")
        if isinstance(server.get("protection"), dict) else None,
        maximum=86400,
    )
    return {
        "qps": qps,
        "max_concurrent": item["max_concurrent"],
        "timeout_seconds": timeout,
    }


def protection_configured(protection):
    return any(protection.get(field) for field in PROTECTION_FIELDS)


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
                if not safe_identifier(name):
                    continue
                description = tool.get("description")
                if not isinstance(description, str):
                    description = ""
                item = {
                    "name": name,
                    "description": description.strip()[:500],
                }
                schema = tool.get("inputSchema")
                if not isinstance(schema, dict):
                    schema = tool.get("input_schema")
                if isinstance(schema, dict):
                    item["inputSchema"] = schema
                parsed.append(item)
            return parsed
    raise ValueError("tools response missing")


def bearer_token(headers):
    value = headers.get("Authorization") if hasattr(headers, "get") else None
    if not isinstance(value, str):
        return None
    match = AUTH_RE.fullmatch(value.strip())
    if not match or len(match.group(1)) > 4096:
        return None
    return match.group(1)


def tokens_match(actual, expected):
    if not isinstance(actual, str) or not isinstance(expected, str) or not expected:
        return False
    return hmac.compare_digest(actual.encode("utf-8"), expected.encode("utf-8"))


def read_user_id(body):
    params = body.get("params") if isinstance(body, dict) else None
    meta = params.get("_meta") if isinstance(params, dict) else None
    context = meta.get("io.geekclaw/authContext") if isinstance(meta, dict) else None
    user_id = context.get("user_id") if isinstance(context, dict) else None
    if isinstance(user_id, str) and safe_identifier(user_id.strip()):
        return user_id.strip()
    return None


def request_id_from(headers):
    value = headers.get("X-Request-ID") if hasattr(headers, "get") else None
    if isinstance(value, str) and REQUEST_ID_RE.fullmatch(value):
        return value
    return str(uuid.uuid4())


class GovernanceStore:
    def __init__(self, data_dir=DATA_DIR, audit_log=AUDIT_LOG):
        self.data_dir = Path(data_dir)
        self.policy_path = self.data_dir / "policy.json"
        self.secrets_path = self.data_dir / "secrets.json"
        self.audit_log = Path(audit_log)
        self.lock = threading.RLock()
        self.hits = {}
        self.tool_inflight = {}
        self.backend_inflight = {}
        self.backend_failures = {}
        self.backend_ejected_until = {}
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.audit_log.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.ensure_defaults()

    def ensure_defaults(self):
        with self.lock:
            policy = self._load_policy_unlocked()
            secrets_doc = self._load_secrets_unlocked()
            changed_policy = False
            changed_secrets = False
            servers = policy.setdefault("servers", {})
            for name, backend_url in DEFAULT_SERVERS.items():
                current = servers.get(name)
                if not isinstance(current, dict):
                    servers[name] = {
                        "backend_url": backend_url,
                        "tools": [],
                        "tool_roles": {},
                        "tool_limits": {},
                        "default_qps": None,
                        "discovery_qps": None,
                        "discovered_at": "",
                        "protection": {},
                    }
                    changed_policy = True
                else:
                    current_url = current.get("backend_url")
                    if not current_url or is_front_backend(current_url):
                        if current_url != backend_url:
                            current["backend_url"] = backend_url
                            changed_policy = True
                    current.setdefault("tools", [])
                    current.setdefault("tool_roles", {})
                    current.setdefault("tool_limits", {})
                    current.setdefault("default_qps", None)
                    current.setdefault("discovery_qps", None)
                    current.setdefault("discovered_at", "")
                    current.setdefault("protection", {})
            policy.setdefault("roles", [])
            policy.setdefault("users", [])
            for name in DEFAULT_SERVERS:
                entry = secrets_doc.setdefault(name, {})
                if not isinstance(entry, dict):
                    secrets_doc[name] = entry = {}
                    changed_secrets = True
                for field in ("backend", "entry"):
                    value = entry.get(field)
                    if not isinstance(value, str) or not value:
                        entry[field] = secrets.token_urlsafe(32)
                        changed_secrets = True
            if changed_policy or not self.policy_path.is_file():
                write_json(self.policy_path, policy)
            if changed_secrets or not self.secrets_path.is_file():
                write_json(self.secrets_path, secrets_doc)

    def _load_policy_unlocked(self):
        if not self.policy_path.is_file():
            return {"roles": [], "users": [], "servers": {}}
        return read_json(self.policy_path)

    def _load_secrets_unlocked(self):
        if not self.secrets_path.is_file():
            return {}
        return read_json(self.secrets_path)

    def snapshot(self):
        with self.lock:
            return self._load_policy_unlocked(), self._load_secrets_unlocked()

    def _catalog_from_policy(self, policy):
        users = []
        seen = set()
        for item in policy.get("users") or []:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            user_id = item.get("user_id")
            if not safe_user_name(name) or not safe_identifier(user_id) or user_id in seen:
                continue
            seen.add(user_id)
            users.append({"name": name, "user_id": user_id})
        for role in policy.get("roles") or []:
            if not isinstance(role, dict) or not isinstance(role.get("users"), list):
                continue
            for user_id in role.get("users"):
                if safe_identifier(user_id) and user_id not in seen:
                    seen.add(user_id)
                    users.append({"name": user_id, "user_id": user_id})
        return users

    def public_users(self):
        policy, _secrets = self.snapshot()
        return self._catalog_from_policy(policy)

    def public_roles(self):
        policy, _secrets = self.snapshot()
        roles = []
        for item in policy.get("roles") or []:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            users = item.get("users")
            if not safe_role_name(name) or not isinstance(users, list):
                continue
            roles.append({
                "name": name,
                "users": [user for user in users if safe_identifier(user)],
            })
        return roles

    def save_users(self, users):
        if not isinstance(users, list):
            raise ConfigError
        cleaned = []
        seen = set()
        for item in users:
            if not isinstance(item, dict):
                raise ConfigError
            name = item.get("name")
            user_id = item.get("user_id")
            if not safe_user_name(name) or not safe_identifier(user_id) or user_id in seen:
                raise ConfigError
            seen.add(user_id)
            cleaned.append({"name": name, "user_id": user_id})
        with self.lock:
            policy = self._load_policy_unlocked()
            policy["users"] = cleaned
            roles = []
            for item in policy.get("roles") or []:
                if not isinstance(item, dict):
                    continue
                name = item.get("name")
                members = item.get("users")
                if not safe_role_name(name) or not isinstance(members, list):
                    continue
                roles.append({
                    "name": name,
                    "users": [user for user in members if user in seen],
                })
            policy["roles"] = roles
            write_json(self.policy_path, policy)
        return self.public_users()

    def import_users(self, filename, content_base64):
        if not isinstance(filename, str) or not isinstance(content_base64, str):
            raise ConfigError("invalid_import")
        try:
            raw = base64.b64decode(content_base64, validate=True)
        except (ValueError, TypeError) as error:
            raise ConfigError("invalid_import") from error
        if not raw or len(raw) > MAX_IMPORT_FILE:
            raise ConfigError("invalid_import")
        imported, errors = parse_import_users(filename, raw)
        current = {item["user_id"]: item for item in self.public_users()}
        created = 0
        updated = 0
        for item in imported:
            previous = current.get(item["user_id"])
            if previous is None:
                created += 1
            elif previous.get("name") != item["name"]:
                updated += 1
            current[item["user_id"]] = item
        users = self.save_users(list(current.values()))
        return {
            "users": users,
            "imported": created,
            "updated": updated,
            "errors": errors,
        }

    def ensure_server(self, name, backend_url=None):
        if not safe_identifier(name, SERVER_RE):
            raise ConfigError
        if backend_url is not None and is_front_backend(backend_url):
            backend_url = DEFAULT_SERVERS.get(name)
        if backend_url is not None and (
            not isinstance(backend_url, str)
            or not backend_url.startswith("http://")
            or urlsplit(backend_url).username
        ):
            raise ConfigError
        with self.lock:
            policy = self._load_policy_unlocked()
            servers = policy.setdefault("servers", {})
            current = servers.get(name)
            changed = False
            if not isinstance(current, dict):
                servers[name] = {
                    "backend_url": backend_url or "",
                    "tools": [],
                    "tool_roles": {},
                    "tool_limits": {},
                    "default_qps": None,
                    "discovery_qps": None,
                    "discovered_at": "",
                    "protection": {},
                }
                changed = True
            else:
                current.setdefault("tools", [])
                current.setdefault("tool_roles", {})
                current.setdefault("tool_limits", {})
                current.setdefault("default_qps", None)
                current.setdefault("discovery_qps", None)
                current.setdefault("discovered_at", "")
                current.setdefault("protection", {})
                if backend_url and current.get("backend_url") != backend_url:
                    current["backend_url"] = backend_url
                    changed = True
                elif "backend_url" not in current:
                    current["backend_url"] = ""
                    changed = True
            if changed or not self.policy_path.is_file():
                write_json(self.policy_path, policy)
        return self.public_server(name)

    def public_server(self, name):
        if not safe_identifier(name, SERVER_RE):
            raise ConfigError
        policy, secrets_doc = self.snapshot()
        server = (policy.get("servers") or {}).get(name)
        if not isinstance(server, dict):
            raise ConfigError
        secret = secrets_doc.get(name) if isinstance(secrets_doc.get(name), dict) else {}
        tools = []
        for tool in server.get("tools") or []:
            if isinstance(tool, dict) and safe_identifier(tool.get("name")):
                item = {
                    "name": tool["name"],
                    "description": tool.get("description") if isinstance(tool.get("description"), str) else "",
                }
                schema = tool.get("inputSchema")
                if not isinstance(schema, dict):
                    schema = tool.get("input_schema")
                if isinstance(schema, dict):
                    item["inputSchema"] = schema
                tools.append(item)
            elif isinstance(tool, str) and safe_identifier(tool):
                tools.append({"name": tool, "description": ""})
        tool_roles = {}
        raw_roles = server.get("tool_roles") if isinstance(server.get("tool_roles"), dict) else {}
        known_roles = {item["name"] for item in self.public_roles()}
        for tool_name, roles in raw_roles.items():
            if not safe_identifier(tool_name) or not isinstance(roles, list):
                continue
            tool_roles[tool_name] = [
                role for role in roles
                if safe_role_name(role) and role in known_roles
            ]
        known_tools = {item["name"] for item in tools}
        tool_limits = {}
        raw_limits = server.get("tool_limits") if isinstance(server.get("tool_limits"), dict) else {}
        for tool_name in known_tools:
            tool_limits[tool_name] = clean_tool_limit(raw_limits.get(tool_name))
        return {
            "name": name,
            "tools": tools,
            "tool_roles": tool_roles,
            "tool_limits": tool_limits,
            "default_qps": optional_positive_int(server.get("default_qps")),
            "discovery_qps": optional_positive_int(server.get("discovery_qps")),
            "discovered_at": server.get("discovered_at") if isinstance(server.get("discovered_at"), str) else "",
            "backend_credential_configured": bool(secret.get("backend")),
            "entry_credential_configured": bool(secret.get("entry")),
            "protection": clean_protection(server.get("protection")),
            "roles": sorted(known_roles),
        }

    def save_roles(self, roles):
        if not isinstance(roles, list):
            raise ConfigError
        cleaned = []
        seen = set()
        for item in roles:
            if not isinstance(item, dict):
                raise ConfigError
            name = item.get("name").strip() if isinstance(item.get("name"), str) else item.get("name")
            users = item.get("users")
            if not safe_role_name(name) or name in seen:
                raise ConfigError
            if not isinstance(users, list) or any(not safe_identifier(user) for user in users):
                raise ConfigError
            unique_users = []
            for user in users:
                if user not in unique_users:
                    unique_users.append(user)
            seen.add(name)
            cleaned.append({"name": name, "users": unique_users})
        with self.lock:
            policy = self._load_policy_unlocked()
            referenced = set()
            for server in (policy.get("servers") or {}).values():
                if not isinstance(server, dict):
                    continue
                for selected in (server.get("tool_roles") or {}).values():
                    if isinstance(selected, list):
                        referenced.update(role for role in selected if isinstance(role, str))
            missing = sorted(referenced - seen)
            if missing:
                raise ConfigError("role_in_use")
            catalog = {item["user_id"]: item for item in self._catalog_from_policy(policy)}
            for item in cleaned:
                for user_id in item["users"]:
                    catalog.setdefault(user_id, {"name": user_id, "user_id": user_id})
            policy["users"] = list(catalog.values())
            policy["roles"] = cleaned
            write_json(self.policy_path, policy)
        return self.public_roles()

    def save_server(self, name, update):
        if not safe_identifier(name, SERVER_RE) or not isinstance(update, dict):
            raise ConfigError
        with self.lock:
            policy = self._load_policy_unlocked()
            servers = policy.setdefault("servers", {})
            server = servers.get(name)
            if not isinstance(server, dict):
                server = {
                    "backend_url": "",
                    "tools": [],
                    "tool_roles": {},
                    "tool_limits": {},
                    "default_qps": None,
                    "discovery_qps": None,
                    "discovered_at": "",
                    "protection": {},
                }
            if "tool_roles" in update:
                raw = update["tool_roles"]
                if not isinstance(raw, dict):
                    raise ConfigError
                known_roles = {
                    item.get("name")
                    for item in policy.get("roles") or []
                    if isinstance(item, dict)
                }
                known_tools = {
                    tool["name"] if isinstance(tool, dict) else tool
                    for tool in server.get("tools") or []
                }
                cleaned = {}
                for tool_name, roles in raw.items():
                    if tool_name not in known_tools or not isinstance(roles, list):
                        raise ConfigError
                    selected = []
                    for role in roles:
                        if role not in known_roles or role in selected:
                            raise ConfigError
                        selected.append(role)
                    cleaned[tool_name] = selected
                server["tool_roles"] = cleaned
            known_tools = {
                tool["name"] if isinstance(tool, dict) else tool
                for tool in server.get("tools") or []
            }
            if "tool_limits" in update:
                server["tool_limits"] = clean_tool_limits(update.get("tool_limits"), known_tools)
            if "default_qps" in update:
                server["default_qps"] = optional_positive_int(update.get("default_qps"))
            if "discovery_qps" in update:
                server["discovery_qps"] = optional_positive_int(update.get("discovery_qps"))
            if "protection" in update:
                server["protection"] = clean_protection(update.get("protection"))
            servers[name] = server
            write_json(self.policy_path, policy)
        if "protection" in update:
            self.apply_protection()
            self.apply_front()
        return self.public_server(name)

    def save_credentials(self, name, update):
        if not safe_identifier(name, SERVER_RE) or not isinstance(update, dict):
            raise ConfigError
        self.ensure_server(name)
        with self.lock:
            secrets_doc = self._load_secrets_unlocked()
            entry = secrets_doc.get(name)
            if not isinstance(entry, dict):
                entry = {}
            for field in ("backend", "entry"):
                if field not in update:
                    continue
                value = update[field]
                if not isinstance(value, str) or not header_text(value, 4096):
                    raise ConfigError
                entry[field] = value
            secrets_doc[name] = entry
            write_json(self.secrets_path, secrets_doc)
        return self.public_server(name)

    def discover(self, name, timeout=TOOLS_TIMEOUT, backend_url=None):
        if not safe_identifier(name, SERVER_RE):
            raise ConfigError
        self.ensure_server(name, backend_url)
        policy, secrets_doc = self.snapshot()
        server = (policy.get("servers") or {}).get(name)
        secret = secrets_doc.get(name) if isinstance(secrets_doc.get(name), dict) else {}
        if not isinstance(server, dict):
            raise ConfigError
        backend_url = server.get("backend_url")
        token = secret.get("backend")
        if not isinstance(backend_url, str) or not isinstance(token, str) or not token:
            raise ConfigError
        parsed = urlsplit(backend_url)
        if parsed.scheme != "http" or not parsed.hostname or parsed.username:
            raise ConfigError
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
        connection = http.client.HTTPConnection(
            parsed.hostname,
            parsed.port or 80,
            timeout=timeout,
        )
        try:
            connection.request(
                "POST",
                parsed.path or "/mcp",
                body=body,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    "Authorization": "Bearer " + token,
                },
            )
            response = connection.getresponse()
            raw = response.read(MAX_TOOLS_RESPONSE + 1)
            if response.status != 200 or len(raw) > MAX_TOOLS_RESPONSE:
                raise OSError("tools unavailable")
            tools = parse_tools_payload(raw)
        finally:
            connection.close()
        with self.lock:
            policy = self._load_policy_unlocked()
            server = policy.setdefault("servers", {}).setdefault(name, {})
            previous = server.get("tool_roles") if isinstance(server.get("tool_roles"), dict) else {}
            names = {tool["name"] for tool in tools}
            server["tools"] = tools
            server["tool_roles"] = {
                tool_name: roles
                for tool_name, roles in previous.items()
                if tool_name in names
            }
            previous_limits = server.get("tool_limits") if isinstance(server.get("tool_limits"), dict) else {}
            server["tool_limits"] = {
                tool_name: clean_tool_limit(previous_limits.get(tool_name))
                for tool_name in names
            }
            server["discovered_at"] = utc_now()
            write_json(self.policy_path, policy)
        return self.public_server(name)

    def apply_protection(self):
        policy, _secrets = self.snapshot()
        servers = policy.get("servers") if isinstance(policy.get("servers"), dict) else {}
        protections = {}
        for name, cluster in DEFAULT_CLUSTERS.items():
            server = servers.get(name) if isinstance(servers.get(name), dict) else {}
            protections[name] = {
                "cluster": cluster,
                "protection": clean_protection(server.get("protection")),
            }
        self._write_runtime_values(protections)
        self._write_outlier_filter(protections)

    def _write_runtime_values(self, protections):
        paths = [path for path in (LIVE_CONFIGMAP,) if path.is_file()]
        if not paths and not MESH_FILE.is_file():
            return
        source = paths[0] if paths else None
        document = read_json(source, limit=1024 * 1024) if source else None
        mesh = None
        if document:
            raw_mesh = (document.get("data") or {}).get("mesh")
            if isinstance(raw_mesh, str):
                mesh = json.loads(raw_mesh)
        elif MESH_FILE.is_file():
            mesh = json.loads(MESH_FILE.read_text(encoding="utf-8"))
        if not isinstance(mesh, dict):
            raise ConfigError
        default_config = mesh.setdefault("defaultConfig", {})
        runtime_values = default_config.setdefault("runtimeValues", {})
        if not isinstance(runtime_values, dict):
            raise ConfigError
        for item in protections.values():
            cluster = item["cluster"]
            prefix = "circuit_breakers." + cluster + ".default."
            for key in list(runtime_values):
                if key.startswith(prefix):
                    runtime_values.pop(key, None)
            protection = item["protection"]
            mapping = {
                "max_connections": protection.get("max_connections"),
                "max_pending_requests": protection.get("max_pending_requests"),
                "max_requests": protection.get("max_requests"),
            }
            if any(mapping.values()):
                runtime_values[prefix + "max_retries"] = "0"
            for field, value in mapping.items():
                if value:
                    runtime_values[prefix + field] = str(value)
        encoded = json.dumps(mesh, separators=(",", ":"), ensure_ascii=False)
        if document:
            document.setdefault("data", {})["mesh"] = encoded
            for path in paths:
                write_json(path, document, mode=0o600)
        if MESH_FILE.is_file():
            try:
                atomic_write(MESH_FILE, encoded + "\n", 0o644)
            except OSError:
                # Higress also reloads mesh from higress-config; keep going if the
                # generated mesh file is owned by another process.
                pass

    def _write_outlier_filter(self, protections):
        paths = [path for path in (LIVE_PROTECTION,) if path.is_file()]
        if not paths:
            return
        document = read_json(paths[0], limit=1024 * 1024)
        patches = []
        existing = ((document.get("spec") or {}).get("configPatches") or [])
        for patch in existing:
            cluster = (((patch.get("match") or {}).get("cluster") or {}).get("name"))
            if cluster == FIXTURE_CLUSTER:
                patches.append(patch)
        for item in protections.values():
            protection = item["protection"]
            consecutive = protection.get("consecutive_5xx")
            if not consecutive:
                continue
            interval = protection.get("interval_seconds") or 1
            ejection = protection.get("ejection_seconds") or 5
            patches.append({
                "applyTo": "CLUSTER",
                "match": {
                    "context": "GATEWAY",
                    "cluster": {"name": item["cluster"]},
                },
                "patch": {
                    "operation": "MERGE",
                    "value": {
                        "common_lb_config": {
                            "healthy_panic_threshold": {"value": 0},
                        },
                        "outlier_detection": {
                            "consecutive_5xx": consecutive,
                            "interval": str(interval) + "s",
                            "base_ejection_time": str(ejection) + "s",
                            "max_ejection_time": str(ejection) + "s",
                            "max_ejection_percent": 100,
                            "enforcing_consecutive_5xx": 100,
                            "enforcing_success_rate": 0,
                        },
                    },
                },
            })
        document.setdefault("spec", {})["configPatches"] = patches
        for path in paths:
            write_json(path, document, mode=0o600)

    def apply_front(self):
        policy, _secrets = self.snapshot()
        servers = policy.get("servers") if isinstance(policy.get("servers"), dict) else {}
        for path in (LIVE_BRIDGE, STATE_BRIDGE):
            self._ensure_front_registry(path)
        for directory in (LIVE_INGRESS_DIR, STATE_INGRESS_DIR):
            if not directory.is_dir():
                continue
            for name in DEFAULT_SERVERS:
                path = directory / ("mcp-server-%s.internal.yaml" % name)
                if not path.is_file():
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                    timeout = clean_protection((servers.get(name) or {}).get("protection")).get("route_timeout_seconds")
                    updated = rewrite_ingress_front(text, name, timeout)
                    if updated != text:
                        atomic_write(path, updated, mode=0o644)
                except OSError:
                    continue

    def _ensure_front_registry(self, path):
        if not path.is_file():
            return
        try:
            bridge = read_json(path, limit=1024 * 1024)
            registries = ((bridge.get("spec") or {}).get("registries")
                          if isinstance(bridge.get("spec"), dict) else None)
            if not isinstance(registries, list):
                return
            names = {item.get("name") for item in registries if isinstance(item, dict)}
            if FRONT_REGISTRY["name"] in names:
                return
            registries.append(dict(FRONT_REGISTRY))
            write_json(path, bridge, mode=0o644)
        except OSError:
            return

    def allow_rate(self, key, qps):
        if not qps:
            return True
        now = time.time()
        with self.lock:
            window = [stamp for stamp in self.hits.get(key, []) if now - stamp < 1]
            if len(window) >= qps:
                self.hits[key] = window
                return False
            window.append(now)
            self.hits[key] = window
            return True

    def acquire_tool(self, server_name, tool, limit):
        if not limit:
            return True
        key = (server_name, tool)
        with self.lock:
            current = self.tool_inflight.get(key, 0)
            if current >= limit:
                return False
            self.tool_inflight[key] = current + 1
            return True

    def release_tool(self, server_name, tool, limit):
        if not limit:
            return
        key = (server_name, tool)
        with self.lock:
            current = self.tool_inflight.get(key, 0)
            self.tool_inflight[key] = current - 1 if current > 0 else 0

    def backend_available(self, server_name, protection):
        now = time.time()
        with self.lock:
            until = self.backend_ejected_until.get(server_name, 0)
            if until and now < until:
                return False
            limit = protection.get("max_requests") or protection.get("max_connections")
            if limit and self.backend_inflight.get(server_name, 0) >= limit:
                return False
            return True

    def acquire_backend(self, server_name, protection):
        if not self.backend_available(server_name, protection):
            return False
        with self.lock:
            self.backend_inflight[server_name] = self.backend_inflight.get(server_name, 0) + 1
            return True

    def release_backend(self, server_name, status, protection):
        consecutive = protection.get("consecutive_5xx")
        with self.lock:
            current = self.backend_inflight.get(server_name, 0)
            self.backend_inflight[server_name] = current - 1 if current > 0 else 0
            if not consecutive:
                self.backend_failures[server_name] = 0
                return
            if isinstance(status, int) and status >= 500:
                failures = self.backend_failures.get(server_name, 0) + 1
                self.backend_failures[server_name] = failures
                if failures >= consecutive:
                    ejection = protection.get("ejection_seconds") or 5
                    self.backend_ejected_until[server_name] = time.time() + ejection
                    self.backend_failures[server_name] = 0
            else:
                self.backend_failures[server_name] = 0

    def saved_tools_payload(self, name, request_id):
        server = self.public_server(name)
        if not server["tools"]:
            try:
                server = self.discover(name)
            except Exception:
                pass
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "tools": [
                    {
                        key: tool[key]
                        for key in ("name", "description", "inputSchema")
                        if key in tool
                    }
                    for tool in server.get("tools") or []
                ]
            },
        }

    def append_audit(self, record):
        line = json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n"
        with self.lock:
            fd = os.open(str(self.audit_log), os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)


def rewrite_ingress_front(text, name, timeout):
    replacements = {
        "higress.io/destination:": "mcp-callee-front.static:80",
        "higress.io/rewrite-path:": "/mcp/" + name,
        "higress.io/mcp-server-path-rewrite-prefix:": "/mcp/" + name,
    }
    lines = []
    seen_timeout = False
    for line in text.splitlines():
        stripped = line.lstrip()
        replaced = False
        for prefix, value in replacements.items():
            if stripped.startswith(prefix):
                indent = line[:len(line) - len(stripped)]
                lines.append("%s%s %s" % (indent, prefix, value))
                replaced = True
                break
        if replaced:
            continue
        if stripped.startswith("higress.io/timeout:"):
            seen_timeout = True
            if timeout:
                indent = line[:len(line) - len(stripped)]
                lines.append('%shigress.io/timeout: "%s"' % (indent, timeout))
            continue
        lines.append(line)
    if timeout and not seen_timeout:
        inserted = []
        added = False
        for line in lines:
            inserted.append(line)
            if not added and line.lstrip().startswith("higress.io/destination:"):
                indent = line[:len(line) - len(line.lstrip())]
                inserted.append('%shigress.io/timeout: "%s"' % (indent, timeout))
                added = True
        lines = inserted
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def user_roles(policy, user_id):
    names = []
    for item in policy.get("roles") or []:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        users = item.get("users")
        if safe_role_name(name) and isinstance(users, list) and user_id in users:
            names.append(name)
    return names


def decide(store, server_name, headers, body):
    policy, secrets_doc = store.snapshot()
    server = (policy.get("servers") or {}).get(server_name)
    secret = secrets_doc.get(server_name) if isinstance(secrets_doc.get(server_name), dict) else {}
    if not isinstance(server, dict):
        return 503, "server_unconfigured", {}, {}
    method = body.get("method") if isinstance(body, dict) else None
    tool = None
    user_id = None
    reason = "authorized"
    status = 200
    headers_out = {
        "x-mcp-server": server_name,
        "x-mvp-principal-type": "unknown",
    }

    if method in DISCOVERY_METHODS or method == "tools/list":
        token = bearer_token(headers)
        matched = tokens_match(token, secret.get("entry"))
        headers_out["x-mvp-principal-type"] = "platform"
        headers_out["x-mvp-user"] = "platform"
        headers_out["x-mcp-user"] = "platform"
        if method in DISCOVERY_METHODS:
            backend = secret.get("backend")
            if isinstance(backend, str) and backend:
                headers_out["Authorization"] = "Bearer " + backend
        headers_out["x-mcp-entry-match"] = "matched" if matched else "mismatch"
        if method == "tools/list":
            discovery_qps = optional_positive_int(server.get("discovery_qps"))
            if discovery_qps and not store.allow_rate("discovery:" + server_name, discovery_qps):
                status, reason = 429, "rate_limited"
        if not matched and status == 200:
            reason = "discovery_credential_mismatch"
    elif method == "tools/call":
        params = body.get("params") if isinstance(body.get("params"), dict) else {}
        tool = params.get("name") if isinstance(params.get("name"), str) else None
        user_id = read_user_id(body)
        known_tools = {
            item["name"] if isinstance(item, dict) else item
            for item in server.get("tools") or []
        }
        selected = []
        if isinstance(tool, str):
            raw_selected = (server.get("tool_roles") or {}).get(tool) or []
            if isinstance(raw_selected, list):
                selected = [role for role in raw_selected if isinstance(role, str)]
        headers_out["x-mcp-tool"] = tool or ""
        headers_out["x-mvp-tool"] = tool or ""
        if user_id:
            headers_out["x-mcp-user"] = user_id
            headers_out["x-mvp-user"] = user_id
            headers_out["x-mvp-principal-type"] = "employee"
        if not isinstance(tool, str) or tool not in known_tools:
            status, reason = 403, "unknown_tool"
        elif selected:
            if not user_id:
                status, reason = 403, "missing_user_id"
            else:
                granted = set(user_roles(policy, user_id))
                if granted.isdisjoint(selected):
                    status, reason = 403, "tool_denied"
        if status == 200 and isinstance(tool, str):
            limits = tool_limit_for(server, tool, user_id)
            limit_user = user_id or "anonymous"
            if limits["qps"] and not store.allow_rate(
                "%s:%s:%s" % (limit_user, server_name, tool), limits["qps"]
            ):
                status, reason = 429, "rate_limited"
    else:
        status, reason = 403, "method_denied"

    audit = {
        "method": method if isinstance(method, str) else "unknown",
        "tool": tool if isinstance(tool, str) else "",
        "user_id": user_id or "",
        "decision": "allow" if status == 200 else "deny",
        "reason": reason,
    }
    return status, reason, headers_out, audit


def audit_decision(status, reason, audit):
    return {
        "method": audit.get("method") or "unknown",
        "tool": audit.get("tool") or "",
        "user_id": audit.get("user_id") or "",
        "decision": "allow" if status == 200 else "deny",
        "reason": reason,
    }


def console_forward_headers(headers):
    return {
        key: headers[key]
        for key in ("Cookie", "Authorization")
        if headers.get(key)
    }


def read_console_json(url, headers, timeout=AUTH_TIMEOUT):
    parsed = urlsplit(url)
    connection = http.client.HTTPConnection(
        parsed.hostname or "127.0.0.1",
        parsed.port or 80,
        timeout=timeout,
    )
    try:
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        connection.request("GET", path, headers=console_forward_headers(headers))
        response = connection.getresponse()
        raw = response.read()
        if response.status in (401, 403):
            raise AuthRejected
        if response.status != 200:
            raise AuthUnavailable
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict) or payload.get("success") is not True:
            raise ConfigError
        return payload.get("data")
    except (OSError, http.client.HTTPException, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise AuthUnavailable from error
    finally:
        connection.close()


def read_mcp_server(name, headers, console_url=CONSOLE_MCP_SERVER, timeout=AUTH_TIMEOUT):
    if not safe_identifier(name, SERVER_RE):
        raise ConfigError
    parsed = urlsplit(console_url)
    path = (parsed.path or "/v1/mcpServer/").rstrip("/") + "/" + name
    data = read_console_json(
        parsed._replace(path=path, query="").geturl(),
        headers,
        timeout,
    )
    if not isinstance(data, dict):
        raise ConfigError
    return data


def read_mcp_server_type(name, headers, console_url=CONSOLE_MCP_SERVER, timeout=AUTH_TIMEOUT):
    data = read_mcp_server(name, headers, console_url, timeout)
    server_type = data.get("type")
    if not isinstance(server_type, str) or not server_type:
        raise ConfigError
    return server_type


def paginated_items(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        return data.get("data")
    return []


def find_service_source(backend_name, sources):
    lowered = backend_name.lower() if isinstance(backend_name, str) else ""
    suffix = None
    if lowered.endswith(".dns"):
        suffix = "dns"
    elif lowered.endswith(".static"):
        suffix = "static"
    if suffix:
        derived = backend_name[: -(len(suffix) + 1)]
        for source in sources:
            if (
                isinstance(source, dict)
                and source.get("name") == derived
                and str(source.get("type") or "").lower() == suffix
            ):
                return source
    for source in sources:
        if isinstance(source, dict) and source.get("name") == backend_name:
            return source
    return None


def is_front_backend(url):
    if not isinstance(url, str) or not url:
        return False
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    port = parsed.port or (80 if parsed.scheme == "http" else None)
    if host in {"127.0.0.1", "localhost"} and port == PROXY_PORT:
        return True
    return "mcp-callee-front" in url.lower()


def backend_http_url(source, path):
    if not isinstance(source, dict):
        raise ConfigError
    domain = source.get("domain")
    if not isinstance(domain, str) or not domain or "/" in domain or "@" in domain:
        raise ConfigError
    port = source.get("port")
    if ":" in domain:
        hostport = domain
    else:
        if not isinstance(port, int) or port < 1 or port > 65535:
            port = 80
        hostport = domain + ":" + str(port)
    if not isinstance(path, str) or not path:
        path = "/mcp"
    if not path.startswith("/"):
        path = "/" + path
    return "http://" + hostport + path


def resolve_backend_url(name, headers, console_url=CONSOLE_MCP_SERVER,
                        sources_url=CONSOLE_SERVICE_SOURCES, timeout=AUTH_TIMEOUT):
    detail = read_mcp_server(name, headers, console_url, timeout)
    if detail.get("type") != "DIRECT_ROUTE":
        raise ConfigError
    services = detail.get("services") if isinstance(detail.get("services"), list) else []
    if not services:
        raise ConfigError
    relation = services[0]
    backend_name = relation if isinstance(relation, str) else (
        relation.get("name") if isinstance(relation, dict) else None
    )
    if not isinstance(backend_name, str) or not backend_name:
        raise ConfigError
    sources = paginated_items(read_console_json(sources_url, headers, timeout))
    source = find_service_source(backend_name, sources)
    route = detail.get("directRouteConfig") if isinstance(detail.get("directRouteConfig"), dict) else {}
    backend_url = backend_http_url(source, route.get("path") or "/mcp")
    if is_front_backend(backend_url) or "mcp-callee-front" in backend_name.lower():
        fallback = DEFAULT_SERVERS.get(name)
        if fallback:
            return fallback
        raise ConfigError
    return backend_url


def verify_console_identity(headers, identity_url=USER_INFO_IDENTITY, timeout=AUTH_TIMEOUT):
    parsed = urlsplit(identity_url)
    connection = http.client.HTTPConnection(
        parsed.hostname or "127.0.0.1",
        parsed.port or 80,
        timeout=timeout,
    )
    try:
        forwarded = {
            key: headers[key]
            for key in ("Cookie", "Authorization")
            if headers.get(key)
        }
        connection.request("GET", parsed.path or "/identity", headers=forwarded)
        response = connection.getresponse()
        response.read()
        if response.status in (401, 403):
            raise AuthRejected
        if response.status != 200:
            raise AuthUnavailable
        actor = response.getheader("X-Audit-Actor") or ""
        if not safe_identifier(actor):
            raise AuthRejected
        return actor
    except (OSError, http.client.HTTPException) as error:
        raise AuthUnavailable from error
    finally:
        connection.close()


class AdminHandler(BaseHTTPRequestHandler):
    server_version = "MCPCalleeAdmin"
    sys_version = ""

    def log_message(self, fmt, *args):
        return

    def send_json(self, status, value):
        body = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def read_json_body(self, limit=MAX_BODY):
        length = int(self.headers.get("Content-Length") or 0)
        if length < 0 or length > limit:
            raise ConfigError
        raw = self.rfile.read(length) if length else b"{}"
        value = json.loads(raw.decode("utf-8") or "{}")
        if not isinstance(value, dict):
            raise ConfigError
        return value

    def authenticate(self):
        try:
            return verify_console_identity(
                self.headers,
                getattr(self.server, "identity_url", USER_INFO_IDENTITY),
            )
        except AuthRejected:
            self.send_json(401, {"error": "unauthorized"})
        except AuthUnavailable:
            self.send_json(503, {"error": "identity_unavailable"})
        return None

    def prepare_server(self, name, resolve=False):
        store = self.server.store
        store.ensure_server(name)
        if not resolve:
            return
        try:
            backend_url = resolve_backend_url(
                name,
                self.headers,
                getattr(self.server, "mcp_server_url", CONSOLE_MCP_SERVER),
                getattr(self.server, "service_sources_url", CONSOLE_SERVICE_SOURCES),
            )
            store.ensure_server(name, backend_url)
        except (AuthRejected, AuthUnavailable, ConfigError):
            return

    def require_direct_route(self, name):
        try:
            server_type = read_mcp_server_type(
                name,
                self.headers,
                getattr(self.server, "mcp_server_url", CONSOLE_MCP_SERVER),
            )
        except AuthRejected:
            self.send_json(401, {"error": "unauthorized"})
            return False
        except AuthUnavailable:
            self.send_json(503, {"error": "mcp_type_unavailable"})
            return False
        except ConfigError:
            self.send_json(400, {"error": "invalid_request"})
            return False
        if server_type != "DIRECT_ROUTE":
            self.send_json(400, {"error": "backend_discovery_unsupported"})
            return False
        return True

    def do_GET(self):
        parsed = urlsplit(self.path)
        actor = self.authenticate()
        if actor is None:
            return
        store = self.server.store
        try:
            if parsed.path == "/roles":
                return self.send_json(200, {"roles": store.public_roles()})
            if parsed.path == "/users":
                return self.send_json(200, {"users": store.public_users()})
            if parsed.path == "/tools":
                names = parse_qs(parsed.query).get("name", [])
                name = names[0].strip() if len(names) == 1 else ""
                if not self.require_direct_route(name):
                    return
                self.prepare_server(name, resolve=True)
                server = store.public_server(name)
                if not server["tools"]:
                    server = store.discover(name)
                return self.send_json(200, {"name": name, "tools": server["tools"]})
            if parsed.path.startswith("/servers/"):
                name = parsed.path.split("/", 2)[2]
                self.prepare_server(name, resolve=True)
                return self.send_json(200, store.public_server(name))
        except ConfigError:
            return self.send_json(400, {"error": "invalid_request"})
        except (OSError, http.client.HTTPException, ValueError, UnicodeDecodeError, json.JSONDecodeError):
            return self.send_json(503, {"error": "tools_unavailable"})
        return self.send_json(404, {"error": "not_found"})

    def do_PUT(self):
        parsed = urlsplit(self.path)
        actor = self.authenticate()
        if actor is None:
            return
        store = self.server.store
        try:
            payload = self.read_json_body()
            if parsed.path == "/roles":
                return self.send_json(200, {"roles": store.save_roles(payload.get("roles"))})
            if parsed.path == "/users":
                return self.send_json(200, {"users": store.save_users(payload.get("users"))})
            if parsed.path.startswith("/servers/") and parsed.path.endswith("/credentials"):
                name = parsed.path.split("/")[2]
                if "backend" in payload and not self.require_direct_route(name):
                    return
                self.prepare_server(name, resolve=True)
                return self.send_json(200, store.save_credentials(name, payload))
            if parsed.path.startswith("/servers/"):
                name = parsed.path.split("/", 2)[2]
                self.prepare_server(name, resolve=True)
                return self.send_json(200, store.save_server(name, payload))
        except ConfigError as error:
            reason = str(error) if str(error) in {"role_in_use", "invalid_import", "unsupported_import", "empty_import"} else "invalid_request"
            return self.send_json(409 if reason == "role_in_use" else 400, {"error": reason})
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return self.send_json(503, {"error": "protection_unavailable"})
        return self.send_json(404, {"error": "not_found"})

    def do_POST(self):
        parsed = urlsplit(self.path)
        actor = self.authenticate()
        if actor is None:
            return
        store = self.server.store
        try:
            if parsed.path == "/users/import":
                payload = self.read_json_body(MAX_IMPORT_BODY)
                return self.send_json(200, store.import_users(payload.get("filename"), payload.get("content_base64")))
            if parsed.path.startswith("/servers/") and parsed.path.endswith("/discover"):
                name = parsed.path.split("/")[2]
                if not self.require_direct_route(name):
                    return
                self.prepare_server(name, resolve=True)
                return self.send_json(200, store.discover(name))
        except ConfigError as error:
            reason = str(error) if str(error) in {"invalid_import", "unsupported_import", "empty_import"} else "invalid_request"
            return self.send_json(400, {"error": reason})
        except (OSError, http.client.HTTPException, ValueError, UnicodeDecodeError, json.JSONDecodeError):
            return self.send_json(503, {"error": "tools_unavailable"})
        return self.send_json(404, {"error": "not_found"})


class AuthHandler(BaseHTTPRequestHandler):
    server_version = "MCPCalleeAuth"
    sys_version = ""

    def log_message(self, fmt, *args):
        return

    def send_auth(self, status, reason, headers=None):
        body = json.dumps(
            {"ok": True} if status == 200 else {"error": reason},
            separators=(",", ":"),
        ).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for name, value in (headers or {}).items():
            if value:
                self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_GET(self):
        if urlsplit(self.path).path == "/healthz":
            return self.send_auth(200, "ok")
        return self.send_auth(404, "not_found")

    def do_POST(self):
        started = time.perf_counter()
        parsed = urlsplit(self.path)
        parts = parsed.path.strip("/").split("/")
        if len(parts) != 2 or parts[0] != "authorize" or not safe_identifier(parts[1], SERVER_RE):
            return self.send_auth(404, "not_found")
        server_name = parts[1]
        request_id = request_id_from(self.headers)
        try:
            length = int(self.headers.get("Content-Length") or -1)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self.server.store.append_audit({
                "time": utc_now(),
                "request_id": request_id,
                "service": server_name,
                "method": "unknown",
                "tool": "",
                "user_id": "",
                "decision": "deny",
                "reason": "invalid_request",
                "status": 400,
            })
            return self.send_auth(400, "invalid_request", {"X-Request-ID": request_id})
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return self.send_auth(400, "invalid_request", {"X-Request-ID": request_id})
        status, reason, headers_out, audit = decide(
            self.server.store, server_name, self.headers, body
        )
        headers_out["X-Request-ID"] = request_id
        self.server.store.append_audit({
            "time": utc_now(),
            "request_id": request_id,
            "service": server_name,
            "method": audit.get("method") or "unknown",
            "tool": audit.get("tool") or "",
            "user_id": audit.get("user_id") or "",
            "decision": audit.get("decision") or ("allow" if status == 200 else "deny"),
            "reason": reason,
            "status": status,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
        })
        return self.send_auth(status, reason, headers_out)


class ProxyHandler(BaseHTTPRequestHandler):
    server_version = "MCPCalleeFront"
    sys_version = ""

    def log_message(self, fmt, *args):
        return

    def server_name_from_path(self):
        parts = urlsplit(self.path).path.strip("/").split("/")
        if len(parts) >= 2 and parts[0] == "mcp" and safe_identifier(parts[1], SERVER_RE):
            return parts[1]
        return None

    def send_raw(self, status, body, content_type="application/json; charset=utf-8", extra=None):
        payload = body if isinstance(body, bytes) else json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        for name, value in (extra or {}).items():
            if value:
                self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)
        self.close_connection = True

    def read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length < 0 or length > MAX_BODY:
            raise ConfigError
        return self.rfile.read(length) if length else b""

    def forward(self, server_name, body, timeout, authorization=None):
        policy, secrets_doc = self.server.store.snapshot()
        server = (policy.get("servers") or {}).get(server_name) or {}
        backend_url = server.get("backend_url")
        parsed = urlsplit(backend_url if isinstance(backend_url, str) else "")
        if parsed.scheme != "http" or not parsed.hostname or parsed.username:
            raise ConfigError
        headers = {
            "Content-Type": self.headers.get("Content-Type") or "application/json",
            "Accept": self.headers.get("Accept") or "application/json, text/event-stream",
        }
        if authorization:
            headers["Authorization"] = authorization
        elif self.headers.get("Authorization"):
            headers["Authorization"] = self.headers.get("Authorization")
        for name in ("Mcp-Session-Id", "MCP-Protocol-Version", "Last-Event-ID"):
            if self.headers.get(name):
                headers[name] = self.headers.get(name)
        connection = http.client.HTTPConnection(parsed.hostname, parsed.port or 80, timeout=timeout)
        try:
            connection.request(self.command, parsed.path or "/mcp", body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read(MAX_FORWARD + 1)
            if len(raw) > MAX_FORWARD:
                raise OSError("response too large")
            return response.status, response.getheader("Content-Type") or "application/json", raw
        finally:
            connection.close()

    def handle_mcp(self):
        started = time.perf_counter()
        server_name = self.server_name_from_path()
        request_id = request_id_from(self.headers)
        if not server_name:
            return self.send_raw(404, {"error": "not_found"})
        try:
            raw = self.read_body()
        except (ConfigError, ValueError):
            return self.send_raw(400, {"error": "invalid_request"})
        body = {}
        if raw:
            try:
                parsed_body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return self.send_raw(400, {"error": "invalid_request"})
            if isinstance(parsed_body, dict):
                body = parsed_body
        store = self.server.store
        if self.command == "GET" and not body:
            status, reason, headers_out, audit = 200, "authorized", {}, {
                "method": "GET", "tool": "", "user_id": "",
            }
        else:
            status, reason, headers_out, audit = decide(store, server_name, self.headers, body)
        method = body.get("method") if isinstance(body.get("method"), str) else self.command
        tool = audit.get("tool") or ""
        user_id = audit.get("user_id") or ""
        policy, secrets_doc = store.snapshot()
        server = (policy.get("servers") or {}).get(server_name) if isinstance(policy.get("servers"), dict) else {}
        protection = clean_protection(server.get("protection") if isinstance(server, dict) else {})
        limits = tool_limit_for(server if isinstance(server, dict) else {}, tool, user_id) if tool else {
            "qps": None, "max_concurrent": None, "timeout_seconds": protection.get("route_timeout_seconds")
        }
        timeout = limits.get("timeout_seconds") or DEFAULT_FORWARD_TIMEOUT
        acquired_tool = False
        acquired_backend = False
        backend_status = None
        try:
            if status == 200 and method == "tools/call":
                if not store.acquire_tool(server_name, tool, limits.get("max_concurrent")):
                    status, reason = 429, "concurrency_limited"
                else:
                    acquired_tool = bool(limits.get("max_concurrent"))
                if status == 200 and not store.acquire_backend(server_name, protection):
                    status, reason = 503, "backend_unavailable"
                elif status == 200:
                    acquired_backend = True
            if status != 200:
                store.append_audit({
                    "time": utc_now(),
                    "request_id": request_id,
                    "service": server_name,
                    "method": method or "unknown",
                    "tool": tool,
                    "user_id": user_id,
                    "decision": "deny",
                    "reason": reason,
                    "status": status,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
                })
                return self.send_raw(status, {"error": reason}, extra={"X-Request-ID": request_id})
            matched = headers_out.get("x-mcp-entry-match") == "matched"
            if method == "tools/list" and matched:
                payload = store.saved_tools_payload(server_name, body.get("id"))
                store.append_audit({
                    "time": utc_now(),
                    "request_id": request_id,
                    "service": server_name,
                    "method": method,
                    "tool": "",
                    "user_id": "",
                    "decision": "allow",
                    "reason": reason,
                    "status": 200,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
                })
                return self.send_raw(200, payload, extra={"X-Request-ID": request_id})
            secret = secrets_doc.get(server_name) if isinstance(secrets_doc.get(server_name), dict) else {}
            authorization = None
            if method in DISCOVERY_METHODS and secret.get("backend"):
                authorization = "Bearer " + secret.get("backend")
            backend_status, content_type, response_body = self.forward(
                server_name, raw, timeout, authorization=authorization
            )
            store.append_audit({
                "time": utc_now(),
                "request_id": request_id,
                "service": server_name,
                "method": method or "unknown",
                "tool": tool,
                "user_id": user_id,
                "decision": "allow" if backend_status < 500 else "deny",
                "reason": reason if backend_status < 500 else "backend_unavailable",
                "status": backend_status,
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
            })
            return self.send_raw(backend_status, response_body, content_type, extra={"X-Request-ID": request_id})
        except ConfigError:
            return self.send_raw(503, {"error": "server_unconfigured"}, extra={"X-Request-ID": request_id})
        except (OSError, http.client.HTTPException):
            backend_status = 503
            store.append_audit({
                "time": utc_now(),
                "request_id": request_id,
                "service": server_name,
                "method": method or "unknown",
                "tool": tool,
                "user_id": user_id,
                "decision": "deny",
                "reason": "backend_unavailable",
                "status": 503,
            })
            return self.send_raw(503, {"error": "backend_unavailable"}, extra={"X-Request-ID": request_id})
        finally:
            if acquired_tool:
                store.release_tool(server_name, tool, limits.get("max_concurrent"))
            if acquired_backend:
                store.release_backend(server_name, backend_status, protection)

    def do_GET(self):
        if urlsplit(self.path).path == "/healthz":
            return self.send_raw(200, {"ok": True})
        return self.handle_mcp()

    def do_POST(self):
        return self.handle_mcp()

    def do_DELETE(self):
        return self.handle_mcp()


def make_admin_server(store, port=ADMIN_PORT, identity_url=USER_INFO_IDENTITY, mcp_server_url=CONSOLE_MCP_SERVER,
                      service_sources_url=CONSOLE_SERVICE_SOURCES):
    httpd = ThreadingHTTPServer((LISTEN_HOST, port), AdminHandler)
    httpd.daemon_threads = True
    httpd.store = store
    httpd.identity_url = identity_url
    httpd.mcp_server_url = mcp_server_url
    httpd.service_sources_url = service_sources_url
    return httpd


def make_auth_server(store, port=AUTH_PORT):
    httpd = ThreadingHTTPServer((LISTEN_HOST, port), AuthHandler)
    httpd.daemon_threads = True
    httpd.store = store
    return httpd


def make_proxy_server(store, port=PROXY_PORT):
    httpd = ThreadingHTTPServer((LISTEN_HOST, port), ProxyHandler)
    httpd.daemon_threads = True
    httpd.store = store
    return httpd


def main():
    store = GovernanceStore()
    for name in DEFAULT_SERVERS:
        try:
            store.discover(name)
        except Exception:
            pass
    try:
        store.apply_protection()
    except Exception:
        pass
    try:
        store.apply_front()
    except Exception:
        pass

    def keep_front():
        while True:
            time.sleep(20)
            try:
                store.apply_front()
            except Exception:
                pass

    threading.Thread(target=keep_front, daemon=True).start()
    admin = make_admin_server(store)
    auth = make_auth_server(store)
    proxy = make_proxy_server(store)
    thread = threading.Thread(target=admin.serve_forever, daemon=True)
    thread.start()
    proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    proxy_thread.start()
    try:
        auth.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        auth.server_close()
        proxy.shutdown()
        proxy.server_close()
        admin.shutdown()
        admin.server_close()


if __name__ == "__main__":
    main()
