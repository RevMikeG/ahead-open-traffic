import unittest
from email.message import Message
from private_feed import authorised,epoch,ROAD

class PrivateFeedTests(unittest.TestCase):
    def test_credentials(self):
        headers=Message()
        self.assertFalse(authorised(headers,('id','secret')))
        headers['CF-Access-Client-Id']='id'
        headers['CF-Access-Client-Secret']='secret'
        self.assertTrue(authorised(headers,('id','secret')))
        self.assertFalse(authorised(headers,None))
        headers['CF-Access-Client-Secret']='second'
        self.assertFalse(authorised(headers,('id','secret')))
    def test_inputs(self):
        self.assertTrue(ROAD.fullmatch('A1(M)'))
        self.assertFalse(ROAD.fullmatch('../M1'))
        with self.assertRaises(ValueError): epoch(float('nan'))
        with self.assertRaises(ValueError): epoch('2026-12-03T10:00:00')
