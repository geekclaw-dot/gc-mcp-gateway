#!/usr/bin/env python3
"""Exercise traffic protection in an isolated Compose demo."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

loader = importlib.machinery.SourceFileLoader(
    "mcpctl", str(Path(__file__).resolve().parents[1] / "mcpctl")
)
ctl = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(ctl)

FIXTURE = "http://fixtures.mcp.test:8080/api/materials"
CLUSTER = "cluster.outbound|8080||mvp-fixtures.dns."


def require(condition, message):
    if not condition:
        raise ctl.PackageError(message)


def query(config, token):
    return ctl.mcp_request(ctl.gateway_url(config), token, "tools/call", {
        "name": "get_materials", "arguments": {"case_id": "demo-001"},
    })


def wait_until(predicate, seconds, message):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.3)
    raise ctl.PackageError(message)


def verify(config, state, context):
    require(config == ctl.load_json(state / "config.json"), "config differs from running state")
    require(
        config["keycloak"]["enabled"]
        and config["bind_address"] == "127.0.0.1"
        and config.get("keycloak_bind_address", "127.0.0.1") == "127.0.0.1"
        and urlsplit(config["keycloak_public_url"]).hostname == "127.0.0.1",
        "governance verification requires an isolated loopback Compose demo",
    )
    compose = ctl.compose_base(config, state, context)
    for service, port, local_port in (
        ("gateway", 8080, config["gateway"]["port"]),
        ("keycloak", 8080, ctl.keycloak_public_port(config)),
    ):
        published = subprocess.check_output(compose + ["port", service, str(port)], text=True)
        require(published.strip() == "127.0.0.1:%d" % local_port, "demo port mapping differs from config")

    def admin(path):
        return subprocess.check_output(
            compose + ["exec", "-T", "gateway", "curl", "-fsS", "http://127.0.0.1:15000/" + path],
            text=True,
        )

    def metric(name):
        key = CLUSTER + name + ":"
        rows = [line for line in admin("stats?filter=" + name).splitlines() if line.startswith(key)]
        require(len(rows) == 1, "expected one fixture metric for " + name)
        return int(rows[0].split()[-1])

    def backend_hits():
        return ctl.fixture_business_count(config, state, context=context)

    reviewer = ctl.demo_token(config, state)
    approver = ctl.demo_token(config, state, "approver")
    ctl.validate_tool_result(query(config, approver)[1], ("mat-001",))
    rate_start = backend_hits()
    # Exercise the rate limit alone. Concurrent calls can also trip the circuit breaker.
    statuses = Counter()
    for _ in range(40):
        status, result = query(config, reviewer)
        statuses[status] += 1
        if status == 200:
            ctl.validate_tool_result(result, ("mat-001",))
    require(set(statuses) == {200, 429}, "expected successful and rate-limited calls: %s" % dict(statuses))
    delivered = backend_hits() - rate_start
    require(delivered == statuses[200],
            "fixture received %d calls for %d successful reads" % (delivered, statuses[200]))

    name = config["project"] + "-mcp-server.yaml"
    canonical = state / "gateway" / "wasmplugins" / name
    container_path = "gateway:/data/wasmplugins/" + name
    with tempfile.TemporaryDirectory() as temporary:
        original = Path(temporary) / name
        subprocess.run(compose + ["cp", container_path, str(original)], check=True)
        require(original.read_bytes() == canonical.read_bytes(), "live tool mapping differs from rendered demo")
        contents = original.read_text(encoding="utf-8")
        quoted_url = json.dumps(FIXTURE)
        require(contents.count(quoted_url) == 1, "unexpected fixture tool mapping")
        modified = original.with_name("fault-" + name)

        def change(suffix):
            source = original
            if suffix:
                modified.write_text(contents.replace(quoted_url, json.dumps(FIXTURE + suffix)), encoding="utf-8")
                source = modified
            subprocess.run(compose + ["cp", str(source), container_path], check=True, stdout=subprocess.DEVNULL)
            def applied():
                active = admin("config_dump")
                return FIXTURE in active and all(
                    (FIXTURE + value in active) == (value == suffix)
                    for value in ("?fault=500", "?delay_ms=800")
                )

            wait_until(applied, 20, "fixture fault configuration did not converge")

        def tool_error(expected):
            status, result = query(config, approver)
            return status == 200 and result.get("isError") is True and expected in json.dumps(result)

        try:
            change("?delay_ms=800")
            before = metric("upstream_rq_pending_overflow")
            with ThreadPoolExecutor(max_workers=6) as pool:
                calls = list(pool.map(lambda _: query(config, approver), range(6)))
            overflow = metric("upstream_rq_pending_overflow") - before
            require(
                overflow > 0 and any(status == 200 and result.get("isError") is True for status, result in calls),
                "concurrency test did not observe an overflow rejection",
            )
            change("?fault=500")
            before = backend_hits()
            require(tool_error("500") and tool_error("500"), "expected two fixture HTTP 500 results")
            wait_until(lambda: metric("outlier_detection.ejections_active") == 1, 3, "fixture was not ejected")
            require(tool_error("503") and backend_hits() == before + 2, "ejected request reached the fixture")
        finally:
            change("")

        wait_until(lambda: metric("outlier_detection.ejections_active") == 0, 12, "fixture did not recover")
        ctl.validate_tool_result(query(config, approver)[1], ("mat-001",))
    return {"status": "PASS", "rate_limit_http": dict(statuses), "concurrent_calls": 6,
            "overflow_delta": overflow, "fault_backend_hits": 2, "gateway_recovered": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--context", required=True)
    parser.add_argument("--isolated-demo", required=True, action="store_true",
                        help="confirm the Compose demo can receive synthetic traffic and temporary faults")
    args = parser.parse_args()

    def terminate(_signal, _frame):
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, terminate)
    try:
        print(json.dumps(verify(ctl.load_config(args.config), args.state_dir.resolve(), args.context)))
    except (ctl.PackageError, OSError, ValueError, subprocess.CalledProcessError) as error:
        print("GOVERNANCE FAIL: %s" % error, file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)
