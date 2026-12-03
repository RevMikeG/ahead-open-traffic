import unittest
import tempfile
from pathlib import Path
import sqlite3
from receiver import validate, store

XML = b'<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body><d2LogicalModel xmlns="http://datex2.eu/schema/2/2_0"/></soap:Body></soap:Envelope>'

class ReceiverTests(unittest.TestCase):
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
