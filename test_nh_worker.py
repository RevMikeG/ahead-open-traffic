import copy, sqlite3, tempfile, time, unittest
from pathlib import Path
from datetime import datetime,timezone
from nh_worker import connect,collect,health,parameters

class Fake:
    def __init__(self,pages): self.payloads=pages
    def pages(self,*args):
        for p in self.payloads:
            if isinstance(p,Exception): raise p
            yield p

def page(text='QUEUE', ident='signs/M1-test'):
    return {'publicationTime':datetime.now(timezone.utc).isoformat(),'headerInformation':{'informationStatus':'real','confidentiality':'noRestriction'},'vmsControllerStatus':[{'vmsControllerReference':{'idG':ident},'vmsStatus':[{'vmsIndex':0,'vmsStatus':{'workingStatus':'working ','vmsMessage':[{'messageIndex':0,'vmsMessage':{'displayAreaSettings':[{'displayAreaIndex':0,'displayAreaSettings':{'vmsTextDisplay':{'textLine':[{'lineIndex':0,'textLine':{'textLine':text}}]}}}]}}]}}]}]}

class Tests(unittest.TestCase):
    def setUp(self): self.tmp=tempfile.TemporaryDirectory(); self.db=connect(Path(self.tmp.name)/'test.db')
    def tearDown(self): self.db.close(); self.tmp.cleanup()
    def rows(self): return self.db.execute('SELECT body FROM records').fetchall()
    def test_identical(self):
        p=page(); self.assertEqual(collect(self.db,Fake([p,p]),'dvms'),(2,1))
    def test_conflict_preserves(self):
        collect(self.db,Fake([page()]),'dvms'); before=self.rows()
        with self.assertRaises(ValueError): collect(self.db,Fake([page('A'),page('B')]),'dvms')
        self.assertEqual(before,self.rows())
    def test_partial_preserves(self):
        collect(self.db,Fake([page()]),'dvms'); before=self.rows()
        with self.assertRaises(OSError): collect(self.db,Fake([page('NEW'),OSError()]),'dvms')
        self.assertEqual(before,self.rows())
    def test_clear(self):
        collect(self.db,Fake([page()]),'dvms'); collect(self.db,Fake([page('')]),'dvms'); self.assertIn('"messages":[]',self.rows()[0][0])
    def test_missing_removed(self):
        collect(self.db,Fake([page()]),'dvms'); collect(self.db,Fake([page(ident='other')]),'dvms'); self.assertEqual(len(self.rows()),1); self.assertIn('other',self.rows()[0][0])
    def test_health(self):
        collect(self.db,Fake([page()]),'dvms'); self.assertEqual(health(self.db)['datasets']['dvms']['status'],'fresh'); self.assertEqual(health(self.db,time.time()+181)['datasets']['dvms']['status'],'stale'); self.assertFalse(health(self.db)['navigation_eligible'])
    def test_restricted(self):
        p=page(); p['headerInformation']['informationStatus']='test'
        with self.assertRaises(ValueError): collect(self.db,Fake([p]),'dvms')
    def test_window(self):
        p=parameters('speed-unplanned',datetime(2026,12,9,19,tzinfo=timezone.utc)); self.assertEqual(p['startDateTime'],'2026-12-08T19:00:00')
if __name__=='__main__': unittest.main()
