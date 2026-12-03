import sqlite3
import unittest
import json
from ntis_vms import SCHEMA,process,classify

def message(t,working='true',pic='advisorySpeed'):
    pictogram=f'<vmsPictogram><pictogramDescription>{pic}</pictogramDescription><speedAttribute>64.3738</speedAttribute></vmsPictogram>' if pic else ''
    return f'''<d2LogicalModel xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><payloadPublication xsi:type="VmsPublication">
    <publicationTime>2026-12-03T10:00:{t:02d}Z</publicationTime><vmsUnit>
    <vmsUnitTableReference id="NTIS_Matrix_Units" version="149.254"/><vmsUnitReference id="sign" version="149.254"/>
    <vms vmsIndex="0"><vms><vmsWorking>{working}</vmsWorking>{pictogram}</vms></vms>
    </vmsUnit></payloadPublication></d2LogicalModel>'''.encode()

class VmsTests(unittest.TestCase):
    def test_advisory_and_ordering(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript(SCHEMA)
        process(db,message(10),1796300000)
        data=lambda:json.loads(db.execute('SELECT data FROM signals').fetchone()[0])
        self.assertEqual(data()['pictograms'][0]['advisory_mph'],40)
        process(db,message(20,'false',''),1796300000)
        process(db,message(10),1796300000)
        self.assertFalse(data()['working'])
        process(db,message(30,'true','unknown'),1796300000)
        self.assertIsNone(data()['pictograms'][0]['advisory_mph'])

    def test_classification(self):
        def state(*pics,working=True):
            return classify({'working':working,'pictograms':[
                {'description':d,'speed_mph':s} for d,s in pics]})
        self.assertEqual(state(('maximumSpeedLimitedToTheFigureIndicated',40))['mandatory_mph'],40)
        self.assertIsNone(state(('advisorySpeed',40))['mandatory_mph'])
        self.assertEqual(state(('advisorySpeed',40))['advisory_mph'],40)
        self.assertIsNone(state(('advisorySpeed',40),('endOfAdvisorySpeed',None))['advisory_mph'])
        self.assertEqual(state(('blankVoid',None))['state'],'blank')
        self.assertIsNone(state(('maximumSpeedLimitedToTheFigureIndicated',40),working=False)['mandatory_mph'])
        self.assertIsNone(state(('maximumSpeedLimitedToTheFigureIndicated',40),('maximumSpeedLimitedToTheFigureIndicated',50))['mandatory_mph'])
        self.assertEqual(state(('lanes3And4ClosedOf4',None))['closed_lanes'],[3,4])
        self.assertEqual(state(('laneClosed',None))['closed_lanes'],[])
        self.assertEqual(state(('lane1ClosedOf3',None),('laneOpen',None))['closed_lanes'],[])
