import unittest
from datetime import datetime, timezone
from providers.datex2 import parse

NOW = datetime(2026,12,3,8,tzinfo=timezone.utc)

def sample(location, end='2026-12-03T09:00:00Z'):
    return f'''<d2:SituationPublication xmlns:d2="urn:datex:test" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><d2:situation id="S"><d2:situationRecord id="R" xsi:type="d2:Accident"><d2:validity><d2:validityStatus>active</d2:validityStatus><d2:overallStartTime>2026-12-03T07:00:00Z</d2:overallStartTime><d2:overallEndTime>{end}</d2:overallEndTime></d2:validity>{location}</d2:situationRecord></d2:situation></d2:SituationPublication>'''.encode()

POINT = '<locationReference xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:type="PointLocation"><pointByCoordinates><pointCoordinates><latitude>52.1</latitude><longitude>5.1</longitude></pointCoordinates></pointByCoordinates></locationReference>'

def run(raw):
    return parse(raw,NOW,'NL','ndw','NDW','CC0-1.0','https://creativecommons.org/publicdomain/zero/1.0/')

class DatexTests(unittest.TestCase):
    def test_point(self):
        item, = run(sample(POINT))
        self.assertEqual(item['geometry']['coordinates'],[5.1,52.1])
        self.assertEqual(item['type'],'accident')
    def test_expired(self):
        self.assertEqual(run(sample(POINT,'2026-12-03T08:00:00Z')),[])
    def test_unresolved(self):
        with self.assertRaises(ValueError): run(sample('<locationReference/>'))
    def test_not_publication(self):
        with self.assertRaises(ValueError): run(b'<error/>')
