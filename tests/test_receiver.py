import unittest
from unittest.mock import patch
from collections import namedtuple
import tempfile
from pathlib import Path
import sqlite3
from receiver import validate, store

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
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM inbox').fetchone()[0], 0)

    def test_capacity_preserves_existing_payload(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'inbox.sqlite3'
            store(path, XML)
            with patch('receiver.MAX_BYTES', 1):
                self.assertFalse(store(path, XML))
                with self.assertRaisesRegex(OSError, 'Inbox capacity'):
                    store(path, XML + b' ')
            with sqlite3.connect(path) as db:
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
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM inbox').fetchone()[0],1)

    def test_retention(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'inbox.sqlite3'
            store(path, XML, now=100)
            self.assertTrue(store(path, XML, now=100+8*86400))
