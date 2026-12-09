"""Local synthetic regression tests; no production files or network used."""
import gzip
import importlib.util
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch
import ntis_queue as q

LIVE_SCHEMA='''CREATE TABLE processed_payloads(digest TEXT PRIMARY KEY,received INTEGER,kind TEXT);
CREATE TABLE processing_errors(digest TEXT PRIMARY KEY,reason TEXT);
CREATE TABLE vms_processed(digest TEXT PRIMARY KEY,error TEXT);
CREATE TABLE effects(digest TEXT PRIMARY KEY,kind TEXT);'''

class QueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.data=Path(self.tmp.name)
        self.inbox=sqlite3.connect(self.data/'inbox.sqlite3')
        self.inbox.execute('CREATE TABLE inbox(digest TEXT PRIMARY KEY,received INTEGER NOT NULL,payload BLOB NOT NULL)')
        self.live=sqlite3.connect(self.data/'live.sqlite3')
        self.live.executescript(LIVE_SCHEMA)
    def tearDown(self):
        self.inbox.close(); self.live.close(); self.tmp.cleanup()
    def add(self,d,r,kind=None,raw=None):
        with self.inbox:
            self.inbox.execute('INSERT INTO inbox VALUES (?,?,?)',(d,r,gzip.compress(raw or d.encode())))
            if kind is not None: q.classify(self.inbox,d,kind)
    def seed(self):
        while q.seed_step(self.inbox,self.live,2): pass
    def test_seed_and_retention(self):
        for d in ('a','b','c','d'): self.add(d,1)
        with self.live:
            self.live.execute("INSERT INTO processed_payloads VALUES ('a',1,'SituationPublication'),('b',1,'VmsPublication')")
            self.live.execute("INSERT INTO processing_errors VALUES ('d','ValueError')")
        q.initialise(self.inbox)
        self.add('e',2,'VmsPublication')
        self.seed()
        self.assertEqual(dict(self.inbox.execute('SELECT digest,status FROM ntis_work')),dict(a='done',b='pending',c='pending',d='error',e='pending'))
        with self.inbox: self.inbox.execute(q.RETENTION_SQL,(100,))
        self.assertEqual({r[0] for r in self.inbox.execute('SELECT digest FROM inbox')},{'b','c','d','e'})
        self.assertEqual(q.pending(self.inbox,'VmsPublication',10),[('b',1,'VmsPublication'),('e',2,'VmsPublication')])
    def test_atomic_ingest(self):
        q.initialise(self.inbox)
        try:
            with self.inbox:
                self.inbox.execute('INSERT INTO inbox VALUES (?,?,?)',('x',1,b'x'))
                q.classify(self.inbox,'x','VmsPublication')
                raise RuntimeError('rollback')
        except RuntimeError: pass
        self.assertEqual(self.inbox.execute('SELECT COUNT(*) FROM ntis_work').fetchone()[0],0)
        self.assertEqual(self.inbox.execute('SELECT COUNT(*) FROM inbox').fetchone()[0],0)
    def test_health_gate(self):
        q.initialise(self.inbox); (self.data/'ntis-queue.enabled').touch()
        def feeds(): return {k:{'fresh':True,'max_age_seconds':age} for k,age in [('events',900),('signals',180),('fused',180)]}
        self.add('a',10,'VmsPublication')
        f=feeds(); q.gate_health(self.data,f,1000); self.assertFalse(f['events']['fresh'])
        self.seed(); f=feeds(); q.gate_health(self.data,f,1000)
        self.assertTrue(f['events']['fresh']); self.assertFalse(f['signals']['fresh']); self.assertFalse(f['fused']['fresh'])
        self.add('b',10); f=feeds(); q.gate_health(self.data,f,1000); self.assertFalse(f['events']['fresh'])
    def test_worker_replay_and_savepoint(self):
        q.initialise(self.inbox)
        self.add('a',1,'SituationPublication'); self.add('b',2,'VmsPublication'); self.add('bad',3,'VmsPublication'); self.add('c',4)
        calls=[]
        def event(db,digest,received,raw):
            calls.append(('event',digest)); db.execute('INSERT INTO effects VALUES (?,?)',(digest,'event')); return 'SituationPublication'
        def vms(db,raw,received):
            digest=raw.decode(); calls.append(('vms',digest)); db.execute('INSERT INTO effects VALUES (?,?)',(digest,'vms'))
            if digest=='bad': raise ValueError('fixture')
        stubs={'ntis_processor':types.SimpleNamespace(process=event),'ntis_vms':types.SimpleNamespace(process=vms),'ntis_resolve':types.SimpleNamespace(ReferenceResolver=None),'receiver':types.SimpleNamespace(RETENTION=172800)}
        spec=importlib.util.spec_from_file_location('ntis_queue_processor_test',Path(__file__).with_name('ntis_queue_processor.py'))
        worker=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,stubs): spec.loader.exec_module(worker)
        rows=self.inbox.execute('SELECT digest,received,kind FROM ntis_work ORDER BY received').fetchall()
        self.assertEqual(worker.process_batch(self.inbox,self.live,rows),(4,1))
        self.assertEqual(calls,[('event','a'),('vms','b'),('vms','bad'),('event','c')])
        self.assertEqual({r[0] for r in self.live.execute('SELECT digest FROM effects')},{'a','b','c'})
        self.assertEqual(dict(self.inbox.execute('SELECT digest,status FROM ntis_work')),dict(a='done',b='done',bad='error',c='done'))
        # Simulate a crash after the live commit but before queue acknowledgement.
        with self.inbox: self.inbox.execute("UPDATE ntis_work SET status='pending'")
        worker.process_batch(self.inbox,self.live,rows)
        self.assertEqual(len(calls),4)
        self.assertEqual(dict(self.inbox.execute('SELECT digest,status FROM ntis_work')),dict(a='done',b='done',bad='error',c='done'))

if __name__=='__main__': unittest.main(verbosity=2)
