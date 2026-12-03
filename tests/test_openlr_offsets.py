import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
try:
    from audit_openlr_paths import trim,geometry,endpoint_score
    from audit_openlr_osm import Graph
except ModuleNotFoundError:
    Graph=None

@unittest.skipIf(Graph is None,'optional OpenLR/OSM dependencies absent')
class OffsetTests(unittest.TestCase):
    def test_trim(self):
        p=[(0,0),(0,.001),(0,.002)]
        clipped,total,remaining=trim(p,.25,.25)
        self.assertAlmostEqual(clipped[0][1],.0005)
        self.assertAlmostEqual(clipped[-1][1],.0015)
        self.assertAlmostEqual(remaining,total/2)
    def test_zero_offsets(self):
        p=[(0,0),(0,.001)]
        clipped=trim(p,0,0)[0]
        for a,b in zip(clipped,p):
            self.assertAlmostEqual(a[0],b[0])
            self.assertAlmostEqual(a[1],b[1])
    def test_overlap(self):
        with self.assertRaises(ValueError): trim([(0,0),(0,.001)],.6,.4)
    def test_projected_geometry_and_endpoints(self):
        g=Graph()
        k=(1,0,1)
        g.add(k,1,2,(-1.8,53.8),(-1.8,53.802),1,'A1')
        p=geometry(g,(k,),.25,.75)
        self.assertAlmostEqual(p[0][1],53.8005)
        self.assertAlmostEqual(p[-1][1],53.8015)
        _,detail=endpoint_score(g,(0,111,(k,),.25,.75),0,0,p)
        self.assertTrue(detail['endpoints_within_allowance'])
        self.assertFalse(detail['reverse_closer'])
        _,detail=endpoint_score(g,(0,111,(k,),.25,.75),0,0,p[::-1])
        self.assertTrue(detail['reverse_closer'])
