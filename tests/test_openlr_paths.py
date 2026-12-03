import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
try:
    from audit_openlr_osm import Graph
    from audit_openlr_paths import paths_from, length
except ModuleNotFoundError:
    Graph=None

@unittest.skipIf(Graph is None,'optional OpenLR/OSM dependencies absent')
class PathTests(unittest.TestCase):
    def setUp(self):
        self.g=Graph()
        a=(-1.8,53.8); b=(-1.8,53.801); c=(-1.8,53.802)
        self.k=(1,0,1); self.l=(1,1,1)
        self.g.add(self.k,1,2,a,b,1,'A1')
        self.g.add(self.l,2,3,b,c,1,'A1')
    def test_partial_edges(self):
        found,bounded,_=paths_from(self.g,(0,self.k,.5),[(0,self.l,.5)],500)
        self.assertFalse(bounded)
        self.assertAlmostEqual(found[0][0],(length(self.g,self.k)+length(self.g,self.l))*.5)
        self.assertEqual(found[0][1],(self.k,self.l))
    def test_wrong_way(self):
        found,_,_=paths_from(self.g,(0,self.l,.5),[(0,self.k,.5)],500)
        self.assertFalse(found)
    def test_same_edge(self):
        found,_,_=paths_from(self.g,(0,self.k,.2),[(0,self.k,.7)],500)
        self.assertAlmostEqual(found[0][0],length(self.g,self.k)*.5)
    def test_search_bound(self):
        _,bounded,_=paths_from(self.g,(0,self.k,.5),[(0,self.l,.5)],500,visits=0)
        self.assertTrue(bounded)
