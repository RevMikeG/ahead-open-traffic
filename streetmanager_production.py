"""Shared Street Manager production database processor."""

import json
import sqlite3

from datetime import datetime, timezone
from pathlib import Path

from shapely.geometry import shape

import streetmanager_processor as sm
from streetmanager_impact import classify_impact

DATABASE = Path(
    "data/streetmanager/production.sqlite3"
)

PRIORITIES = {
    "road_closure": 3,
    "contra_flow": 3,
    "lane_closure": 3,
    "two_way_signals": 2,
    "multi_way_signals": 2,
    "stop_go_boards": 2,
    "temp_obstruction_15_minute_delay": 2,
    "give_and_take": 1,
    "priority_working": 1,
    "convoy_workings": 1,
    "some_carriageway_incursion": 1,
    "no_carriageway_incursion": 0
}


def initialise(path=DATABASE):

    db = sqlite3.connect(path, timeout=30)

    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA busy_timeout=30000")
    db.execute("PRAGMA cache_size=-65536")

    db.executescript("""
        CREATE TABLE IF NOT EXISTS objects (
            id INTEGER PRIMARY KEY,
            object_type TEXT NOT NULL,
            reference TEXT NOT NULL,
            event_time REAL NOT NULL,
            event_reference INTEGER NOT NULL,
            state TEXT NOT NULL,
            priority INTEGER NOT NULL DEFAULT 0,
            payload TEXT,
            UNIQUE(object_type, reference)
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS
        spatial_index USING rtree (
            id,
            min_lon, max_lon,
            min_lat, max_lat
        );

        CREATE TABLE IF NOT EXISTS import_progress (
            archive_key TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            scanned INTEGER NOT NULL DEFAULT 0,
            updated INTEGER NOT NULL DEFAULT 0,
            ignored INTEGER NOT NULL DEFAULT 0,
            rejected INTEGER NOT NULL DEFAULT 0,
            complete INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (archive_key, sha256)
        );

        CREATE TABLE IF NOT EXISTS import_rejected (
            archive_key TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            entry_number INTEGER NOT NULL,
            filename TEXT NOT NULL,
            reason TEXT NOT NULL,
            PRIMARY KEY (
                archive_key, sha256, entry_number
            )
        );
    """)

    return db


def classify(kind, event_type, data):

    if kind == "ACTIVITY":

        cancelled = sm.normalise(
            data.get("cancelled")
        )

        if cancelled in {"yes", "true"}:
            return "inactive"

        if cancelled in {"no", "false"}:
            return "scheduled"

        if event_type == "ACTIVITY_CANCELLED":
            return "inactive"

        return "unknown"

    return sm.classify(kind, event_type, data)


def apply_event(db, event):

    (
        kind, reference, event_reference,
        event_time, event_type, data
    ) = sm.decode_event(event)

    existing = db.execute("""
        SELECT id, event_time, event_reference
        FROM objects
        WHERE object_type=? AND reference=?
    """, (kind, reference)).fetchone()

    if existing:

        if (event_time, event_reference) <= (
            existing[1], existing[2]
        ):
            return False

    state = classify(kind, event_type, data)

    payload = None
    geometry = None
    bounds = None
    priority = 0

    if state != "inactive":

        if kind == "PERMIT":

            current = sm.normalise(
                data.get(
                    "current_traffic_management_type_ref"
                ) or data.get(
                    "current_traffic_management_type"
                ) or ""
            )

            planned = sm.normalise(
                data.get(
                    "traffic_management_type_ref"
                ) or data.get(
                    "traffic_management_type"
                ) or ""
            )

            management = current or planned

            basis = (
                "reported_current"
                if current else "planned"
            )

            coordinates = data.get(
                "works_location_coordinates"
            )

            dates = {
                "start_date": data.get(
                    "proposed_start_date"
                ),
                "start_time": data.get(
                    "proposed_start_time"
                ),
                "end_date": data.get(
                    "proposed_end_date"
                ),
                "end_time": data.get(
                    "proposed_end_time"
                ),
                "actual_start": data.get(
                    "actual_start_date_time"
                ),
                "actual_end": data.get(
                    "actual_end_date_time"
                )
            }

        else:

            management = sm.normalise(
                data.get("traffic_management_type") or ""
            )

            basis = "scheduled"

            coordinates = data.get(
                "activity_coordinates"
            )

            dates = {
                key: data.get(key)
                for key in (
                    "start_date", "start_time",
                    "end_date", "end_time"
                )
            }

        priority = PRIORITIES.get(management, 0)

        geometry = sm.geometry(coordinates)

        if geometry:
            bounds = shape(geometry).bounds

        payload = json.dumps({
            "source": "street_manager",
            "object_type": kind,
            "reference": reference,
            "work_reference": data.get(
                "work_reference_number"
            ),
            "event_type": event_type,
            "event_time": datetime.fromtimestamp(
                event_time, timezone.utc
            ).isoformat(),
            "event_reference": event_reference,
            "state": state,
            "priority": priority,
            "street_name": data.get("street_name"),
            "town": data.get("town"),
            "usrn": data.get("usrn"),
            "highway_authority": data.get(
                "highway_authority"
            ),
            "activity_type": data.get("activity_type"),
            "permit_status": data.get("permit_status"),
            "work_status": data.get("work_status_ref"),
            "traffic_management": management,
            "traffic_management_basis": basis,
            "traffic_management_required": data.get(
                "traffic_management_required"
            ),
            "status_conflict": (
                kind == "PERMIT"
                and state == "in_progress"
                and sm.normalise(
                    data.get("permit_status") or ""
                ) in {
                    "refused", "revoked",
                    "cancelled", "closed"
                }
            ),
            **classify_impact(data, kind),
            "dates": dates,''
            "geometry": geometry,
            "navigation_eligible": False,
            "redistribution_allowed": True
        }, separators=(",", ":"))

    if existing:

        object_id = existing[0]

        db.execute("""
            UPDATE objects
            SET event_time=?,
                event_reference=?,
                state=?,
                priority=?,
                payload=?
            WHERE id=?
        """, (
            event_time, event_reference,
            state, priority, payload, object_id
        ))

    else:

        cursor = db.execute("""
            INSERT INTO objects (
                object_type, reference,
                event_time, event_reference,
                state, priority, payload
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            kind, reference,
            event_time, event_reference,
            state, priority, payload
        ))

        object_id = cursor.lastrowid

    db.execute("""
        DELETE FROM spatial_index WHERE id=?
    """, (object_id,))

    if bounds and priority > 0:

        west, south, east, north = bounds

        db.execute("""
            INSERT INTO spatial_index
            VALUES (?, ?, ?, ?, ?)
        """, (
            object_id,
            west, east, south, north
        ))

    # Keep the operational index synchronised
    # with the latest accepted notification.

    operational_exists = db.execute("""
        SELECT 1 FROM sqlite_master
        WHERE name='operational_spatial'
          AND type='table'
    """).fetchone()

    if operational_exists:

        from streetmanager_dates import restriction_status

        db.execute("""
            DELETE FROM operational_spatial WHERE id=?
        """, (object_id,))

        if bounds and priority > 0 and payload:

            status = restriction_status(
                json.loads(payload)
            )

            if status in {
                "reported_in_progress",
                "planned_today",
                "scheduled_today"
            }:

                west, south, east, north = bounds

                db.execute("""
                    INSERT INTO operational_spatial
                    VALUES (?, ?, ?, ?, ?)
                """, (
                    object_id,
                    west, east, south, north
                ))

    return True
