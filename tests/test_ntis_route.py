import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from audit_ntis_route import audit,route_coordinates,nearest
class RouteTests(unittest.TestCase):
    def test_near_far(self):
        route=[(-1.8,53.8),(-1.8,53.81)]
        self.assertIsNotNone(nearest((-1.8,53.805),route,100))
        self.assertIsNone(nearest((-1.81,53.805),route,100))
    def test_repeated_passage(self):
        route=[(-1.8,53.8),(-1.8,53.81),(-1.8,53.8)]
        self.assertTrue(nearest((-1.8,53.802),route,100)['multiple_route_passages'])
    def test_never_authoritative(self):
        doc={'incidents':[{'id':'test','geometry':{'type':'Point','coordinates':[-1.8,53.805]}}]}
        result=audit(doc,[(-1.8,53.8),(-1.8,53.81)])
        self.assertEqual(result['nearby_count'],1)
        self.assertFalse(result['results'][0]['navigation_eligible'])
        self.assertFalse(result['results'][0]['direction_verified'])
    def test_invalid_route(self):
        with self.assertRaises(ValueError):
            route_coordinates({'type':'LineString','coordinates':[[0,100],[0,0]]})
