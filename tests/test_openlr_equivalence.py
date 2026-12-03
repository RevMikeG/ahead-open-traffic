import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
try:
    from audit_openlr_paths import trimmed_edges,equivalent
    from audit_openlr_osm import Graph
except ModuleNotFoundError:
    Graph=None

@unittest.skipIf(Graph is None,'optional OpenLR/OSM dependencies absent')
class EquivalenceTests(unittest.TestCase):
    def setUp(self):
        self.g=Graph()
        self.keys=[(1,i,1) for i in range(3)]
        for i,k in enumerate(self.keys):
            self.g.add(k,i,i+1,(0,i*.001),(0,(i+1)*.001),1,'A1')
    def test_removed_edges(self):
        spans=trimmed_edges(self.g,self.keys,0,1,.34,.34)
        self.assertEqual([s[0] for s in spans],[self.keys[1]])
    def test_equivalent(self):
        a={'_edges':((self.keys[1],.1,.9,111),),'_geometry':[(0,.0011),(0,.0019)]}
        b={'_edges':((self.keys[1],.11,.89,111),),'_geometry':[(0,.00111),(0,.00189)]}
        self.assertTrue(equivalent(a,b))
        b['_edges']=(((2,1,1),.11,.89,111),)
        self.assertFalse(equivalent(a,b))
        b['_edges']=(((1,1,-1),.11,.89,111),)
        self.assertFalse(equivalent(a,b))
    def test_short_overlap(self):
        a={'_edges':((self.keys[1],.1,.2,111),),'_geometry':[(0,.0011),(0,.0012)]}
        b={'_edges':((self.keys[1],.12,.22,111),),'_geometry':[(0,.00112),(0,.00122)]}
        self.assertFalse(equivalent(a,b))
