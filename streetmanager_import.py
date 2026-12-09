"""Resumable Street Manager ZIP archive importer."""

import argparse
import hashlib
import json
import sqlite3
import time
import zipfile

from pathlib import Path
from contextlib import closing
from collections import Counter

import streetmanager_processor as sm

DATA = Path("data/streetmanager")
BATCH = 2000


def file_digest(path):
    digest = hashlib.sha256()

    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024**2), b""):
            digest.update(chunk)

    return digest.hexdigest()


def initialise(db):

    db.executescript("""
        CREATE TABLE IF NOT EXISTS archive_progress (
            digest TEXT PRIMARY KEY,
            filename TEXT NOT NULL,
            scanned INTEGER NOT NULL DEFAULT 0,
            invalid INTEGER NOT NULL DEFAULT 0,
            complete INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS archive_latest (
            object_type TEXT NOT NULL,
            reference TEXT NOT NULL,
            event_time REAL NOT NULL,
            event_reference INTEGER NOT NULL,
            payload BLOB NOT NULL,
            PRIMARY KEY (object_type, reference)
        );

        CREATE TABLE IF NOT EXISTS archive_rejected (
            digest TEXT NOT NULL,
            entry_number INTEGER NOT NULL,
            filename TEXT NOT NULL,
            reason TEXT NOT NULL,
            PRIMARY KEY (digest, entry_number)
        );
    """)


def scan_archive(db, archive):

    digest = file_digest(archive)

    with db:
        db.execute("""
            INSERT OR IGNORE INTO archive_progress
            (digest, filename)
            VALUES (?, ?)
        """, (digest, archive.name))

    scanned, invalid, complete = db.execute("""
        SELECT scanned, invalid, complete
        FROM archive_progress WHERE digest=?
    """, (digest,)).fetchone()

    if complete:
        print("Archive already scanned")
        return

    print("Resuming from entry:", scanned, flush=True)

    started = time.monotonic()
    pending = []
    rejected = []

    with zipfile.ZipFile(archive) as z:

        entries = z.infolist()
        total = len(entries)

        def flush(position):

            with db:
                db.executemany("""
                    INSERT INTO archive_latest
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(object_type, reference)
                    DO UPDATE SET
                        event_time=excluded.event_time,
                        event_reference=excluded.event_reference,
                        payload=excluded.payload
                    WHERE
                        excluded.event_time >
                            archive_latest.event_time
                        OR (
                            excluded.event_time =
                                archive_latest.event_time
                            AND excluded.event_reference >
                                archive_latest.event_reference
                        )
                """, pending)

                db.executemany("""
                    INSERT OR IGNORE INTO archive_rejected
                    VALUES (?, ?, ?, ?)
                """, rejected)

                db.execute("""
                    UPDATE archive_progress
                    SET scanned=?, invalid=?
                    WHERE digest=?
                """, (position, invalid, digest))

            pending.clear()
            rejected.clear()

        for index in range(scanned, total):

            entry = entries[index]

            if not entry.is_dir():
                try:
                    if entry.file_size > 1024**2:
                        raise ValueError("Oversized notification")

                    raw = z.read(entry)
                    event = json.loads(raw)

                    (
                        kind, reference, ref,
                        event_time, event_type, data
                    ) = sm.decode_event(event)

                    pending.append((
                        kind, reference,
                        event_time, ref, raw
                    ))

                except (
                    ValueError, KeyError,
                    TypeError, OverflowError
                ) as exc:

                    invalid += 1

                    rejected.append((
                        digest,
                        index + 1,
                        entry.filename,
                        type(exc).__name__
                    ))

            if (index + 1) % BATCH == 0:
                flush(index + 1)

            if (index + 1) % 100000 == 0:

                elapsed = time.monotonic() - started

                print(
                    f"Scanned {index+1:,}/{total:,} "
                    f"({100*(index+1)/total:.1f}%) "
                    f"invalid={invalid:,} "
                    f"rate={(index+1-scanned)/max(elapsed,0.001):,.0f}/sec",
                    flush=True
                )

        flush(total)

    with db:
        db.execute("""
            UPDATE archive_progress
            SET complete=1 WHERE digest=?
        """, (digest,))

    print("Archive scan complete")
    print("Invalid notifications:", invalid)


def materialise(stage, target):

    counts = Counter()
    last_row = 0

    while True:

        rows = stage.execute("""
            SELECT rowid, payload
            FROM archive_latest
            WHERE rowid > ?
            ORDER BY rowid
            LIMIT ?
        """, (last_row, BATCH)).fetchall()

        if not rows:
            break

        with target:
            for rowid, raw in rows:

                if sm.apply_event(target, json.loads(raw)):
                    counts["updated"] += 1
                else:
                    counts["ignored"] += 1

                last_row = rowid

        count = sum(counts.values())

        if count % 20000 == 0:
            print(
                f"Processed {count:,} latest snapshots",
                flush=True
            )

    print("Materialisation:", dict(counts))


def main():

    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)

    parser.add_argument(
        "--stage", type=Path,
        default=DATA / "archive-stage.sqlite3"
    )

    parser.add_argument(
        "--target", type=Path,
        default=DATA / "pilot.sqlite3"
    )

    args = parser.parse_args()

    with closing(sqlite3.connect(
        args.stage, timeout=30
    )) as stage:

        stage.execute("PRAGMA journal_mode=WAL")
        stage.execute("PRAGMA synchronous=FULL")

        initialise(stage)

        scan_archive(stage, args.archive)

        print("\nUnique objects:", stage.execute(
            "SELECT COUNT(*) FROM archive_latest"
        ).fetchone()[0])

        with closing(sm.initialise(
            args.target
        )) as target:

            materialise(stage, target)

            print("\nLATEST ROADWORKS STATES")

            for row in target.execute("""
                SELECT state, COUNT(*)
                FROM objects
                GROUP BY state
                ORDER BY COUNT(*) DESC
            """):
                print(row)

            print("\nDATABASE INTEGRITY:", target.execute(
                "PRAGMA quick_check"
            ).fetchone()[0])

    print("\nImport completed:", args.target)


if __name__ == "__main__":
    main()
