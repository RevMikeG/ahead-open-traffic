import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
try:
    from audit_openlr_osm import Graph, select, PROFILES
except ModuleNotFoundError:
    Graph=None

@unittest.skipIf(Graph is None,'optional OpenLR/OSM dependencies absent')
class CandidateTests(unittest.TestCase):
    def test_profiles(self):
        rows=[(75,20,1,True,20,(1,0,1)),(20,70,1,False,10,(2,0,1))]
        self.assertFalse(select(rows,PROFILES['baseline']))
        self.assertEqual(len(select(rows,PROFILES['radius_100'])),1)
        self.assertEqual(len(select(rows,PROFILES['extended_20m'])),1)
    def test_same_way_bearing(self):
        g=Graph()
        p=(-1.8,53.8); q=(-1.8,53.8001); r=(-1.8,53.8004)
        g.add((1,0,1),1,2,p,q,1,'A1')
        g.add((1,1,1),2,3,q,r,1,'A1')
        self.assertAlmostEqual(g.extended_bearing((1,0,1),p,False),0,places=4)
        self.assertAlmostEqual(g.extended_bearing((1,1,1),r,True),0,places=4)
