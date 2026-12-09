"""Process live Street Manager SNS notifications."""

import argparse
import json
import logging
import shutil
import sqlite3
import time

from contextlib import closing
from pathlib import Path

import streetmanager_production as production

INBOX = Path("data/streetmanager/inbox.sqlite3")

BATCH = 250
INTERVAL = 5
MIN_FREE = 20 * 1024**3


def initialise(db):

    db.execute("""
        CREATE TABLE IF NOT EXISTS live_rejected (
            topic_arn TEXT NOT NULL,
            message_id TEXT NOT NULL,
            received INTEGER NOT NULL,
            reason TEXT NOT NULL,
            PRIMARY KEY (topic_arn, message_id)
        )
    """)

    db.commit()


def process_batch(db, inbox):

    if shutil.disk_usage(
        production.DATABASE.parent
    ).free < MIN_FREE:
        raise RuntimeError("Insufficient SSD space")

    rows = inbox.execute("""
        SELECT topic_arn, message_id,
               received, payload
        FROM inbox
        WHERE processed=0
          AND message_type='Notification'
        ORDER BY received, message_id
        LIMIT ?
    """, (BATCH,)).fetchall()

    if not rows:
        return 0

    updated = 0
    ignored = 0
    rejected = 0

    acknowledgements = []

    db.execute("BEGIN IMMEDIATE")

    try:

        for topic, message_id, received, raw in rows:

            db.execute("SAVEPOINT notification")

            try:

                event = json.loads(raw)

                changed = production.apply_event(
                    db, event
                )

            except (
                ValueError, KeyError,
                TypeError, OverflowError
            ) as exc:

                db.execute(
                    "ROLLBACK TO notification"
                )

                db.execute(
                    "RELEASE notification"
                )

                db.execute("""
                    INSERT OR IGNORE INTO live_rejected
                    VALUES (?, ?, ?, ?)
                """, (
                    topic,
                    message_id,
                    received,
                    str(exc)
                ))

                acknowledgements.append(
                    (2, topic, message_id)
                )

                rejected += 1

                continue

            db.execute("RELEASE notification")

            if changed:
                updated += 1
            else:
                ignored += 1

            acknowledgements.append(
                (1, topic, message_id)
            )

        db.commit()

    except Exception:

        db.rollback()
        raise

    # Acknowledge messages only after the production
    # database transaction has committed successfully.

    with inbox:

        inbox.executemany("""
            UPDATE inbox SET processed=?
            WHERE topic_arn=? AND message_id=?
              AND processed=0
        """, acknowledgements)

    logging.info(
        "Processed %s notifications: "
        "updated=%s ignored=%s rejected=%s",
        len(rows), updated, ignored, rejected
    )

    return len(rows)


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--once", action="store_true"
    )

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s: %(message)s"
    )

    if not INBOX.is_file():
        raise RuntimeError("Live inbox missing")

    if not production.DATABASE.is_file():
        raise RuntimeError("Production database missing")

    with closing(production.initialise()) as db:

        initialise(db)

        with closing(sqlite3.connect(
            INBOX, timeout=30
        )) as inbox:

            inbox.execute(
                "PRAGMA busy_timeout=30000"
            )

            inbox.execute(
                "PRAGMA synchronous=FULL"
            )

            logging.info(
                "Street Manager live processor ready"
            )

            last_idle = 0

            while True:

                count = process_batch(db, inbox)

                if args.once:
                    break

                if not count:

                    now = time.monotonic()

                    if now-last_idle >= 300:

                        logging.info(
                            "Waiting for live notifications"
                        )

                        last_idle = now

                    time.sleep(INTERVAL)

                else:
                    time.sleep(0.1)


if __name__ == "__main__":
    main()
