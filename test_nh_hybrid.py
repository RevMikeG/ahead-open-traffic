import unittest, tempfile, pathlib, json
from nh_worker import connect
from nh_hybrid import setup,apply,report
class Test(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=connect(pathlib.Path(self.tmp.name)/'test.sqlite'); setup(self.db)
    def tearDown(self): self.db.close(); self.tmp.cleanup()
    def put(self,rows,delta=False,t=100): return apply(self.db,'dvms',rows,t,t,1,{},delta,t)
    def get(self,table): return {i:json.loads(b) for i,b in self.db.execute('SELECT id,body FROM '+table)}
    def test_empty_delta(self):
        self.put({'x':{'messages':['hello']}}); self.put({},True,110); self.assertEqual(self.get('records'),self.get('shadow_records'))
    def test_clearance(self):
        self.put({'x':{'messages':['hello']}}); self.put({'x':{'messages':[]}},True,110); self.assertEqual(self.get('shadow_records')['x']['messages'],[]); self.assertEqual(self.get('records')['x']['messages'],['hello'])
    def test_reconcile(self):
        self.put({'x':{'messages':['hello']}}); self.put({},True,110); d=self.put({'x':{'messages':[]}},False,120); self.assertEqual(d['possible_missed_clearances'],1); self.assertEqual(self.get('records'),self.get('shadow_records'))
    def test_no_baseline(self):
        with self.assertRaises(ValueError): self.put({},True)
    def test_regressed(self):
        self.put({'x':{}}); self.put({},True,110)
        with self.assertRaises(ValueError): self.put({},True,105)
    def test_privacy(self):
        d=report(self.db); self.assertTrue(d['private']); self.assertFalse(d['navigation_eligible']); self.assertFalse(d['redistribution_allowed'])
    def test_absent(self):
        self.put({'x':{}}); d=self.put({},False,120); self.assertEqual(d['extra'],1); self.assertEqual(self.get('records'),{})
if __name__=='__main__': unittest.main()
