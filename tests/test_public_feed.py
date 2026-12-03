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
