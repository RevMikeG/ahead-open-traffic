"""Maintain the operational Street Manager spatial index."""

import argparse
import json
import logging
import sqlite3
import time

from datetime import datetime, timezone
from contextlib import closing

import streetmanager_production as production

from streetmanager_dates import restriction_status

ELIGIBLE = {
    "reported_in_progress",
    "planned_today",
    "scheduled_today"
}


def initialise(db):

    db.executescript("""
        CREATE VIRTUAL TABLE IF NOT EXISTS
        operational_spatial USING rtree (
            id,
            min_lon, max_lon,
            min_lat, max_lat
        );

        CREATE TABLE IF NOT EXISTS operational_metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
    """)

    db.commit()


def refresh(db):

    started = time.monotonic()
    now = datetime.now(timezone.utc)

    examined = 0
    included = 0

    db.execute("BEGIN IMMEDIATE")

    try:

        db.execute(
            "DELETE FROM operational_spatial"
        )

        rows = db.execute("""
            SELECT s.id,
                   s.min_lon, s.max_lon,
                   s.min_lat, s.max_lat,
                   o.payload
            FROM spatial_index s
            CROSS JOIN objects o ON o.id=s.id
            WHERE o.state IN (
                'planned',
                'in_progress',
                'scheduled'
            )
        """)

        pending = []

        for row in rows:

            examined += 1

            payload = json.loads(row[5])

            status = restriction_status(
                payload, now
            )

            if status in ELIGIBLE:

                pending.append(row[:5])
                included += 1

            if len(pending) >= 2000:

                db.executemany("""
                    INSERT INTO operational_spatial
                    VALUES (?, ?, ?, ?, ?)
                """, pending)

                pending.clear()

            if examined % 250000 == 0:

                logging.info(
                    "Examined %s; included %s",
                    f"{examined:,}",
                    f"{included:,}"
                )

        if pending:

            db.executemany("""
                INSERT INTO operational_spatial
                VALUES (?, ?, ?, ?, ?)
            """, pending)

        db.execute("""
            INSERT INTO operational_metadata
            VALUES ('last_refresh', ?)
            ON CONFLICT(key) DO UPDATE SET
                value=excluded.value
        """, (now.isoformat(),))

        db.execute("""
            INSERT INTO operational_metadata
            VALUES ('index_mode', 'daily_default_v1')
            ON CONFLICT(key) DO UPDATE SET
                value=excluded.value
        """)

        db.commit()

    except Exception:

        db.rollback()
        raise

    logging.info(
        "Operational index refreshed: "
        "%s of %s records included in %.2fs",
        f"{included:,}",
        f"{examined:,}",
        time.monotonic()-started
    )


def main():

    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s: %(message)s"
    )

    with closing(production.initialise()) as db:

        initialise(db)
        refresh(db)


if __name__ == "__main__":
    main()
