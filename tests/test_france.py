import gzip
import unittest
from io import BytesIO
from datetime import datetime, timezone
from unittest.mock import patch
from providers import france

XML = b'''<d2LogicalModel xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><payloadPublication xsi:type="SituationPublication"><publicationTime>2026-12-03T07:30:00Z</publicationTime><situation id="S1"><situationRecord id="R1" xsi:type="MaintenanceWorks"><validity><validityStatus>active</validityStatus><overallStartTime>2026-12-03T07:00:00Z</overallStartTime><overallEndTime>2026-12-03T10:00:00Z</overallEndTime></validity><groupOfLocations xsi:type="Point"><tpegPointLocation><tpegDirection>bothWays</tpegDirection><point><pointCoordinates><latitude>48.2</latitude><longitude>2.1</longitude></pointCoordinates><name><descriptor><values><value lang="fr">N20</value></values></descriptor><tpegOtherPointDescriptorType>linkName</tpegOtherPointDescriptorType></name></point></tpegPointLocation></groupOfLocations></situationRecord></situation></payloadPublication></d2LogicalModel>'''

class Response(BytesIO):
    headers = {}

class FranceTests(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(france.read_xml(Response(XML)), XML)

    def test_gzip(self):
        self.assertEqual(france.read_xml(Response(gzip.compress(XML))), XML)

    @patch('providers.france.urlopen')
    def test_fetch(self, get):
        get.return_value = Response(XML)
        items = france.fetch(datetime(2026,12,3,8,tzinfo=timezone.utc))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['country'], 'FR')
        self.assertEqual(items[0]['type'], 'roadworks')
        self.assertEqual(items[0]['geometry']['coordinates'], [2.1,48.2])
        self.assertEqual(items[0]['license'], 'Etalab-2.0')
        self.assertEqual(items[0]['road_ref'], 'N20')
        self.assertEqual(items[0]['source_direction'], 'bothWays')
        self.assertEqual(get.call_args.args[0].full_url, france.URL)

    @patch('providers.france.urlopen')
    def test_stale(self, get):
        get.return_value = Response(XML)
        with self.assertRaises(ValueError):
            france.fetch(datetime(2026,12,3,9,tzinfo=timezone.utc))
