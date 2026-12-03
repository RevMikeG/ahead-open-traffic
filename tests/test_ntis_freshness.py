import json
import tempfile
import unittest
from pathlib import Path

from ntis_processor import connect, process, snapshot, stamp


NOW = stamp("2026-12-03T18:00:00Z")


def message(publication, start, end=None, version_time=None):
    end_xml = (
        f"<overallEndTime>{end}</overallEndTime>"
        if end else ""
    )

    version_time = version_time or publication

    return f'''
    <d2LogicalModel xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
      <payloadPublication xsi:type="SituationPublication">
        <publicationTime>{publication}</publicationTime>
        <situation id="s" version="1">
          <situationRecord id="r" version="1"
                           xsi:type="MaintenanceWorks">
            <situationRecordVersionTime>{version_time}</situationRecordVersionTime>
            <validity>
              <validityStatus>active</validityStatus>
              <overallStartTime>{start}</overallStartTime>
              {end_xml}
            </validity>
            <groupOfLocations>
              <locationContainedInGroup>
                <locationForDisplay>
                  <latitude>53.75</latitude>
                  <longitude>-1.74</longitude>
                </locationForDisplay>
              </locationContainedInGroup>
            </groupOfLocations>
          </situationRecord>
        </situation>
      </payloadPublication>
    </d2LogicalModel>
    '''.encode()


class FreshnessTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.db = connect(self.path / "live.db")
        self.addCleanup(self.db.close)

    def count(self):
        return snapshot(
            self.db,
            self.path / "GB.private.json",
            now=NOW
        )

    def test_fresh_unbounded(self):
        process(self.db, "a", NOW, message(
            "2026-12-03T17:55:00Z",
            "2026-12-03T10:00:00Z"
        ))
        self.assertEqual(self.count(), 1)

    def test_stale_unbounded(self):
        process(self.db, "a", NOW, message(
            "2026-12-03T16:59:00Z",
            "2026-12-03T10:00:00Z"
        ))
        self.assertEqual(self.count(), 0)

    def test_long_term_roadworks(self):
        process(self.db, "a", NOW, message(
            "2026-12-01T12:00:00Z",
            "2022-07-13T13:00:00Z",
            "2027-02-01T10:00:00Z"
        ))
        self.assertEqual(self.count(), 1)

    def test_expired_roadworks(self):
        process(self.db, "a", NOW, message(
            "2026-12-03T17:55:00Z",
            "2026-12-01T10:00:00Z",
            "2026-12-03T17:00:00Z"
        ))
        self.assertEqual(self.count(), 0)

    def test_republished_incident(self):
        start = "2026-12-03T10:00:00Z"
        original = "2026-12-03T16:00:00Z"

        process(self.db, "a", NOW, message(
            original, start,
            version_time=original
        ))
        self.assertEqual(self.count(), 0)

        process(self.db, "b", NOW, message(
            "2026-12-03T17:55:00Z", start,
            version_time=original
        ))
        self.assertEqual(self.count(), 1)

        vt, pub = self.db.execute(
            "SELECT version_time, publication "
            "FROM situation_records"
        ).fetchone()

        self.assertEqual(vt, stamp(original))
        self.assertEqual(
            pub, stamp("2026-12-03T17:55:00Z")
        )


if __name__ == "__main__":
    unittest.main()
