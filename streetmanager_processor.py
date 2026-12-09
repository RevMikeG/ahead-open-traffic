"""Street Manager notification processing for Ahead."""

import argparse
import json
import logging
import math
import sqlite3
import time

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from pyproj import Transformer
from shapely import wkt
from shapely.geometry import shape, mapping
from shapely.ops import transform

DATA = Path("data/streetmanager")
INBOX = DATA / "inbox.sqlite3"
LIVE = DATA / "live.sqlite3"

TRANSFORMER = Transformer.from_crs(
    "EPSG:27700", "EPSG:4326", always_xy=True
)

TERMINAL_EVENTS = {
    "PERMIT_CANCELLED",
    "PERMIT_REVOKED",
    "PERMIT_REFUSED",
    "WORK_STOP",
    "ACTIVITY_CANCELLED",
}

EVENTS = TERMINAL_EVENTS | {
    "WORK_START",
    "WORK_START_REVERTED",
    "WORK_STOP_REVERTED",
    "PERMIT_SUBMITTED",
    "PERMIT_GRANTED",
    "PERMIT_ALTERATION_GRANTED",
    "CURRENT_TRAFFIC_MANAGEMENT_UPDATED",
    "ACTIVITY_CREATED",
    "ACTIVITY_UPDATED",
}


def timestamp(value):
    if not value:
        return None

    dt = datetime.fromisoformat(
        value.replace("Z", "+00:00")
    )

    if dt.tzinfo is None:
        raise ValueError("Missing timezone")

    return dt.timestamp()


def normalise(value):
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")


def geometry(value):
    if not value:
        return None

    try:
        if isinstance(value, dict):
            source = shape(value)
        elif value.lstrip().startswith("{"):
            source = shape(json.loads(value))
        else:
            source = wkt.loads(value)

        if source.is_empty or not source.is_valid:
            return None

        if source.geom_type not in {
            "Point", "MultiPoint",
            "LineString", "MultiLineString",
            "Polygon", "MultiPolygon"
        }:
            return None

        result = transform(
            TRANSFORMER.transform, source
        )

        bounds = result.bounds

        if not all(math.isfinite(v) for v in bounds):
            return None

        west, south, east, north = bounds

        if not (
            -7 <= west <= east <= 3
            and 49 <= south <= north <= 56.5
        ):
            return None

        return mapping(result)

    except Exception:
        return None


def initialise(path=LIVE):
    db = sqlite3.connect(path, timeout=15)

    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")

    db.executescript("""
        CREATE TABLE IF NOT EXISTS objects (
            object_type TEXT NOT NULL,
            object_reference TEXT NOT NULL,
            event_reference INTEGER NOT NULL,
            event_time REAL NOT NULL,
            event_type TEXT NOT NULL,
            state TEXT NOT NULL,
            payload TEXT NOT NULL,
            PRIMARY KEY (
                object_type,
                object_reference
            )
        );

        CREATE INDEX IF NOT EXISTS sm_state
        ON objects(state);

        CREATE TABLE IF NOT EXISTS rejected (
            topic_arn TEXT NOT NULL,
            message_id TEXT NOT NULL,
            reason TEXT NOT NULL,
            received INTEGER NOT NULL,
            PRIMARY KEY (topic_arn, message_id)
        );
    """)

    return db


def decode_event(message):

    # Live SNS envelope or an extracted archive event.
    if message.get("Type") == "Notification":
        message = json.loads(message["Message"])

    object_type = message["object_type"].upper()
    reference = message["object_reference"]
    event_type = normalise(message["event_type"]).upper()
    event_ref = message["event_reference"]
    event_time = timestamp(message["event_time"])
    data = message["object_data"]

    if object_type not in ("PERMIT", "ACTIVITY"):
        raise ValueError("Unsupported object type")

    if event_type not in EVENTS:
        raise ValueError("Unsupported event type")

    if not isinstance(reference, str) or not reference:
        raise ValueError("Invalid object reference")

    if type(event_ref) is not int:
        raise ValueError("Invalid event reference")

    if not isinstance(data, dict) or event_time is None:
        raise ValueError("Invalid event data")

    if object_type == "PERMIT":
        expected = data.get("permit_reference_number")
    else:
        expected = data.get("activity_reference_number")

    if expected:
        if not isinstance(expected, str):
            raise ValueError("Invalid embedded object reference")

        if expected.upper() != reference.upper():
            raise ValueError("Mismatched object reference")

        reference = expected

    return (
        object_type, reference,
        event_ref, event_time, event_type, data
    )


def classify(object_type, event_type, data):

    if object_type == "PERMIT":

        permit = normalise(data.get("permit_status"))
        work = normalise(data.get("work_status_ref"))

        if not work:
            work = normalise(data.get("work_status"))
            work = work.removeprefix("works_")

        # Physical work status takes precedence over
        # administrative permit status and event names.

        if work in {"completed", "cancelled"}:
            return "inactive"

        if work == "in_progress":
            return "in_progress"

        if work == "planned":
            if permit == "granted":
                return "planned"

            if permit in {
                "cancelled", "revoked", "refused", "closed"
            }:
                return "inactive"

            return "pending"

        return "unknown"

    if event_type in TERMINAL_EVENTS:
        return "inactive"

    if normalise(data.get("cancelled")) in {"yes", "true"}:
        return "inactive"

    if normalise(data.get("cancelled")) in {"no", "false"}:
        return "scheduled"

    return "unknown"


def apply_event(db, message):

    (
        object_type, reference,
        event_ref, event_time, event_type, data
    ) = decode_event(message)

    old = db.execute("""
        SELECT event_time, event_reference
        FROM objects
        WHERE object_type=?
        AND object_reference=?
    """, (object_type, reference)).fetchone()

    if old and (event_time, event_ref) <= tuple(old):
        return False

    state = classify(
        object_type, event_type, data
    )

    if object_type == "PERMIT":
        coordinates = data.get(
            "works_location_coordinates"
        )
    else:
        coordinates = data.get(
            "activity_coordinates"
        )

    payload = {
        "source": "street_manager",
        "object_type": object_type,
        "reference": reference,
        "event_reference": event_ref,
        "event_time": event_time,
        "event_type": event_type,
        "state": state,
        "permit_status": data.get("permit_status"),
        "work_status": data.get("work_status_ref"),
        "status_conflict": (
            state == "in_progress"
            and normalise(data.get("permit_status")) in {
                "refused", "revoked", "cancelled", "closed"
            }
        ),
        "traffic_management_basis": (
            "reported_current"
            if data.get("current_traffic_management_type_ref")
            else "planned"
        ),
        "street_name": data.get("street_name"),
        "town": data.get("town"),
        "usrn": data.get("usrn"),
        "highway_authority": data.get(
            "highway_authority"
        ),
        "geometry": geometry(coordinates),
        "planned_traffic_management": data.get(
            "traffic_management_type_ref"
        ) or data.get("traffic_management_type"),
        "current_traffic_management": data.get(
            "current_traffic_management_type_ref"
        ) or data.get("current_traffic_management_type"),
        "navigation_eligible": False,
        "redistribution_allowed": True,
        "source_data": data,
    }

    db.execute("""
        INSERT INTO objects VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(object_type, object_reference)
        DO UPDATE SET
            event_reference=excluded.event_reference,
            event_time=excluded.event_time,
            event_type=excluded.event_type,
            state=excluded.state,
            payload=excluded.payload
    """, (
        object_type,
        reference,
        event_ref,
        event_time,
        event_type,
        state,
        json.dumps(payload, allow_nan=False)
    ))

    return True


def catchup(db, inbox=INBOX, batch=250):

    updated = ignored = rejected = 0

    with closing(sqlite3.connect(
        inbox, timeout=15
    )) as source:

        rows = source.execute("""
            SELECT topic_arn, message_id, payload
            FROM inbox
            WHERE processed=0
            AND message_type='Notification'
            ORDER BY received, message_id
            LIMIT ?
        """, (batch,)).fetchall()

        completed = []

        with db:
            for topic, message_id, raw in rows:

                try:
                    message = json.loads(raw)

                    if apply_event(db, message):
                        updated += 1
                    else:
                        ignored += 1

                except (
                    ValueError, KeyError, TypeError,
                    OverflowError
                ) as exc:

                    db.execute("""
                        INSERT OR IGNORE INTO rejected
                        VALUES (?, ?, ?, ?)
                    """, (
                        topic,
                        message_id,
                        type(exc).__name__,
                        int(time.time())
                    ))

                    rejected += 1

                    # Preserve rejected notifications for review.
                    completed.append((2, topic, message_id))
                    continue

                completed.append((1, topic, message_id))

        # Only mark the inbox after live state has committed.
        with source:
            source.executemany("""
                UPDATE inbox SET processed=?
                WHERE topic_arn=? AND message_id=?
            """, completed)

    return updated, ignored, rejected


def main():

    logging.basicConfig(level=logging.INFO)

    parser = argparse.ArgumentParser()
    parser.add_argument("--interval", type=int, default=15)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    DATA.mkdir(parents=True, exist_ok=True)

    with closing(initialise()) as db:

        while True:

            result = catchup(db)

            if any(result):
                logging.info(
                    "Street Manager updated=%d ignored=%d rejected=%d",
                    *result
                )

            if args.once:
                break

            time.sleep(
                0.1 if sum(result) >= 250
                else args.interval
            )


if __name__ == "__main__":
    main()
