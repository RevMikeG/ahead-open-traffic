import unittest, tempfile, json, time, threading, urllib.request, urllib.error, gzip
from pathlib import Path
from http.server import HTTPServer
from nh_worker import connect
from nh_compact import bbox, overlaps, compact, mobile_document, CompactHandler, PREFIX
B=(-3,53,-1,54)
R=PREFIX+'mobile.vms.json'
class Tests(unittest.TestCase):
    def test_bbox(self):
        self.assertEqual(bbox('bbox=-3,53,-1,54'),B)
        for q in ('','bbox=nan,53,-1,54','bbox=-3,54,-1,53','bbox=-10,53,-1,54','bbox=-3,53,-1,54&x=1'):
            with self.assertRaises(ValueError): bbox(q)
    def test_crossing(self): self.assertTrue(overlaps({'type':'LineString','coordinates':[[-4,53.5],[0,53.5]]},B))
    def test_outside(self): self.assertFalse(overlaps({'type':'Point','coordinates':[0,53.5]},B))
    def test_blank(self): self.assertIsNone(compact('dvms',{'working_status':'working','messages':[]},B,1000))
    def test_expired(self): self.assertIsNone(compact('closures-unplanned',{'status':'active','start':1,'end':999},B,1000))
    def test_zero_speed(self): self.assertIsNone(compact('speed-unplanned',{'status':'active','start':1,'speed_mph':0},B,1000))
    def test_mandatory_advisory(self):
        r={'status':'active','start':1,'speed_mph':40,'compliance':'advisory','locations':[{'geometry':{'type':'LineString','coordinates':[[-2,53.1],[-2,53.2]]}}]}
        self.assertEqual(compact('speed-unplanned',r,B,1000)['compliance'],'advisory')
    def test_http(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'db'; db=connect(path); now=time.time()
            with db:
                db.execute('INSERT INTO datasets VALUES(?,?,?,?,?,?,?)',('dvms',now-2,now-1,now-2,1,1,'{}'))
                db.execute('INSERT INTO records VALUES(?,?,?)',('dvms','a',json.dumps({'id':'a','working_status':'working','coordinates':[-2,53.5],'messages':[{'pages':[['TEST']]}]})))
            server=HTTPServer(('127.0.0.1',0),CompactHandler); server.database=path
            thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
            url=f'http://127.0.0.1:{server.server_port}'+R+'?bbox=-3,53,-1,54'
            try:
                headers={'Accept-Encoding':'gzip'}
                with urllib.request.urlopen(urllib.request.Request(url,headers=headers)) as res:
                    d=json.loads(gzip.decompress(res.read())); tag=res.headers['ETag']; self.assertFalse(d['navigation_eligible']); self.assertEqual(d['datasets']['dvms']['records'],1)
                headers['If-None-Match']=tag
                with self.assertRaises(urllib.error.HTTPError) as cm: urllib.request.urlopen(urllib.request.Request(url,headers=headers))
                self.assertEqual(cm.exception.code,304); cm.exception.close()
                with db: db.execute('UPDATE datasets SET publication=?',(now-500,))
                with self.assertRaises(urllib.error.HTTPError) as cm: urllib.request.urlopen(urllib.request.Request(url,headers=headers))
                self.assertEqual(cm.exception.code,503); self.assertEqual(json.loads(gzip.decompress(cm.exception.read()))['datasets']['dvms']['items'],[]); cm.exception.close()
            finally: server.shutdown(); server.server_close(); thread.join(); db.close()
if __name__=='__main__': unittest.main()
