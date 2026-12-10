import unittest
import tempfile
import json
from pathlib import Path
from datetime import datetime, timezone
from public_feed import load_snapshot

class FeedTests(unittest.TestCase):
    def test_fresh_and_stale(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            doc={'schema_version':1,'country':'FI','generated_at':'2026-12-03T09:00:00+00:00','expires_at':'2026-12-03T09:15:00+00:00','incidents':[]}
            (p/'FI.json').write_text(json.dumps(doc))
            self.assertEqual(json.loads(load_snapshot(p,'FI',datetime(2026,12,3,9,5,tzinfo=timezone.utc))),doc)
            with self.assertRaises(ValueError):
                load_snapshot(p,'FI',datetime(2026,12,3,9,16,tzinfo=timezone.utc))
            with self.assertRaises(ValueError):
                load_snapshot(p,'DE',datetime(2026,12,3,9,5,tzinfo=timezone.utc))


class StreetManagerGatewayTests(unittest.TestCase):
    def test_auth_bounds_and_proxy(self):
        from public_feed import handler
        from http.server import HTTPServer
        from http.client import HTTPConnection
        from threading import Thread
        from unittest.mock import patch, MagicMock

        doc={"source":"street_manager","navigation_eligible":False,
             "type":"FeatureCollection","features":[]}
        with tempfile.TemporaryDirectory() as d:
            server=HTTPServer(("127.0.0.1",0),
                              handler(Path(d),["FI"],("id","secret"),True))
            worker=Thread(target=server.serve_forever,daemon=True)
            worker.start()
            def get(query,auth=True):
                conn=HTTPConnection("127.0.0.1",server.server_port,timeout=5)
                try:
                    headers={"CF-Access-Client-Id":"id",
                             "CF-Access-Client-Secret":"secret"} if auth else {}
                    conn.request("GET","/v1/countries/GB.streetmanager.json"+query,
                                 headers=headers)
                    response=conn.getresponse()
                    return response.status,response.read()
                finally:
                    conn.close()
            try:
                self.assertEqual(get("?bbox=-2,53,-1,54",False)[0],403)
                for query in ("","?bbox=nan,53,-1,54","?bbox=-4,53,-1,54",
                              "?bbox=-2,53,-1,54&limit=99999",
                              "?bbox=-2,53,-1,54&bbox=-2,53,-1,54"):
                    self.assertEqual(get(query)[0],400)
                with patch("public_feed.http.client.HTTPConnection") as mock:
                    # The local test client was imported before patching.
                    upstream=mock.return_value
                    response=MagicMock(status=200)
                    response.getheader.return_value=None
                    response.read.return_value=json.dumps(doc).encode()
                    upstream.getresponse.return_value=response
                    status,body=get("?bbox=-2,53,-1,54")
                    self.assertEqual(status,200)
                    self.assertEqual(json.loads(body),doc)
                    mock.assert_called_once_with("127.0.0.1",8770,timeout=10)
                    upstream.request.assert_called_once_with(
                        "GET","/v1/roadworks?bbox=-2.00000000,53.00000000,-1.00000000,54.00000000&limit=2000")
                    response.read.return_value=b'{"source":"other","navigation_eligible":false}'
                    self.assertEqual(get("?bbox=-2,53,-1,54")[0],503)
            finally:
                server.shutdown()
                server.server_close()
                worker.join(timeout=5)
