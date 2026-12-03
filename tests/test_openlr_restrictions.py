import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
try:
    from audit_openlr_osm import Graph
    from audit_openlr_paths import paths_from
except ModuleNotFoundError:
    Graph=None

@unittest.skipIf(Graph is None,'optional OpenLR/OSM dependencies absent')
class RestrictionTests(unittest.TestCase):
    def setUp(self):
        self.g=Graph()
        self.a=(1,0,1); self.b=(2,0,1); self.c=(3,0,1)
        self.g.add(self.a,1,2,(0,0),(0,.001),1,'A1')
        self.g.add(self.b,2,3,(0,.001),(0,.002),1,'A1')
        self.g.add(self.c,2,4,(0,.001),(.001,.001),1,'A2')
    def test_no_turn(self):
        self.g.no_turns[(2,1)].add(2)
        found,_,_=paths_from(self.g,(0,self.a,.5),[(0,self.b,.5)],500)
        self.assertFalse(found)
    def test_only_turn(self):
        self.g.only_turns[(2,1)].add(3)
        found,_,_=paths_from(self.g,(0,self.a,.5),[(0,self.b,.5),(0,self.c,.5)],500)
        self.assertNotIn(0,found)
        self.assertIn(1,found)
    def test_blocked_transition(self):
        found,_,_=paths_from(self.g,(0,self.a,.5),[(0,self.b,.5)],500,blocked=frozenset([(self.a,self.b)]))
        self.assertFalse(found)
