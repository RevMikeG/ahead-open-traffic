import unittest
from unittest.mock import patch
from collections import namedtuple
import tempfile
from pathlib import Path
import sqlite3
import hashlib
from contextlib import closing
from receiver import validate, store, handler, RETENTION
import gzip
import base64
import http.client
from threading import Thread
from server import BoundedServer

XML = b'<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body><d2LogicalModel xmlns="http://datex2.eu/schema/2/2_0"/></soap:Body></soap:Envelope>'

class ReceiverTests(unittest.TestCase):
    def setUp(self):
        usage = namedtuple('Usage', 'total used free')
        self.usage = usage
        patcher = patch('receiver.shutil.disk_usage', return_value=usage(100*1024**3, 1*1024**3, 99*1024**3))
        self.disk = patcher.start()
        self.addCleanup(patcher.stop)

    def test_low_disk_rejects_new_payload(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'inbox.sqlite3'
            self.disk.return_value = self.usage(100*1024**3, 80*1024**3, 20*1024**3)
            with self.assertRaisesRegex(OSError, 'Minimum free disk'):
                store(path, XML)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM inbox').fetchone()[0], 0)

    def test_capacity_preserves_existing_payload(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'inbox.sqlite3'
            store(path, XML)
            with patch('receiver.MAX_BYTES', 1):
                self.assertFalse(store(path, XML))
                with self.assertRaisesRegex(OSError, 'Inbox capacity'):
                    store(path, XML + b' ')
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM inbox').fetchone()[0], 1)

    def test_soap(self):
        validate(XML)

    def test_html(self):
        with self.assertRaises(ValueError):
            validate(b'<html/>')

    def test_entity(self):
        with self.assertRaises(ValueError):
            validate(b'<!DOCTYPE d2LogicalModel [<!ENTITY a "test">]><d2LogicalModel>&a;</d2LogicalModel>')

    def test_store_deduplicates(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'inbox.sqlite3'
            self.assertTrue(store(path, XML, now=100))
            self.assertFalse(store(path, XML, now=101))
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM inbox').fetchone()[0],1)

    def test_retention(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'inbox.sqlite3'
            self.assertTrue(store(path, XML, now=100))
            self.assertTrue(store(path, XML+b' ', now=100))
            self.assertTrue(store(path, XML+b'  ', now=100))
            # Retention must not discard pending or failed work.
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE ntis_work SET status='done' WHERE digest=?",
                           (hashlib.sha256(XML).hexdigest(),))
                db.execute("UPDATE ntis_work SET status='error' WHERE digest=?",
                           (hashlib.sha256(XML+b'  ').hexdigest(),))
            self.assertTrue(store(path, XML, now=100+RETENTION+1))
            self.assertFalse(store(path, XML+b' ', now=100+RETENTION+1))
            self.assertFalse(store(path, XML+b'  ', now=100+RETENTION+1))
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(dict(db.execute(
                    'SELECT status,COUNT(*) FROM ntis_work GROUP BY status'
                )), {'pending': 2, 'error': 1})
                self.assertEqual(db.execute('SELECT COUNT(*) FROM inbox').fetchone()[0], 3)
                self.assertEqual(db.execute('SELECT received FROM inbox WHERE digest=?',
                    (hashlib.sha256(XML).hexdigest(),)).fetchone()[0], 100+RETENTION+1)

    def test_wire_and_decoded_limits(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'inbox.sqlite3'
            with patch('receiver.LIMIT', 512), patch('receiver.DECODED_LIMIT', 512), patch('receiver.SMALL_LIMIT', 128):
                with BoundedServer(('127.0.0.1',0),handler(path,'test','secret')) as server:
                    worker=Thread(target=server.serve_forever,daemon=True)
                    worker.start()
                    def post(body, encoding='identity'):
                        conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
                        try:
                            conn.request('POST','/ingest/national-highways',body,{
                                'Authorization':'Basic '+base64.b64encode(b'test:secret').decode(),
                                'Content-Encoding':encoding})
                            response=conn.getresponse()
                            response.read()
                            return response.status
                        finally:
                            conn.close()
                    try:
                        self.assertEqual(post(b'x'*513),413)
                        self.assertEqual(post(gzip.compress(XML+b' '*600),'gzip'),413)
                        self.assertEqual(post(gzip.compress(XML),'gzip'),200)
                        self.assertEqual(post(XML+b' '),200)
                    finally:
                        server.shutdown()
                        worker.join()

    def test_chunked_gzip_ack_and_keepalive(self):
        from xml.etree import ElementTree as ET
        from ntis_monitor import Monitor
        keepalive = (b'<d2LogicalModel><exchange><supplierIdentification>'
                     b'<country>gb</country><nationalIdentifier>NTIS</nationalIdentifier>'
                     b'</supplierIdentification></exchange></d2LogicalModel>')
        event = (b'<d2LogicalModel xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
                 b'<payloadPublication xsi:type="SituationPublication">'
                 b'<feedType>Event Data - Full Refresh</feedType>'
                 b'</payloadPublication></d2LogicalModel>')
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'inbox.sqlite3'
            monitor=Monitor(Path(d)/'health.json')
            with BoundedServer(('127.0.0.1',0),handler(path,'test','secret',monitor)) as server:
                worker=Thread(target=server.serve_forever,daemon=True)
                worker.start()
                def post(body, extra=None):
                    conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
                    try:
                        headers={'Authorization':'Basic '+base64.b64encode(b'test:secret').decode(),
                                 'Content-Encoding':'gzip','Transfer-Encoding':'chunked'}
                        headers.update(extra or {})
                        packed=gzip.compress(body)
                        conn.request('POST','/ingest/national-highways',
                                     [packed[:7],packed[7:]],headers,encode_chunked=True)
                        response=conn.getresponse()
                        return response.status,response.read()
                    finally:
                        conn.close()
                try:
                    status,body=post(keepalive)
                    self.assertEqual(status,200)
                    root=ET.fromstring(body)
                    self.assertEqual(root.tag,'{http://www.w3.org/2003/05/soap-envelope}Envelope')
                    self.assertEqual(root.find('.//{http://datex2.eu/schema/2/2_3}nationalIdentifier').text,'NTIS')
                    self.assertEqual(post(event)[0],200)
                    self.assertEqual(post(event)[0],200)
                    self.assertEqual(post(event,{'Content-Length':'1'})[0],400)
                    self.assertEqual(post(event,{'Authorization':'wrong'})[0],401)
                    with patch('receiver.LIMIT',64),patch('receiver.SMALL_LIMIT',32):
                        self.assertEqual(post(event)[0],413)
                    self.assertEqual(monitor.snapshot()['feeds']['keepalive']['accepted'],1)
                    self.assertEqual(monitor.snapshot()['feeds']['SituationPublication']['full_refresh'],2)
                    with closing(sqlite3.connect(path)) as db:
                        self.assertEqual(db.execute('SELECT count(*) FROM inbox').fetchone()[0],1)
                finally:
                    server.shutdown()
                    worker.join()
