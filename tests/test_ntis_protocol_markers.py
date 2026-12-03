import unittest
from receiver import is_full_refresh
class ProtocolMarkers(unittest.TestCase):
    def test_documented_markers(self):
        self.assertTrue(is_full_refresh('SituationPublication','Event Data - Full Refresh'))
        self.assertTrue(is_full_refresh('VmsPublication','Matrix Signal Device Data – Full Refresh'))
        self.assertTrue(is_full_refresh('VmsPublication','Variable Message Sign Device Data — Full Refresh'))
    def test_no_false_refresh(self):
        self.assertFalse(is_full_refresh('VmsPublication','Event Data - Full Refresh'))
        self.assertFalse(is_full_refresh('SituationPublication','Event Data'))
        self.assertFalse(is_full_refresh('VmsPublication','Unknown - Full Refresh'))
