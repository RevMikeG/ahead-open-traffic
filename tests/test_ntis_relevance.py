import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from audit_ntis_relevance import sections,classify,audit

class RelevanceTests(unittest.TestCase):
    def setUp(self):
        self.route=sections({'provider':'tomtom','sections':[{'road':'M1','source_direction':'northBound','coordinates':[[-1.5,53.7],[-1.5,53.72]]}]})
    def incident(self,direction='northBound',road='M1'):
        return {'id':'synthetic','geometry':{'type':'Point','coordinates':[-1.5,53.71]},'network_references':[{'road':road,'source_direction':direction,'source_direction_confirmed':True,'from_node':{'coordinates':[-1.5,53.71]},'to_node':{'coordinates':[-1.5,53.711]}}]}
    def test_same(self):
        self.assertEqual(classify(self.incident(),self.route,0)[0],'same_road_direction_candidate')
    def test_opposite(self):
        self.assertEqual(classify(self.incident('southBound'),self.route,0)[0],'opposite_direction_candidate')
    def test_other(self):
        self.assertEqual(classify(self.incident(road='A1'),self.route,0)[0],'different_road_candidate')
    def test_behind(self):
        self.assertEqual(classify(self.incident(),self.route,1800)[0],'behind_vehicle')
    def test_unknown_direction(self):
        self.route[0]['direction']=None
        self.assertEqual(classify(self.incident(),self.route,0)[0],'route_direction_unknown')
    def test_conflicting_direction(self):
        item=self.incident()
        item['network_references']+=self.incident('southBound')['network_references']
        self.assertEqual(classify(item,self.route,0)[0],'incident_direction_uncertain')
    def test_stale(self):
        with self.assertRaises(ValueError):
            audit({'private':True,'generated_at':1,'expires_at':2,'incidents':[]},self.route,0,now=3)
    def test_never_navigation(self):
        d=audit({'private':True,'generated_at':1,'expires_at':3,'incidents':[self.incident()]},self.route,0,now=2)
        self.assertFalse(d['results'][0]['navigation_eligible'])
