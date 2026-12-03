import ast
import importlib.machinery
import importlib.util
import json
import io
import os
import stat
import subprocess
import sys
import tempfile
import tarfile
import unittest
from pathlib import Path
from unittest import mock


PACKAGE = Path(__file__).resolve().parents[1]
MCPCTL = PACKAGE / "mcpctl"
DEMO_CONFIG = PACKAGE / "config" / "demo-keycloak.json"


def run_cli(config, state, *arguments, expected=0):
    command = [
        sys.executable,
        str(MCPCTL),
        "--config",
        str(config),
        "--state-dir",
        str(state),
    ] + list(arguments)
    result = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
    )
    if result.returncode != expected:
        raise AssertionError(
            "command returned %d, expected %d: %s"
            % (result.returncode, expected, result.stderr.strip())
        )
    return result


def load_mcpctl():
    loader = importlib.machinery.SourceFileLoader("mcpctl_test", str(MCPCTL))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def logical_gateway_documents(kubernetes, configmap_name):
    configmap = [
        item
        for item in kubernetes["items"]
        if item.get("kind") == "ConfigMap"
        and item["metadata"]["name"] == configmap_name
    ][0]
    documents = []
    for text in configmap["data"].values():
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "kind" in value and "metadata" in value:
            documents.append(value)
    return documents


class PackageContractTests(unittest.TestCase):
    def test_console_bootstrap_survives_rerender_on_bound_directory(self):
        with tempfile.TemporaryDirectory() as root:
            state = Path(root) / "state"
            run_cli(DEMO_CONFIG, state, "init")
            bound = os.open(str(state / "gateway"), os.O_RDONLY)
            try:
                run_cli(DEMO_CONFIG, state, "render", "--target", "compose")
                with os.fdopen(os.open("console/prepare.py", os.O_RDONLY, dir_fd=bound)) as script:
                    self.assertEqual(script.read(), (PACKAGE / "assets/console/prepare.py").read_text())
            finally:
                os.close(bound)

    def test_cli_is_python_37_syntax(self):
        ast.parse(
            MCPCTL.read_text(encoding="utf-8"),
            filename=str(MCPCTL),
            **({"feature_version": (3, 7)} if sys.version_info >= (3, 8) else {}),
        )

    def test_demo_init_permissions_compose_and_kubernetes_contract(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            init_result = run_cli(DEMO_CONFIG, state, "init")
            run_cli(DEMO_CONFIG, state, "check")
            self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o700)
            secrets = state / "secrets"
            self.assertEqual(stat.S_IMODE(secrets.stat().st_mode), 0o700)
            for path in secrets.iterdir():
                if path.is_file():
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

            realm = json.loads((secrets / "realm.json").read_text(encoding="utf-8"))
            client = realm["clients"][0]
            self.assertNotIn("defaultClientScopes", client)
            mappers = {
                mapper["name"]: mapper
                for mapper in client["protocolMappers"]
            }
            self.assertEqual(set(mappers), {"realm-roles", "mcp-gateway-audience"})
            self.assertEqual(
                mappers["realm-roles"]["config"],
                {
                    "multivalued": "true",
                    "claim.name": "realm_access.roles",
                    "jsonType.label": "String",
                    "id.token.claim": "true",
                    "access.token.claim": "true",
                    "userinfo.token.claim": "true",
                    "introspection.token.claim": "true",
                },
            )
            self.assertEqual(
                mappers["mcp-gateway-audience"]["config"],
                {
                    "included.client.audience": "mcp-gateway",
                    "access.token.claim": "true",
                    "id.token.claim": "false",
                    "introspection.token.claim": "true",
                },
            )
            for user in realm["users"]:
                self.assertTrue(user["firstName"])
                self.assertTrue(user["lastName"])
                self.assertTrue(user["email"].endswith("@example.invalid"))
                self.assertIs(user["emailVerified"], True)
                self.assertEqual(user["requiredActions"], [])

            compose = json.loads((state / "compose.yaml").read_text(encoding="utf-8"))
            self.assertEqual(compose["name"], "mcp-demo")
            self.assertEqual(
                set(compose["services"]),
                {
                    "keycloak",
                    "fixtures",
                    "auth",
                    "alpha",
                    "beta",
                    "aggregate",
                    "gateway",
                },
            )
            self.assertEqual(
                compose["services"]["gateway"]["ports"],
                ["127.0.0.1:8080:8080", "127.0.0.1:8001:8001"],
            )
            self.assertEqual(
                compose["services"]["keycloak"]["command"],
                [
                    "start-dev",
                    "--import-realm",
                    "--hostname=http://127.0.0.1:8081",
                    "--hostname-backchannel-dynamic=true",
                ],
            )
            self.assertEqual(
                compose["services"]["keycloak"]["ports"],
                ["127.0.0.1:8081:8080"],
            )
            stored_config = json.loads((state / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(
                stored_config["auth"]["issuer"],
                "http://127.0.0.1:8081/realms/mcp-demo",
            )
            self.assertEqual(
                stored_config["auth"]["introspection_url"],
                "http://keycloak:8080/realms/mcp-demo/protocol/openid-connect/token/introspect",
            )
            self.assertEqual(compose["services"]["gateway"]["environment"]["GATEWAY_CONCURRENCY"], "2")
            self.assertNotIn("ports", compose["services"]["fixtures"])
            self.assertNotIn("ports", compose["services"]["alpha"])
            self.assertNotIn("ports", compose["services"]["beta"])
            self.assertEqual(
                compose["services"]["fixtures"]["networks"]["default"]["aliases"],
                ["fixtures.mcp.test"],
            )
            self.assertEqual(
                compose["services"]["auth"]["networks"]["default"]["aliases"],
                ["auth.mcp.test"],
            )
            self.assertEqual(
                compose["services"]["aggregate"]["networks"]["default"]["aliases"],
                ["mcp-aggregate.mcp.test"],
            )
            self.assertNotIn("container_name", json.dumps(compose))
            self.assertNotIn("external", json.dumps(compose))
            backend_value = (secrets / "backend-credential").read_text(encoding="utf-8").strip()
            self.assertNotIn(backend_value, json.dumps(compose))
            self.assertNotIn(backend_value, init_result.stdout + init_result.stderr)

            gateway_text = "\n".join(
                path.read_text(encoding="utf-8")
                for path in sorted((state / "gateway").rglob("*.yaml"))
            )
            self.assertIn(
                "http://localhost:8002/plugins/mcp-server/2.0.3/plugin.wasm",
                gateway_text,
            )
            self.assertIn(
                "http://localhost:8002/plugins/ext-auth/2.0.3/plugin.wasm",
                gateway_text,
            )
            for relative in (
                "configmaps",
                "mcpbridges",
                "wasmplugins",
                "envoyfilters",
                "ingresses",
            ):
                self.assertTrue(any((state / "gateway" / relative).glob("*.yaml")))
            bridge_path = state / "gateway" / "mcpbridges" / "default.yaml"
            bridge = json.loads(bridge_path.read_text(encoding="utf-8"))
            self.assertEqual(bridge["metadata"]["name"], "default")
            self.assertEqual(bridge["metadata"]["namespace"], "higress-system")
            registries = {item["name"]: item for item in bridge["spec"]["registries"]}
            self.assertEqual(
                set(registries),
                {"higress-console", "mvp-fixtures", "mvp-auth", "mvp-aggregate"},
            )
            self.assertEqual(registries["higress-console"]["domain"], "127.0.0.1:8001")
            self.assertEqual(registries["mvp-fixtures"]["domain"], "fixtures.mcp.test")
            self.assertEqual(registries["mvp-auth"]["domain"], "auth.mcp.test")
            self.assertEqual(
                registries["mvp-aggregate"]["domain"],
                "mcp-aggregate.mcp.test",
            )
            self.assertEqual(
                [path.name for path in (state / "gateway" / "mcpbridges").glob("*.yaml")],
                ["default.yaml"],
            )
            protection = json.loads(
                (
                    state
                    / "gateway"
                    / "envoyfilters"
                    / "mcp-demo-backend-protection.yaml"
                ).read_text(encoding="utf-8")
            )
            self.assertEqual(
                protection["spec"]["configPatches"][0]["match"]["cluster"]["name"],
                "outbound|8080||mvp-fixtures.dns",
            )
            outlier = protection["spec"]["configPatches"][0]["patch"]["value"][
                "outlier_detection"
            ]
            self.assertEqual(outlier["consecutive_5xx"], 2)
            self.assertEqual(outlier["interval"], "1s")
            self.assertEqual(outlier["base_ejection_time"], "5s")
            self.assertEqual(outlier["max_ejection_time"], "5s")
            mesh = json.loads(
                (state / "gateway" / "mesh").read_text(encoding="utf-8")
            )
            runtime_values = mesh["defaultConfig"]["runtimeValues"]
            native_config = state / "gateway" / "configmaps" / "higress-config.yaml"
            self.assertTrue(native_config.is_file())
            self.assertEqual(json.loads(native_config.read_text())["metadata"]["name"], "higress-config")
            cluster_name = protection["spec"]["configPatches"][0]["match"]["cluster"]["name"]
            self.assertTrue(all(key.rsplit(".", 1)[0] == "circuit_breakers." + cluster_name + ".default"
                                for key in runtime_values))
            self.assertEqual(
                runtime_values,
                {
                    "circuit_breakers.outbound|8080||mvp-fixtures.dns.default.max_connections": "2",
                    "circuit_breakers.outbound|8080||mvp-fixtures.dns.default.max_pending_requests": "1",
                    "circuit_breakers.outbound|8080||mvp-fixtures.dns.default.max_requests": "2",
                    "circuit_breakers.outbound|8080||mvp-fixtures.dns.default.max_retries": "0",
                },
            )
            mcp_ingress = json.loads(
                (state / "gateway" / "ingresses" / "mcp-demo-mcp.yaml").read_text(
                    encoding="utf-8"
                )
            )
            aggregate_ingress = json.loads(
                (state / "gateway" / "ingresses" / "mcp-demo-aggregate.yaml").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                mcp_ingress["metadata"]["annotations"]["higress.io/destination"],
                "mvp-fixtures.dns:8080",
            )
            self.assertEqual(
                aggregate_ingress["metadata"]["annotations"]["higress.io/destination"],
                "mvp-aggregate.dns:8000",
            )
            ext_auth = json.loads(
                (state / "gateway" / "wasmplugins" / "mcp-demo-ext-auth.yaml").read_text(
                    encoding="utf-8"
                )
            )
            endpoint = ext_auth["spec"]["matchRules"][0]["config"]["http_service"][
                "endpoint"
            ]
            self.assertEqual(endpoint["service_name"], "mvp-auth.dns")
            self.assertEqual(endpoint["service_host"], "auth.mcp.test")
            self.assertIn("http://fixtures.mcp.test:8080/api/materials", gateway_text)
            self.assertTrue((state / "gateway" / "mesh").is_file())
            manifest = json.loads((state / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(
                {plugin["name"]: plugin["wasm_sha256"] for plugin in manifest["plugin_versions"]},
                {
                    "mcp-server": "7fd30274ecd5d52b5f3ec831368425b299a752f0565f4e8563f27cb82f07c687",
                    "ext-auth": "8b111ecd101183e285eecf631b3b25378f75b110c5302fa2517f0a5614b2f71a",
                    "key-rate-limit": "094192da73ede867eac11edf3f2bd2d4463d05d1cbfb1976f9b062ece809d998",
                    "transformer": "7296497f7dc1389bd7e98b931addf9b182e38f030a0dc16ea5e03d4cc7c8a47c",
                },
            )

            kubernetes = json.loads((state / "k8s.yaml").read_text(encoding="utf-8"))
            self.assertEqual(kubernetes["kind"], "List")
            rendered = json.dumps(kubernetes)
            self.assertIn("fixtures.mcp-gateway.svc.cluster.local", rendered)
            self.assertIn("auth.mcp-gateway.svc.cluster.local", rendered)
            self.assertIn("aggregate.mcp-gateway.svc.cluster.local", rendered)
            self.assertIn(
                "quay.io/keycloak/keycloak@sha256:c68e286cacd87b942ac1939a0a1481461109d6acd3a57dc496969a319a76bbf0",
                rendered,
            )
            deployments = [
                item for item in kubernetes["items"] if item.get("kind") == "Deployment"
            ]
            for item in deployments:
                container = item["spec"]["template"]["spec"]["containers"][0]
                self.assertEqual(container["readinessProbe"]["tcpSocket"]["port"], container["ports"][0]["containerPort"])
            expected_keys = {
                "fixtures": {"backend-credential", "object-acl.json"},
                "auth": {"policy.json", "oidc-client-secret"},
                "alpha": {"alpha-source-token", "forged-marker"},
                "beta": {"beta-source-token", "forged-marker"},
                "aggregate": {"alpha-source-token", "beta-source-token"},
            }
            for item in deployments:
                component = item["metadata"]["name"][len("mcp-demo-"):]
                if component in expected_keys:
                    self.assertFalse(item["spec"]["template"]["spec"]["automountServiceAccountToken"])
                    volumes = item["spec"]["template"]["spec"]["volumes"]
                    keys = {entry["key"] for volume in volumes
                            for entry in volume.get("secret", {}).get("items", [])}
                    self.assertEqual(keys, expected_keys[component])
            gateway = [
                item for item in deployments
                if item["metadata"]["name"].endswith("higress-gateway")
            ]
            self.assertEqual(gateway[0]["spec"]["replicas"], 1)
            self.assertEqual(gateway[0]["spec"]["strategy"]["type"], "Recreate")
            self.assertEqual(
                gateway[0]["spec"]["template"]["spec"]["initContainers"][0]["name"],
                "gateway-bootstrap",
            )
            bootstrap = gateway[0]["spec"]["template"]["spec"]["initContainers"][0]["args"][0]
            self.assertIn("cp -L /bootstrap/$dir/* /data/$dir/", bootstrap)
            with tempfile.TemporaryDirectory() as scratch:
                root = Path(scratch)
                projected = root / "bootstrap"
                projected.mkdir()
                payload = projected / "..version"
                payload.mkdir()
                (projected / "..data").symlink_to(payload, target_is_directory=True)
                for kind in ("configmaps", "mcpbridges", "wasmplugins", "envoyfilters", "ingresses"):
                    (payload / kind).mkdir()
                    (payload / kind / "config.json").write_text("{}")
                    (projected / kind).symlink_to(Path("..data") / kind, target_is_directory=True)
                (payload / "mesh").write_text("{}")
                (projected / "mesh").symlink_to("..data/mesh")
                command = bootstrap.replace("/bootstrap", str(projected)).replace("/data", str(root / "data")).replace("/etc/istio/config", str(root / "mesh"))
                subprocess.check_call(["sh", "-c", command])
                self.assertFalse((root / "data/configmaps/config.json").is_symlink())
                self.assertEqual((root / "data/configmaps/config.json").read_text(), "{}")
            mounts = gateway[0]["spec"]["template"]["spec"]["containers"][0]["volumeMounts"]
            self.assertIn(
                "/data/mcp-secrets/backend.value",
                [mount["mountPath"] for mount in mounts],
            )
            keycloak_deployments = [
                item
                for item in deployments
                if item["metadata"]["name"].endswith("-keycloak")
            ]
            keycloak_args = keycloak_deployments[0]["spec"]["template"]["spec"][
                "containers"
            ][0]["args"]
            self.assertEqual(keycloak_args, compose["services"]["keycloak"]["command"])
            logical = logical_gateway_documents(
                kubernetes,
                "mcp-demo-gateway-config",
            )
            kubernetes_bridges = [
                item for item in logical if item.get("kind") == "McpBridge"
            ]
            self.assertEqual(len(kubernetes_bridges), 1)
            self.assertEqual(kubernetes_bridges[0]["metadata"]["name"], "default")
            self.assertEqual(
                kubernetes_bridges[0]["metadata"]["namespace"],
                "higress-system",
            )
            top_level_kinds = {item["kind"] for item in kubernetes["items"]}
            self.assertLessEqual(
                top_level_kinds,
                {
                    "Namespace",
                    "Secret",
                    "Service",
                    "Deployment",
                    "PersistentVolumeClaim",
                    "ConfigMap",
                },
            )
            self.assertNotIn("McpBridge", top_level_kinds)
            self.assertNotIn("WasmPlugin", top_level_kinds)
            self.assertNotIn("EnvoyFilter", top_level_kinds)
            self.assertNotIn("Ingress", top_level_kinds)

    def test_projects_and_paths_do_not_share_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first_config = json.loads(DEMO_CONFIG.read_text(encoding="utf-8"))
            second_config = json.loads(DEMO_CONFIG.read_text(encoding="utf-8"))
            second_config["project"] = "mcp-second"
            second_config["namespace"] = "mcp-second"
            first_path = root / "one" / "demo.json"
            second_path = root / "two" / "demo.json"
            first_path.parent.mkdir(parents=True)
            second_path.parent.mkdir(parents=True)
            first_path.write_text(json.dumps(first_config), encoding="utf-8")
            second_path.write_text(json.dumps(second_config), encoding="utf-8")
            first_state = root / "state-one"
            second_state = root / "state-two"
            run_cli(first_path, first_state, "init")
            run_cli(second_path, second_state, "init")
            first_compose = json.loads((first_state / "compose.yaml").read_text(encoding="utf-8"))
            second_compose = json.loads((second_state / "compose.yaml").read_text(encoding="utf-8"))
            self.assertEqual(first_compose["name"], "mcp-demo")
            self.assertEqual(second_compose["name"], "mcp-second")
            self.assertNotIn(str(first_path), json.dumps(first_compose))
            self.assertNotIn(str(second_path), json.dumps(second_compose))
            run_cli(second_path, first_state, "init", expected=2)

    def test_kubernetes_logical_and_actual_namespaces_are_isolated(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = root / "namespace-config.json"
            state = root / "namespace-state"
            config = json.loads(DEMO_CONFIG.read_text(encoding="utf-8"))
            config["project"] = "mcp-isolated"
            config["namespace"] = "mcp-app"
            config["gateway_namespace"] = "mcp-gateway"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            run_cli(config_path, state, "init")
            kubernetes = json.loads((state / "k8s.yaml").read_text(encoding="utf-8"))
            items = kubernetes["items"]
            namespaces = {
                item["metadata"]["name"]
                for item in items
                if item.get("kind") == "Namespace"
            }
            self.assertEqual(namespaces, {"mcp-app", "mcp-gateway"})
            deployments = {
                item["metadata"]["name"]: item
                for item in items
                if item.get("kind") == "Deployment"
            }
            self.assertEqual(
                deployments["mcp-isolated-higress-gateway"]["metadata"]["namespace"],
                "mcp-gateway",
            )
            self.assertEqual(
                deployments["mcp-isolated-auth"]["metadata"]["namespace"],
                "mcp-app",
            )
            services = {
                item["metadata"]["name"]: item
                for item in items
                if item.get("kind") == "Service"
            }
            self.assertEqual(services["gateway"]["metadata"]["namespace"], "mcp-gateway")
            self.assertEqual(services["gateway-console"]["metadata"]["namespace"], "mcp-gateway")
            self.assertEqual(services["auth"]["metadata"]["namespace"], "mcp-app")
            self.assertNotIn("app", services["gateway"]["spec"]["selector"])
            secrets = {
                item["metadata"]["name"]: item
                for item in items
                if item.get("kind") == "Secret"
            }
            self.assertEqual(secrets["mcp-isolated-secrets"]["metadata"]["namespace"], "mcp-app")
            self.assertEqual(
                secrets["mcp-isolated-gateway-secrets"]["metadata"]["namespace"],
                "mcp-gateway",
            )
            for item in items:
                if item.get("kind") in {"Deployment", "Service", "Secret", "PersistentVolumeClaim"}:
                    self.assertNotEqual(item["metadata"].get("namespace"), "higress-system")
                if (
                    item.get("kind") == "ConfigMap"
                    and item["metadata"]["name"] == "mcp-isolated-gateway-config"
                ):
                    self.assertEqual(item["metadata"]["namespace"], "mcp-gateway")

            gateway_pod = deployments["mcp-isolated-higress-gateway"]["spec"]["template"][
                "metadata"
            ]["labels"]
            self.assertNotIn("app", gateway_pod)
            self.assertEqual(gateway_pod["mcp-gateway.io/instance"], "mcp-isolated")
            allowed_kinds = {
                "Namespace",
                "Secret",
                "Service",
                "Deployment",
                "PersistentVolumeClaim",
                "ConfigMap",
            }
            self.assertLessEqual({item["kind"] for item in items}, allowed_kinds)
            for item in items:
                actual_namespace = item["metadata"].get("namespace")
                if item.get("kind") != "Namespace":
                    self.assertIn(actual_namespace, {"mcp-app", "mcp-gateway"})
                if item.get("kind") != "ConfigMap":
                    self.assertNotIn("higress-system", json.dumps(item))

            logical = logical_gateway_documents(
                kubernetes,
                "mcp-isolated-gateway-config",
            )
            self.assertTrue(any(item.get("kind") == "McpBridge" for item in logical))
            self.assertTrue(any(item.get("kind") == "WasmPlugin" for item in logical))
            self.assertTrue(any(item.get("kind") == "EnvoyFilter" for item in logical))
            self.assertTrue(any(item.get("kind") == "Ingress" for item in logical))
            bridges = [item for item in logical if item.get("kind") == "McpBridge"]
            self.assertEqual(bridges[0]["metadata"]["namespace"], "higress-system")
            fixture_registry = [
                registry
                for registry in bridges[0]["spec"]["registries"]
                if registry["name"] == "mvp-fixtures"
            ][0]
            self.assertEqual(
                fixture_registry["domain"],
                "fixtures.mcp-app.svc.cluster.local",
            )
            envoy_filters = [
                item for item in logical if item.get("kind") == "EnvoyFilter"
            ]
            self.assertTrue(envoy_filters)
            for resource in envoy_filters:
                self.assertEqual(
                    resource["spec"]["workloadSelector"]["labels"]["app"],
                    "higress-gateway",
                )

    def test_keycloak_public_url_drives_issuer_port_and_token_endpoint(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = root / "public-url.json"
            state = root / "public-url-state"
            config = json.loads(DEMO_CONFIG.read_text(encoding="utf-8"))
            config["keycloak_public_url"] = "http://127.0.0.1:33900"
            config["auth"]["issuer"] = "http://127.0.0.1:33900/realms/mcp-demo"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            run_cli(config_path, state, "init")
            compose = json.loads((state / "compose.yaml").read_text(encoding="utf-8"))
            self.assertEqual(
                compose["services"]["keycloak"]["ports"],
                ["127.0.0.1:33900:8080"],
            )
            self.assertIn(
                "--hostname=http://127.0.0.1:33900",
                compose["services"]["keycloak"]["command"],
            )
            kubernetes = json.loads((state / "k8s.yaml").read_text(encoding="utf-8"))
            keycloak = [
                item
                for item in kubernetes["items"]
                if item.get("kind") == "Deployment"
                and item["metadata"]["name"].endswith("-keycloak")
            ][0]
            self.assertEqual(
                keycloak["spec"]["template"]["spec"]["containers"][0]["args"],
                compose["services"]["keycloak"]["command"],
            )
            module = load_mcpctl()
            self.assertEqual(
                module.keycloak_token_url(config),
                "http://127.0.0.1:33900/realms/mcp-demo/protocol/openid-connect/token",
            )

    def test_backend_credential_lua_and_mounts_use_the_same_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            run_cli(DEMO_CONFIG, state, "init")
            secret = state / "secrets" / "backend-credential"
            original_secret = secret.read_bytes()
            self.assertFalse(b"\n" in original_secret, "credential must be single-line")
            self.assertFalse(b"\r" in original_secret, "credential must be single-line")
            secret.write_bytes(original_secret + b"\n")
            result = run_cli(DEMO_CONFIG, state, "check", expected=2)
            self.assertIn("line break", result.stderr)
            secret.write_bytes(original_secret)
            compose = json.loads((state / "compose.yaml").read_text(encoding="utf-8"))
            self.assertIn(
                "./secrets/backend-credential:/data/mcp-secrets/backend.value:ro",
                compose["services"]["gateway"]["volumes"],
            )
            credential = json.loads(
                (
                    state
                    / "gateway"
                    / "envoyfilters"
                    / "mcp-demo-backend-credential.yaml"
                ).read_text(encoding="utf-8")
            )
            lua = credential["spec"]["configPatches"][0]["patch"]["value"][
                "typed_config"
            ]["source_codes"]["rest-backend"]["inline_string"]
            self.assertIn('"/data/mcp-secrets/backend.value"', lua)
            self.assertNotIn("/data/mvp-secrets/", lua)

            kubernetes = json.loads((state / "k8s.yaml").read_text(encoding="utf-8"))
            gateway = [
                item
                for item in kubernetes["items"]
                if item.get("kind") == "Deployment"
                and item["metadata"]["name"].endswith("-higress-gateway")
            ][0]
            mounts = gateway["spec"]["template"]["spec"]["containers"][0][
                "volumeMounts"
            ]
            credential_mount = [
                mount
                for mount in mounts
                if mount["name"] == "backend-credential"
            ][0]
            self.assertEqual(
                credential_mount["mountPath"],
                "/data/mcp-secrets/backend.value",
            )

    def test_kubernetes_verify_command_construction_is_offline(self):
        module = load_mcpctl()
        config = module.load_config(DEMO_CONFIG)
        config["project"] = "mcp-k8s"
        config["namespace"] = "mcp-app"
        config["gateway_namespace"] = "mcp-gateway"
        state = Path("/nonexistent-state")
        gateway = module.gateway_plugin_command(
            config,
            state,
            kube_context="k3d-mcp",
        )
        self.assertEqual(
            gateway[:9],
            [
                "kubectl",
                "--context",
                "k3d-mcp",
                "-n",
                "mcp-gateway",
                "exec",
                "deployment/mcp-k8s-higress-gateway",
                "--",
                "sh",
            ],
        )
        self.assertIn("http://localhost:8002/plugins", gateway[-1])
        fixtures = module.fixture_count_command(
            config,
            state,
            kube_context="k3d-mcp",
        )
        self.assertEqual(
            fixtures,
            [
                "kubectl",
                "--context",
                "k3d-mcp",
                "-n",
                "mcp-app",
                "exec",
                "deployment/mcp-k8s-fixtures",
                "--",
                "python",
                "-c",
                module.fixture_count_code(),
            ],
        )
        restart_commands = module.kubernetes_rollout_restart_commands(
            config,
            "k3d-mcp",
        )
        self.assertEqual(
            restart_commands,
            [
                [
                    "kubectl",
                    "--context",
                    "k3d-mcp",
                    "-n",
                    "mcp-app",
                    "rollout",
                    "restart",
                    "deployment",
                    "-l",
                    "app.kubernetes.io/instance=mcp-k8s",
                ],
                [
                    "kubectl",
                    "--context",
                    "k3d-mcp",
                    "-n",
                    "mcp-gateway",
                    "rollout",
                    "restart",
                    "deployment",
                    "-l",
                    "app.kubernetes.io/instance=mcp-k8s",
                ],
            ],
        )
        status_commands = module.kubernetes_rollout_status_commands(
            config,
            "k3d-mcp",
            {
                "mcp-app": ["mcp-k8s-auth", "mcp-k8s-fixtures"],
                "mcp-gateway": ["mcp-k8s-higress-gateway"],
            },
        )
        self.assertEqual(
            status_commands[-1],
            [
                "kubectl",
                "--context",
                "k3d-mcp",
                "-n",
                "mcp-gateway",
                "rollout",
                "status",
                "deployment/mcp-k8s-higress-gateway",
                "--timeout=180s",
            ],
        )
        with mock.patch.object(module, "run") as runner:
            module.restart_compose_gateway(config, state, "docker-ctx")
        self.assertEqual(
            runner.call_args[0][0],
            [
                "docker",
                "--context",
                "docker-ctx",
                "compose",
                "--project-name",
                "mcp-k8s",
                "--file",
                str(state / "compose.yaml"),
                "restart",
                "gateway",
            ],
        )

    def test_oci_export_keeps_digest_references_for_offline_runtime(self):
        module = load_mcpctl()
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "images.tar"
            index = {"manifests": [{"digest": "sha256:abc", "annotations": {}}]}
            with tarfile.open(str(path), "w") as archive:
                for name, body in (("index.json", json.dumps(index).encode()), ("blobs/payload", b"original")):
                    member = tarfile.TarInfo(name)
                    member.size = len(body)
                    archive.addfile(member, io.BytesIO(body))
            module.name_oci_archive(path, [{"digest": "sha256:abc", "reference": "python@sha256:abc"}])
            with tarfile.open(str(path)) as archive:
                descriptor = json.load(archive.extractfile("index.json"))["manifests"][0]
                self.assertEqual(descriptor["annotations"]["io.containerd.image.name"], "docker.io/library/python@sha256:abc")
                self.assertEqual(archive.extractfile("blobs/payload").read(), b"original")

    def test_image_contract_writes_references_and_containerd_restore(self):
        module = load_mcpctl()
        config = module.load_config(DEMO_CONFIG)
        images, _versions = module.resolved_images(config)
        inspected = {}
        for index, reference in enumerate(module.image_refs(config, images)):
            inspected[reference] = {
                "Id": "sha256:" + ("%064x" % (index + 1)),
                "Os": "linux",
                "Architecture": "arm64",
                "RepoDigests": [],
            }
        records = module.image_contract_records(config, images, inspected)
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "mcp-images.tar"
            archive.write_bytes(b"offline-image-archive")
            manifest_path, restore_path = module.write_image_contract(
                config,
                archive,
                records,
            )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["api_version"], "mcp-gateway/images/v1")
            self.assertEqual(manifest["platform"], "linux/arm64")
            self.assertEqual(
                {record["role"] for record in manifest["images"]},
                {"gateway", "python", "runtime", "dynamic", "keycloak"},
            )
            self.assertEqual(
                manifest["archive_sha256"],
                module.file_sha256(archive),
            )
            self.assertEqual(stat.S_IMODE(manifest_path.stat().st_mode), 0o600)
            self.assertTrue(all(record["image_id"].startswith("sha256:")
                                for record in manifest["images"]))
            module.load_image_contract(archive)
            archive.write_bytes(b"corrupt-transfer")
            with self.assertRaises(module.PackageError):
                module.load_image_contract(archive)
            self.assertEqual(stat.S_IMODE(restore_path.stat().st_mode), 0o700)
            script = restore_path.read_text(encoding="utf-8")
            self.assertIn("--platform linux/arm64 --digests", script)
            self.assertIn("images tag", script)
            for image in manifest["images"]:
                self.assertIn(image["reference"], script)
            self.assertEqual(
                subprocess.run(
                    ["/bin/sh", "-n", str(restore_path)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                ).returncode,
                0,
            )

    def test_policy_template_tools_and_roles_survive_init_rendering(self):
        module = load_mcpctl()
        config = module.load_config(DEMO_CONFIG)
        template = json.loads(
            (PACKAGE / "assets" / "policy.template.json").read_text(encoding="utf-8")
        )
        template["tools"].append("synthetic_customer_tool")
        template["roles"] = {
            "synthetic-customer-role": [
                "get_operation",
                "synthetic_customer_tool",
            ]
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            assets = root / "assets"
            assets.mkdir()
            (assets / "policy.template.json").write_text(
                json.dumps(template),
                encoding="utf-8",
            )
            state = root / "state"
            with mock.patch.object(module, "ASSETS_DIR", assets):
                module.initialize_state(config, state)
            module.render_state(config, state, "all")
            generated = json.loads(
                (state / "secrets" / "policy.json").read_text(encoding="utf-8")
            )
            self.assertEqual(generated["tools"], template["tools"])
            self.assertEqual(generated["roles"], template["roles"])
            self.assertNotEqual(
                generated["platform_token"],
                template["platform_token"],
            )
            kubernetes = json.loads((state / "k8s.yaml").read_text(encoding="utf-8"))
            app_secret = [
                item
                for item in kubernetes["items"]
                if item.get("kind") == "Secret"
                and item["metadata"]["name"] == "mcp-demo-secrets"
            ][0]
            rendered_policy = json.loads(app_secret["stringData"]["policy.json"])
            self.assertEqual(rendered_policy["tools"], template["tools"])
            self.assertEqual(rendered_policy["roles"], template["roles"])

    def test_invalid_policy_template_is_denied_by_auth_contract(self):
        module = load_mcpctl()
        config = module.load_config(DEMO_CONFIG)
        template = json.loads(
            (PACKAGE / "assets" / "policy.template.json").read_text(encoding="utf-8")
        )
        template["roles"] = {"broken-role": ["not_declared"]}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            assets = root / "assets"
            assets.mkdir()
            (assets / "policy.template.json").write_text(
                json.dumps(template),
                encoding="utf-8",
            )
            with mock.patch.object(module, "ASSETS_DIR", assets):
                with self.assertRaises(module.PackageError):
                    module.initialize_state(config, root / "state")

    def test_invalid_and_missing_inputs_are_denied(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            invalid = json.loads(DEMO_CONFIG.read_text(encoding="utf-8"))
            invalid["unexpected"] = True
            invalid_path = root / "invalid.json"
            invalid_path.write_text(json.dumps(invalid), encoding="utf-8")
            result = run_cli(invalid_path, root / "invalid-state", "init", expected=2)
            self.assertIn("unknown fields", result.stderr)

            mismatch = json.loads(DEMO_CONFIG.read_text(encoding="utf-8"))
            mismatch["auth"]["issuer"] = "http://keycloak:8080/realms/mcp-demo"
            mismatch_path = root / "issuer-mismatch.json"
            mismatch_path.write_text(json.dumps(mismatch), encoding="utf-8")
            result = run_cli(
                mismatch_path,
                root / "issuer-mismatch-state",
                "init",
                expected=2,
            )
            self.assertIn("auth.issuer must match", result.stderr)

            external = json.loads(DEMO_CONFIG.read_text(encoding="utf-8"))
            external["keycloak"]["enabled"] = False
            external["auth"]["client_secret_file"] = str(root / "missing-client-secret")
            external_path = root / "external.json"
            external_path.write_text(json.dumps(external), encoding="utf-8")
            result = run_cli(external_path, root / "external-state", "init", expected=2)
            self.assertIn("client_secret_file is missing", result.stderr)

            result = run_cli(DEMO_CONFIG, root / "context-state", "up", expected=2)
            self.assertIn("--context is required", result.stderr)

            result = run_cli(
                DEMO_CONFIG,
                root / "verify-context-state",
                "verify",
                "--context",
                "docker-ctx",
                "--kube-context",
                "kube-ctx",
                expected=2,
            )
            self.assertIn("not allowed with argument", result.stderr)

    def test_missing_generated_backend_secret_is_denied(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            run_cli(DEMO_CONFIG, state, "init")
            (state / "secrets" / "backend-credential").unlink()
            result = run_cli(DEMO_CONFIG, state, "check", expected=2)
            self.assertIn("backend-credential", result.stderr)

    def test_backup_preserves_prior_config_before_new_render(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = root / "config.json"
            state = root / "state"
            config = json.loads(DEMO_CONFIG.read_text(encoding="utf-8"))
            config["release"] = "2.0.0-a"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            run_cli(config_path, state, "init")

            config["release"] = "2.0.0-b"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            run_cli(config_path, state, "backup")
            first_backup = sorted((state / "backups").iterdir())[-1]
            saved = json.loads((first_backup / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["release"], "2.0.0-a")

            run_cli(config_path, state, "init")
            stored = json.loads((state / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(stored["release"], "2.0.0-b")
            for backup in (state / "backups").iterdir():
                saved = json.loads((backup / "config.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["release"], "2.0.0-a")
                self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o700)
                for path in backup.rglob("*"):
                    if path.is_file():
                        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_mcp_results_are_parsed_and_business_errors_are_rejected(self):
        module = load_mcpctl()
        json_body = json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "isError": False,
                "content": [{"type": "text", "text": "mat-001 mat-002"}],
            },
        }).encode("utf-8")
        result = module.decode_rpc_response(200, "application/json", json_body)
        module.validate_tool_result(result, ("mat-001", "mat-002"))
        sse_body = (
            "event: message\n"
            'data: {"jsonrpc":"2.0","id":1,"result":{"tools":['
            '{"name":"get_materials"},{"name":"get_supplement_status"},'
            '{"name":"register_supplement"},{"name":"get_operation"}]}}\n\n'
        ).encode("utf-8")
        catalog = module.decode_rpc_response(200, "text/event-stream", sse_body)
        module.validate_catalog(
            catalog,
            {
                "get_materials",
                "get_supplement_status",
                "register_supplement",
                "get_operation",
            },
        )
        with self.assertRaises(module.PackageError):
            module.validate_tool_result({"isError": True}, ("mat-001",))

    def test_demo_readiness_waits_for_public_metadata_not_password_grants(self):
        module = load_mcpctl()
        config = json.loads(DEMO_CONFIG.read_text(encoding="utf-8"))
        issuer = config["auth"]["issuer"]
        ready = (200, "application/json", json.dumps({"issuer": issuer}).encode())
        with mock.patch.object(module, "http_exchange", side_effect=[(503, "", b""), ready]) as http:
            with mock.patch.object(module.time, "sleep"):
                module.wait_demo_identity(config)
        self.assertEqual(http.call_count, 2)
        self.assertTrue(all(call[0] == (issuer + "/.well-known/openid-configuration",)
                            for call in http.call_args_list))

    def test_demo_readiness_rejects_a_different_issuer(self):
        module = load_mcpctl()
        config = json.loads(DEMO_CONFIG.read_text(encoding="utf-8"))
        response = (200, "application/json", b'{"issuer":"https://other.example.invalid"}')
        with mock.patch.object(module, "http_exchange", return_value=response) as http:
            with self.assertRaises(module.PackageError):
                module.wait_demo_identity(config)
        self.assertEqual(http.call_count, 1)

    def test_preloaded_images_are_not_rebuilt_or_pulled(self):
        module = load_mcpctl()
        config = json.loads(DEMO_CONFIG.read_text(encoding="utf-8"))
        images, _versions = module.resolved_images(config)
        with mock.patch.object(module.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)):
            with mock.patch.object(module, "run") as execute:
                module.ensure_custom_images(config, images, "explicit-test")
        self.assertTrue(all("build" not in call[0][0] and "pull" not in call[0][0]
                            for call in execute.call_args_list))

    def test_stateful_mcp_handshake_and_sse_response(self):
        module = load_mcpctl()

        class Response:
            def __init__(self, status, body, headers):
                self.status, self.body, self.headers = status, io.BytesIO(body), headers

            def __enter__(self):
                return self

            def __exit__(self, *arguments):
                self.body.close()

            def read(self, count):
                if "text/event-stream" in self.headers.get("Content-Type", ""):
                    raise AssertionError("SSE must stop after the matching RPC response")
                return self.body.read(count)

            def readline(self, count):
                return self.body.readline(count)

        initialized = Response(200, b'{"id":1,"result":{"protocolVersion":"2024-11-05"}}',
                               {"Content-Type": "application/json", "Mcp-Session-Id": "test-session"})
        notified = Response(202, b"", {})
        listed = Response(200, b'event: message\ndata: {"id":1,"result":{"tools":[]}}\n\n',
                          {"Content-Type": "text/event-stream"})
        with mock.patch.object(module.urllib.request, "urlopen", side_effect=[initialized, notified, listed]) as http:
            session = module.initialize_mcp_session("http://example.invalid/mcp", "synthetic")
            status, result = module.mcp_request("http://example.invalid/mcp", "synthetic",
                                                "tools/list", {}, session)
        self.assertEqual(session, {"id": "test-session"})
        self.assertEqual((status, result), (200, {"tools": []}))
        notification = http.call_args_list[1][0][0]
        self.assertNotIn("id", json.loads(notification.data))
        self.assertEqual(notification.get_header("Mcp-session-id"), "test-session")
        self.assertEqual(http.call_args_list[2][0][0].get_header("Mcp-session-id"), "test-session")


if __name__ == "__main__":
    unittest.main()
