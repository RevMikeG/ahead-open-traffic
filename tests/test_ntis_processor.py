import unittest
import sqlite3
import json
import tempfile
from pathlib import Path
from ntis_processor import connect,process,active,stamp

def message(version=1,cancel=False,period=''):
    return f'''<d2LogicalModel xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
    <payloadPublication xsi:type="SituationPublication"><publicationTime>2026-12-03T10:00:00Z</publicationTime>
    <situation id="s" version="{version}"><situationRecord id="r" version="{version}" xsi:type="MaintenanceWorks">
    <situationRecordVersionTime>2026-12-03T10:00:00Z</situationRecordVersionTime>
    <validity><validityStatus>definedByValidityTimeSpec</validityStatus><validityTimeSpecification>
    <overallStartTime>2026-12-09T20:00:00Z</overallStartTime><overallEndTime>2026-12-10T06:00:00Z</overallEndTime>{period}
    </validityTimeSpecification></validity>
    <management><lifeCycleManagement><cancel>{str(cancel).lower()}</cancel></lifeCycleManagement></management>
    </situationRecord></situation></payloadPublication></d2LogicalModel>'''.encode()

class ProcessorTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db=connect(Path(self.temp.name)/'live.db')
        self.addCleanup(self.db.close)

    def test_cancellation_and_old_version(self):
        for v,c in [(1,False),(2,True),(1,False),(2,False)]:
            process(self.db,'digest',0,message(v,c))
        self.assertEqual(self.db.execute('SELECT version,cancelled FROM situation_records').fetchone(),(2,1))

    def test_schedule(self):
        process(self.db,'digest',0,message())
        d=json.loads(self.db.execute('SELECT data FROM situation_records').fetchone()[0])
        self.assertFalse(active(d,stamp('2026-12-09T19:00:00Z')))
        self.assertTrue(active(d,stamp('2026-12-09T21:00:00Z')))
        self.assertFalse(active(d,stamp('2026-12-10T06:00:00Z')))

    def test_unsupported_schedule(self):
        process(self.db,'digest',0,message(period='<exceptionPeriod/>'))
        d=json.loads(self.db.execute('SELECT data FROM situation_records').fetchone()[0])
        self.assertFalse(active(d,stamp('2026-12-09T21:00:00Z')))
