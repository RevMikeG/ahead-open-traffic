"""Local-only HTTP regression tests; no upstream requests or real credentials."""
import gzip
import json
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
from http.server import HTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from public_feed import handler
from transport_gateway import CAPABILITIES

AUTH = {"CF-Access-Client-Id": "test-id", "CF-Access-Client-Secret": "test-secret"}

class TransportGatewayTests(unittest.TestCase):
    @contextmanager
    def server(self, **kwargs):
        with tempfile.TemporaryDirectory() as directory:
            now = datetime.now(timezone.utc)
            (Path(directory) / "FI.json").write_text(json.dumps({
                "schema_version": 1, "country": "FI",
                "generated_at": (now - timedelta(seconds=10)).isoformat(),
                "expires_at": (now + timedelta(minutes=5)).isoformat(),
                "incidents": []
            }))
            http = HTTPServer(("127.0.0.1", 0), handler(Path(directory), ["FI"], **kwargs))
            worker = Thread(target=http.serve_forever, daemon=True)
            worker.start()
            def get(path=CAPABILITIES, headers=None, duplicate=False):
                conn = HTTPConnection("127.0.0.1", http.server_port, timeout=5)
                try:
                    if duplicate:
                        conn.putrequest("GET", path)
                        for key, val in AUTH.items():
                            conn.putheader(key, val)
                        conn.putheader("CF-Access-Client-Id", "test-id")
                        conn.endheaders()
                    else:
                        conn.request("GET", path, headers=headers or {})
                    response = conn.getresponse()
                    return response.status, dict(response.getheaders()), response.read()
                finally:
                    conn.close()
            try:
                yield get
            finally:
                http.shutdown()
                http.server_close()
                worker.join(timeout=5)

    def test_disabled_and_existing_traffic(self):
        with self.server(credentials=("test-id", "test-secret")) as get:
            self.assertEqual(get()[0], 404)
            self.assertEqual(get(headers=AUTH)[0], 404)
            self.assertEqual(get("/v1/countries/FI.json")[0], 403)
            status, _, body = get("/v1/countries/FI.json", AUTH)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["country"], "FI")

    def test_missing_wrong_and_duplicate_credentials(self):
        with self.server(credentials=("test-id", "test-secret"), enable_transport=True) as get:
            for headers in ({}, {"CF-Access-Client-Id": "test-id"},
                            {**AUTH, "CF-Access-Client-Secret": "wrong"},
                            {**AUTH, "CF-Access-Client-Id": "wrong"}):
                self.assertEqual(get(headers=headers)[0], 403)
            self.assertEqual(get(duplicate=True)[0], 403)
            self.assertEqual(get("/v1/countries/FI.json", AUTH)[0], 200)

    def test_no_auth_configuration_fails_closed(self):
        with self.server(enable_transport=True) as get:
            self.assertEqual(get(headers=AUTH)[0], 403)

    def test_capabilities_and_gzip(self):
        with self.server(credentials=("test-id", "test-secret"), enable_transport=True) as get:
            status, headers, raw = get(headers={**AUTH, "Accept-Encoding": "gzip"})
            self.assertEqual(status, 200)
            self.assertEqual(headers["Content-Encoding"], "gzip")
            self.assertIn("no-store", headers["Cache-Control"])
            doc = json.loads(gzip.decompress(raw))
            self.assertEqual(doc["schema_version"], 1)
            self.assertIs(doc["private"], True)
            self.assertEqual(set(doc["providers"]), {"darwin", "bods", "network_rail"})
            for provider in doc["providers"].values():
                self.assertEqual(provider, {"available": False, "status": "not_implemented"})

    def test_unknown_paths_and_queries(self):
        with self.server(credentials=("test-id", "test-secret"), enable_transport=True) as get:
            for path in ("/v1/transport/unknown", "/v1/transport/darwin", "/v1/transport/../ntis"):
                self.assertEqual(get(path, AUTH)[0], 404)
            for path in (CAPABILITIES + "?key=unexpected", CAPABILITIES + "#fragment",
                         "http://example.invalid" + CAPABILITIES):
                self.assertEqual(get(path, AUTH)[0], 400)

    def test_tunnel_requires_explicit_owner_verification(self):
        with self.server(trusted_tunnel=True, enable_transport=True) as get:
            with patch.dict("os.environ", {"AHEAD_TRANSPORT_OWNER_ACCESS_VERIFIED": "0"}):
                self.assertEqual(get()[0], 403)
                self.assertEqual(get(headers=AUTH)[0], 403)
            with patch.dict("os.environ", {"AHEAD_TRANSPORT_OWNER_ACCESS_VERIFIED": "1"}):
                # Local origin is trusted only after external Access policy verification.
                self.assertEqual(get()[0], 200)
                self.assertEqual(get("/v1/countries/FI.json")[0], 200)

if __name__ == "__main__":
    unittest.main()
