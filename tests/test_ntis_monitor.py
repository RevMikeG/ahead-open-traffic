import json
import tempfile
import unittest
from pathlib import Path
from ntis_monitor import Monitor

class MonitorTests(unittest.TestCase):
    def test_counts_and_duplicates(self):
        with tempfile.TemporaryDirectory() as d:
            m = Monitor(Path(d)/'health.json')
            m.record(200,'VmsPublication',True,100)
            m.record(200,'VmsPublication',False,90)
            m.record(413)
            m.record(401)
            m.record(200,'arbitrary-user-input',True)
            m.flush()
            data = json.loads(m.path.read_text())
            self.assertEqual(data['http_responses'],{'200':3,'413':1,'401':1})
            self.assertEqual(data['feeds']['VmsPublication']['duplicate'],1)
            self.assertEqual(data['feeds']['VmsPublication']['latest_publication'],100)
            self.assertIn('unidentified',data['feeds'])
            self.assertNotIn('arbitrary-user-input',data['feeds'])
