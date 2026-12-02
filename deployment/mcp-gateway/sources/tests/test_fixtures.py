import json
import http.client
import os
import socket
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "fixtures"))
import server


class FixtureTestServer(ThreadingHTTPServer):
    # The idempotency test opens eight simultaneous loopback connections.
    request_queue_size = 16


class HTTPFixtureTestCase(unittest.TestCase):
    object_acl = None

    @classmethod
    def setUpClass(cls):
        cls.httpd = FixtureTestServer(("127.0.0.1", 0), server.Handler)
        cls.httpd.object_acl = cls.object_acl
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.httpd.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join()

    def call(self, path, method="GET", data=None, headers=None, status=200):
        body = None if data is None else json.dumps(data).encode()
        request = Request(self.base + path, data=body, method=method, headers=headers or {})
        try:
            response = urlopen(request, timeout=3)
        except HTTPError as error:
            response = error
        if isinstance(status, tuple):
            self.assertIn(response.status, status)
        else:
            self.assertEqual(response.status, status)
        body = response.read()
        self.assertEqual(int(response.headers["Content-Length"]), len(body))
        return json.loads(body or b"{}")

    def setUp(self):
        self.call("/__test__/reset", "POST", {})
        self.auth = {"X-System-Code": "mvp-platform", "X-System-Credential": "__SYNTHETIC_EXAMPLE_VALUE__"}


class FixtureTests(HTTPFixtureTestCase):
    def test_sso_token_states(self):
        self.assertEqual(self.call("/sso/verify", "POST", {"token": "demo-user-a"})["user_id"], "user-a")
        for token in ("demo-expired", "unknown-secret"):
            self.call("/sso/verify", "POST", {"token": token}, status=401)
        self.call("/sso/verify", "POST", {"token": "demo-sso-unavailable"}, status=503)

    def test_rejects_non_object_sso_and_bad_token_types(self):
        for raw in (b"null", b"[]", b'{}', b'{"token":{}}', b'{"token":[]}'):
            response = self.raw_post("/sso/verify", raw, status=400)
            self.assertEqual(response["error"], "invalid_request")

    def test_rejects_invalid_supplement_shapes(self):
        for raw in (b"null", b"[]", b'"scalar"', b"42",
                    b'{"operation_id":[],"case_id":"demo-001","items":[]}',
                    b'{"operation_id":"op","case_id":"demo-002","items":[]}',
                    b'{"operation_id":"op","case_id":"demo-001","items":"x"}',
                    b'{"operation_id":"op","case_id":"demo-001","items":[1]}'):
            response = self.raw_post("/api/supplement-requests", raw, self.auth, 400)
            self.assertEqual(response["error"], "invalid_request")

    def test_rejects_oversized_body(self):
        self.raw_post("/sso/verify", b" " * (64 * 1024 + 1), status=413)

    def test_legacy_queries_keep_single_case_contract(self):
        self.call("/api/materials?case_id=demo-002", headers=self.auth, status=400)
        self.call("/api/supplement-status?case_id=demo-002", headers=self.auth, status=400)

    def test_backend_credentials_and_leak_record(self):
        self.call("/api/materials?case_id=demo-001", status=401)
        leaked = {**self.auth, "Authorization": "Bearer private-value"}
        self.call("/api/materials?case_id=demo-001", headers=leaked, status=401)
        stats = self.call("/__test__/stats")
        self.assertEqual(stats["business_requests"], 2)
        self.assertEqual(stats["records"], [{"path": "/api/materials", "credential_leak": False},
                                               {"path": "/api/materials", "credential_leak": True}])
        self.call("/api/materials?case_id=demo-001", headers=self.auth)

    def test_idempotency_lookup_conflict_and_bad_json(self):
        data = {"operation_id": "op-1", "case_id": "demo-001", "items": ["mat-002"]}
        first = self.call("/api/supplement-requests", "POST", data, self.auth, 201)
        self.assertEqual(self.call("/api/supplement-requests", "POST", data, self.auth), first)
        self.call("/api/supplement-requests", "POST", {**data, "items": []}, self.auth, 409)
        self.assertEqual(self.call("/api/operations/op-1", headers=self.auth), first)
        self.call("/api/operations/absent", headers=self.auth, status=404)
        req = Request(self.base + "/api/supplement-requests", data=b"{", method="POST", headers=self.auth)
        try:
            response = urlopen(req)
        except HTTPError as error:
            response = error
        self.assertEqual(response.status, 400)
        self.assertEqual(json.loads(response.read())["error"], "invalid_json")

    def test_write_reply_timeout_keeps_committed_idempotent_receipt(self):
        data = {"operation_id": "delayed-op", "case_id": "demo-001", "items": ["mat-002"]}
        connection = http.client.HTTPConnection(*self.httpd.server_address, timeout=0.05)
        try:
            connection.request("POST", "/api/supplement-requests?reply_delay_ms=250",
                               body=json.dumps(data), headers={**self.auth, "Content-Type": "application/json"})
            with self.assertRaises(socket.timeout):
                connection.getresponse()
        finally:
            connection.close()

        receipt = self.call("/api/operations/delayed-op", headers=self.auth)
        self.assertEqual(receipt["status"], "accepted")
        self.assertEqual(self.call("/api/supplement-requests", "POST", data, self.auth), receipt)
        self.assertEqual(self.call("/__test__/stats")["operation_count"], 1)

    def test_invalid_reply_delay_does_not_commit_write(self):
        data = {"operation_id": "invalid-delay-op", "case_id": "demo-001", "items": []}
        result = self.call("/api/supplement-requests?reply_delay_ms=invalid", "POST",
                           data, self.auth, 400)
        self.assertEqual(result["error"], "invalid_reply_delay_ms")
        self.assertEqual(self.call("/__test__/stats")["operation_count"], 0)

    def test_concurrent_identical_operations_share_receipt(self):
        data = {"operation_id": "parallel-op", "case_id": "demo-001", "items": ["mat-002"]}
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.call("/api/supplement-requests", "POST", data,
                                                        self.auth, (200, 201)), range(8)))
        self.assertTrue(all(receipt == results[0] for receipt in results))

    def raw_post(self, path, body, headers=None, status=200):
        request = Request(self.base + path, data=body, method="POST", headers=headers or {})
        try:
            response = urlopen(request, timeout=3)
        except HTTPError as error:
            response = error
        self.assertEqual(response.status, status)
        return json.loads(response.read())

    def chunked_post(self, body, status, *, encode=False, headers=None, eof=False):
        connection = http.client.HTTPConnection(*self.httpd.server_address, timeout=3)
        try:
            connection.request("POST", "/api/supplement-requests", body=body,
                               headers={**self.auth, "Transfer-Encoding": "chunked", **(headers or {})},
                               encode_chunked=encode)
            if eof:
                connection.sock.shutdown(socket.SHUT_WR)
            response = connection.getresponse()
            raw = response.read()
            self.assertEqual(response.status, status)
            self.assertEqual(int(response.headers["Content-Length"]), len(raw))
            return json.loads(raw)
        finally:
            connection.close()

    def test_chunked_json(self):
        data = {"operation_id": "chunked-op", "case_id": "demo-001", "items": ["mat-002"]}
        raw = json.dumps(data).encode()
        receipt = self.chunked_post([raw[:13], raw[13:]], 201, encode=True)
        self.assertEqual(receipt, self.call("/api/operations/chunked-op", headers=self.auth))

    def test_invalid_chunk_framing(self):
        for wire in (b"xyz\r\n", b"-1\r\n", b"+1\r\n", b"1\n{\r\n0\r\n\r\n",
                     b"2;ext=yes\r\n{}\r\n0\r\n\r\n", b"2\r\n{}xx0\r\n\r\n",
                     b"2\r\n{}\r\n0\r\nTrailer: value\r\n\r\n"):
            with self.subTest(wire=wire):
                result = self.chunked_post(wire, 400)
                self.assertEqual(result["error"], "invalid_body_framing")

    def test_truncated_chunked_body(self):
        for wire in (b"2\r\n{", b"2\r\n{}\r", b"0\r\n", b"2\r\n{}\r\n"):
            with self.subTest(wire=wire):
                self.assertEqual(self.chunked_post(wire, 400, eof=True)["error"], "invalid_body_framing")

    def test_chunked_content_length_conflict(self):
        result = self.chunked_post(b"0\r\n\r\n", 400, headers={"Content-Length": "5"})
        self.assertEqual(result["error"], "invalid_body_framing")

    def test_chunked_size_boundary(self):
        raw = json.dumps({"operation_id": "boundary", "case_id": "demo-001", "items": []}).encode()
        raw += b" " * (64 * 1024 - len(raw))
        self.chunked_post([raw[:32768], raw[32768:]], 201, encode=True)
        self.chunked_post([raw[:32768], raw[32768:], b" "], 413, encode=True)

    def test_incomplete_chunk_times_out(self):
        result = self.chunked_post(b"2\r\n{", 400)
        self.assertEqual(result["error"], "request_body_timeout")

    def test_bad_json_counts_as_business_received(self):
        self.raw_post("/api/supplement-requests", b"{", self.auth, 400)
        self.chunked_post([b"{"], 400, encode=True)
        stats = self.call("/__test__/stats")
        self.assertEqual(stats["business_requests"], 2)
        self.assertEqual(stats["records"], [{"path": "/api/supplement-requests", "credential_leak": False}] * 2)

    def test_post_credentials_checked_before_parsing(self):
        self.assertEqual(self.raw_post("/api/supplement-requests", b"{", status=401)["error"],
                         "invalid_system_credential")
        self.assertEqual(self.raw_post("/api/supplement-requests", b"{",
                                      {**self.auth, "Authorization": "Bearer synthetic"}, 401)["error"],
                         "employee_credential_leak")
        self.assertEqual(self.call("/__test__/stats")["business_requests"], 2)

    def test_request_id_is_recorded_only_after_system_auth(self):
        request_id = "00000000-0000-4000-8000-000000000001"
        self.call(
            "/api/materials?case_id=demo-001",
            headers={**self.auth, "X-Request-ID": request_id},
        )
        self.call(
            "/api/materials?case_id=demo-001",
            headers={
                "X-System-Code": "mvp-platform",
                "X-System-Credential": "wrong",
                "X-Request-ID": request_id,
            },
            status=401,
        )
        self.call(
            "/api/materials?case_id=demo-001",
            headers={
                **self.auth,
                "Authorization": "Bearer synthetic",
                "X-Request-ID": request_id,
            },
            status=401,
        )

        records = self.call("/__test__/stats")["records"]
        self.assertEqual(records[0], {
            "path": "/api/materials",
            "credential_leak": False,
            "request_id": request_id,
        })
        self.assertEqual(
            records[1:],
            [
                {"path": "/api/materials", "credential_leak": False},
                {"path": "/api/materials", "credential_leak": True},
            ],
        )


class ObjectAclFixtureTests(HTTPFixtureTestCase):
    object_acl = {
        "user-a": {"demo-001"},
        "user-b": {"demo-001", "demo-002"},
    }

    def principal_auth(self, principal):
        return {**self.auth, "X-Mvp-User": principal}

    def test_requires_known_principal_and_enforces_user_a_cases(self):
        user_a = self.principal_auth("user-a")
        self.call("/api/materials?case_id=demo-001", headers=self.auth, status=403)
        self.call("/api/materials?case_id=demo-001",
                  headers=self.principal_auth("unknown"), status=403)
        self.call("/api/materials?case_id=demo-001", headers=user_a)
        self.call("/api/materials?case_id=demo-002", headers=user_a, status=403)

        denied = {"operation_id": "denied-demo-002", "case_id": "demo-002", "items": ["mat-002"]}
        self.call("/api/supplement-requests", "POST", denied, user_a, 403)
        self.assertEqual(self.call("/__test__/stats")["operation_count"], 0)

        operation = {"operation_id": "allowed-demo-001", "case_id": "demo-001",
                     "items": ["mat-002"]}
        receipt = self.call("/api/supplement-requests", "POST", operation, user_a, 201)
        self.assertEqual(self.call("/api/supplement-requests", "POST", operation, user_a), receipt)

    def test_user_b_can_access_both_configured_cases(self):
        user_b = self.principal_auth("user-b")
        self.call("/api/materials?case_id=demo-001", headers=user_b)
        self.assertEqual(self.call("/api/supplement-status?case_id=demo-002", headers=user_b),
                         {"case_id": "demo-002", "status": "awaiting_supplement"})
        for operation_id, case_id in (("user-b-demo-001", "demo-001"),
                                      ("user-b-demo-002", "demo-002")):
            receipt = self.call("/api/supplement-requests", "POST",
                                {"operation_id": operation_id, "case_id": case_id,
                                 "items": ["mat-002"]}, user_b, 201)
            self.assertEqual(self.call("/api/operations/" + operation_id, headers=user_b), receipt)

    def test_receipt_lookup_uses_stored_case_and_denial_creates_no_operation(self):
        user_a = self.principal_auth("user-a")
        user_b = self.principal_auth("user-b")
        operation = {"operation_id": "demo-002-receipt", "case_id": "demo-002",
                     "items": ["mat-002"]}
        self.call("/api/supplement-requests", "POST", operation, user_b, 201)
        self.call("/api/operations/demo-002-receipt", headers=user_a, status=403)
        self.call("/api/operations/unknown-operation", headers=user_a, status=404)

        before = self.call("/__test__/stats")["operation_count"]
        self.call("/api/supplement-requests", "POST",
                  {"operation_id": "denied-write", "case_id": "demo-002", "items": []},
                  user_a, 403)
        self.assertEqual(self.call("/__test__/stats")["operation_count"], before)

    def test_verified_user_is_recorded_only_after_system_auth(self):
        invalid = {"X-Mvp-User": "user-a"}
        self.call("/api/materials?case_id=demo-001", headers=invalid, status=401)
        self.call("/api/materials?case_id=demo-001", headers=self.principal_auth("user-a"))
        records = self.call("/__test__/stats")["records"]
        self.assertNotIn("verified_user", records[0])
        self.assertEqual(records[1]["verified_user"], "user-a")

    def test_malformed_object_acl_fails_loading(self):
        malformed = ("[]", "{", '{"user-a":"demo-001"}',
                     '{"user-a":["demo-001",1]}', '{"":["demo-001"]}')
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "object-acl.json")
            for raw in malformed:
                with self.subTest(raw=raw), open(path, "w", encoding="utf-8") as policy_file:
                    policy_file.write(raw)
                with self.assertRaises(ValueError):
                    server.load_object_acl(path)


if __name__ == "__main__":
    unittest.main()
