import importlib.util
import json
import unittest
from pathlib import Path

src = Path(__file__).resolve().parents[1] / "assets/console/management_relay.py"
spec = importlib.util.spec_from_file_location("management_relay", str(src))
relay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(relay)


class ResourceAuditTests(unittest.TestCase):
    def test_consumer_removal_keeps_service(self):
        event = relay.descriptor("/v1/mcpServer/consumers", "DELETE",
                                 b'{"mcpServerName":"catalog","consumers":["sample"]}')
        self.assertEqual((event["service"], event["action"]), ("catalog", "revoke_access"))

    def test_withdrawal_and_secret_omission(self):
        event = relay.descriptor("/v1/mcpServer/catalog", "DELETE", b"")
        self.assertEqual(event["action"], "withdraw")
        payload = {"name":"catalog","rawConfigurations":"private configuration", "credentials":["private value"]}
        event = relay.descriptor("/v1/mcpServer", "PUT", json.dumps(payload).encode())
        self.assertEqual(event["summary"], "工具配置")
        self.assertNotIn("private", json.dumps(event))


if __name__ == "__main__":
    unittest.main()
