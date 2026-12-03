import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import json, gzip
from providers.finland import normalise, read_payload
from io import BytesIO
from collector import publish

NOW = datetime(2026,12,3,8,tzinfo=timezone.utc)
def sample(start='2026-12-03T07:00:00Z', end='2026-12-03T09:00:00Z'):
    return {'type':'FeatureCollection','features':[{'geometry':{'type':'Point','coordinates':[25.5,65.0]},'properties':{'situationId':'test','announcements':[{'language':'fi','title':'Test','timeAndDuration':{'startTime':start,'endTime':end}}]}}]}

class Tests(unittest.TestCase):
    def test_active(self):
        items = normalise(sample(),'incident',NOW)
        self.assertEqual(len(items),1)
        self.assertEqual(items[0]['geometry']['coordinates'],[25.5,65.0])
        self.assertEqual(items[0]['license'],'CC-BY-4.0')
    def test_expired(self):
        self.assertEqual(normalise(sample(end='2026-12-03T08:00:00Z'),'incident',NOW),[])
    def test_future(self):
        self.assertEqual(normalise(sample(start='2026-12-03T08:01:00Z'),'incident',NOW),[])
    def test_unknown_geometry(self):
        s=sample();s['features'][0]['geometry']=None
        self.assertEqual(normalise(s,'incident',NOW),[])
    def test_invalid_payload(self):
        with self.assertRaises(ValueError): normalise({},'incident',NOW)
    def test_publish(self):
        with TemporaryDirectory() as d:
            p=Path(d);publish(p,'FI',[],NOW)
            self.assertEqual(json.loads(gzip.decompress((p/'FI.json.gz').read_bytes())),json.loads((p/'FI.json').read_bytes()))

    def test_gzip_response(self):
        class Response(BytesIO):
            headers = {'Content-Encoding': 'gzip'}
        self.assertEqual(read_payload(Response(gzip.compress(b'{"features":[]}'))), b'{"features":[]}')

    def test_uncompressed_response(self):
        class Response(BytesIO):
            headers = {}
        self.assertEqual(read_payload(Response(b'{}')), b'{}')
