import unittest,tempfile,json
from pathlib import Path
from nh_worker import connect
from nh_read_api import document,PREFIX,HEALTH
class TestRead(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.path=Path(self.tmp.name)/'db'; self.db=connect(self.path)
        with self.db:
            self.db.execute('INSERT INTO datasets VALUES(?,?,?,?,?,?,?)',('dvms',950,990,960,5,1,'{}'))
            self.db.execute('INSERT INTO records VALUES(?,?,?)',('dvms','a',json.dumps({'id':'a','messages':[]})))
            self.db.execute('CREATE TABLE shadow_records(dataset,id,body)'); self.db.execute("INSERT INTO shadow_records VALUES('dvms','a','{}')")
    def tearDown(self): self.db.close(); self.tmp.cleanup()
    def get(self,now=1000): return document(self.path,PREFIX+'vms.json',now)
    def test_authoritative(self):
        code,d=self.get(); self.assertEqual(code,200); self.assertEqual(d['datasets']['dvms']['items'],[{'id':'a','messages':[]}]); self.assertFalse(d['navigation_eligible']); self.assertFalse(d['redistribution_allowed'])
    def test_source_age(self): self.assertEqual(self.get()[1]['datasets']['dvms']['age_seconds'],40)
    def test_stale(self):
        code,d=self.get(1200); self.assertEqual(code,503); self.assertEqual(d['datasets']['dvms']['items'],[])
    def test_failure(self):
        with self.db: self.db.execute("INSERT INTO failures VALUES('dvms',995,'error')")
        self.assertEqual(self.get()[0],503)
    def test_missing(self): self.assertEqual(document(self.path,PREFIX+'speeds.json',1000)[0],503)
    def test_count(self):
        with self.db: self.db.execute("UPDATE datasets SET count=2 WHERE name='dvms'")
        self.assertEqual(self.get()[0],503)
    def test_health(self):
        code,d=document(self.path,HEALTH,1000); self.assertEqual(len(d['datasets']),8); self.assertNotIn('items',d['datasets']['dvms'])
if __name__=='__main__': unittest.main()
