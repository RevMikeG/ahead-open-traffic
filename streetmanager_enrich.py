"""Enrich operational and upcoming Street Manager records."""

import hashlib
import json
import re
import logging
import sqlite3
import time
import zipfile

from pathlib import Path
from datetime import datetime, timezone

from streetmanager_dates import restriction_status
from streetmanager_impact import classify_impact
from streetmanager_processor import decode_event

ROOT = Path("data/streetmanager/archive")
DATABASE = Path("data/streetmanager/production.sqlite3")

ELIGIBLE = {
    "reported_in_progress",
    "planned_today",
    "scheduled_today",
    "upcoming",
    "overdue_unconfirmed"
}

BATCH = 500


def sha256(path):

    digest = hashlib.sha256()

    with path.open("rb") as f:
        for block in iter(
            lambda: f.read(8 * 1024**2), b""
        ):
            digest.update(block)

    return digest.hexdigest()


def targets(db):

    result = {}
    now = datetime.now(timezone.utc)

    for object_id, kind, reference, event_ref, event_time, raw in db.execute("""
        SELECT id, object_type, reference,
               event_reference, event_time, payload
        FROM objects
        WHERE state IN (
            'planned',
            'in_progress',
            'scheduled'
        )
          AND payload IS NOT NULL
    """):

        p = json.loads(raw)

        if "road_impact" in p:
            continue

        if restriction_status(p, now) not in ELIGIBLE:
            continue

        result[(kind, reference)] = (
            object_id, event_ref, event_time
        )

    return result


def flush(db, pending, wanted):

    completed = []
    updated = 0

    with db:

        for key, object_id, event_ref, event_time, impact in pending:

            row = db.execute("""
                SELECT payload
                FROM objects
                WHERE id=?
                  AND event_reference=?
                  AND event_time=?
            """, (
                object_id, event_ref, event_time
            )).fetchone()

            if not row or not row[0]:
                completed.append(key)
                continue

            payload = json.loads(row[0])

            if "road_impact" not in payload:

                payload.update(impact)

                db.execute("""
                    UPDATE objects
                    SET payload=?
                    WHERE id=?
                      AND event_reference=?
                      AND event_time=?
                """, (
                    json.dumps(
                        payload,
                        separators=(",", ":")
                    ),
                    object_id,
                    event_ref,
                    event_time
                ))

                updated += 1

            completed.append(key)

    for key in completed:
        wanted.pop(key, None)

    pending.clear()

    return updated


def enrich_archive(db, key, path, checksum, wanted):

    kind = (
        "PERMIT"
        if key.startswith("permit/")
        else "ACTIVITY"
    )

    if not any(k[0] == kind for k in wanted):
        return 0

    logging.info("Checking archive checksum")

    if sha256(path) != checksum:
        raise ValueError(
            f"Archive checksum mismatch: {key}"
        )

    pending = []
    updated = 0

    with zipfile.ZipFile(path) as archive:

        for entry in archive.infolist():

            if entry.is_dir():
                continue

            if entry.file_size > 4 * 1024**2:
                continue

            # Archive filenames normally begin with
            # the object reference. Check that first
            # to avoid decoding irrelevant entries.

            filename = Path(entry.filename).name
            match = re.match(
                r"^(.+)_(?:permit|work|current_traffic_management|activity)_.+?_event_.+\\.json$",
                filename,
                re.IGNORECASE
            )

            reference = (
                match.group(1)
                if match else filename.split("_", 1)[0]
            )

            if not any(
                (kind, candidate) in wanted
                for candidate in (
                    reference,
                    reference.upper(),
                    reference.lower()
                )
            ):
                continue

            try:

                event = json.loads(
                    archive.read(entry)
                )

                (
                    object_type,
                    reference,
                    event_ref,
                    event_time,
                    event_type,
                    data
                ) = decode_event(event)

            except (
                ValueError, KeyError,
                TypeError, OverflowError
            ):
                continue

            lookup = (object_type, reference)
            target = wanted.get(lookup)

            if not target:
                continue

            object_id, expected_ref, expected_time = target

            if (
                expected_ref != event_ref
                or expected_time != event_time
            ):
                continue

            pending.append((
                lookup,
                object_id,
                event_ref,
                event_time,
                classify_impact(data, object_type)
            ))

            if len(pending) >= BATCH:

                updated += flush(
                    db, pending, wanted
                )

    if pending:
        updated += flush(db, pending, wanted)

    return updated


def main():

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(message)s"
    )

    if not Path("/srv/storage").is_mount():
        raise RuntimeError("Archive HDD not mounted")

    verified = json.loads(
        (ROOT / "verified.json").read_text()
    )

    recovered = json.loads(
        (ROOT / "recovered-archives.json").read_text()
    )

    keys = sorted(
        set(verified) | set(recovered),
        key=lambda k: (
            k.split("/")[1],
            k.split("/")[2],
            k.split("/")[0]
        ),
        reverse=True
    )

    db = sqlite3.connect(DATABASE, timeout=30)
    db.execute("PRAGMA busy_timeout=30000")
    db.execute("PRAGMA synchronous=FULL")

    wanted = targets(db)

    logging.info(
        "Records requiring enrichment: %s",
        f"{len(wanted):,}"
    )

    total = 0

    for number, key in enumerate(keys, 1):

        if not wanted:
            break

        if key in verified:

            path = ROOT / key
            checksum = verified[key]["sha256"]

        else:

            path = ROOT / recovered[key]["recovered_path"]
            checksum = recovered[key]["recovered_sha256"]

        logging.info(
            "[%s/%s] %s",
            number, len(keys), key
        )

        updated = enrich_archive(
            db, key, path, checksum, wanted
        )

        total += updated

        logging.info(
            "Updated=%s Total=%s Outstanding=%s",
            f"{updated:,}",
            f"{total:,}",
            f"{len(wanted):,}"
        )

    logging.info("Enrichment complete")
    logging.info("Total updated: %s", total)
    logging.info("Outstanding: %s", len(wanted))

    db.close()


if __name__ == "__main__":
    main()
