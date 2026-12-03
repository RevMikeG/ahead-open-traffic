import unittest
from datetime import datetime, timezone
from providers.germany import normalise
NOW = datetime(2026,12,3,9,tzinfo=timezone.utc)

def sample(**kw):
    r = {'identifier':'X','future':False,'coordinate':{'lat':'51.2','long':'7.2'},'startTimestamp':'2026-12-03T08:00:00+0100','display_type':'ROADWORKS','description':['Ende: 03.12.2026 12:00']}
    r.update(kw)
    return {'roadworks':[r]}

class GermanyTests(unittest.TestCase):
    def test_current(self):
        i, = normalise(sample(),'A1','roadworks',NOW)
        self.assertEqual(i['geometry']['coordinates'],[7.2,51.2])
        self.assertEqual(i['road_ref'],'A1')
        self.assertFalse(i['redistribution_allowed'])
    def test_future(self):
        self.assertEqual(normalise(sample(future=True),'A1','roadworks',NOW),[])
    def test_expired(self):
        self.assertEqual(normalise(sample(description=['Ende: 03.12.2026 09:00']),'A1','roadworks',NOW),[])
    def test_weight_restriction(self):
        self.assertEqual(normalise(sample(display_type='WEIGHT_LIMIT_35'),'A1','roadworks',NOW),[])
    def test_invalid_payload(self):
        with self.assertRaises(ValueError): normalise({},'A1','roadworks',NOW)
