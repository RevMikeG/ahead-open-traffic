import sqlite3
import unittest
from ntis_fused import SCHEMA,process

class FusedTests(unittest.TestCase):
    def test_profile_separation(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript(SCHEMA)
        def msg(profile,reading,minute):
            return f'''<d2LogicalModel xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
            <payloadPublication xsi:type="ElaboratedDataPublication"><feedType>Fused Traffic Data</feedType>
            <publicationTime>2026-12-03T10:{minute}:30Z</publicationTime><timeDefault>2026-12-03T10:{minute}:00Z</timeDefault>
            <elaboratedData><basicData xsi:type="TrafficSpeed"><pertinentLocation>
            <predefinedLocationReference id="link" version="149.254"/></pertinentLocation>
            <basicDataExtension><extendedBasicData><startNode id="node" version="149.254"/>
            <confidence>100</confidence><isProfile>{profile}</isProfile></extendedBasicData></basicDataExtension>
            <averageVehicleSpeed><speed>{reading}</speed></averageVehicleSpeed>
            </basicData></elaboratedData></payloadPublication></d2LogicalModel>'''.encode()
        process(db,msg('false',40,'10'),1796300000)
        process(db,msg('true',70,'10'),1796300000)
        process(db,msg('false',99,'09'),1796300000)
        self.assertEqual(db.execute('SELECT profile,reading FROM fused_measurements ORDER BY profile').fetchall(),[(0,40),(1,70)])
