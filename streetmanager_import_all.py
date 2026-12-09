"""Resumable historical Street Manager production import."""

import argparse
import hashlib
import json
import shutil
import time
import zipfile

from pathlib import Path

import streetmanager_production as production

ROOT = Path("data/streetmanager/archive")
BATCH = 2000
MIN_FREE = 20 * 1024**3


def check_storage():

    if not Path("/srv/storage").is_mount():
        raise RuntimeError("Archive HDD not mounted")

    if not ROOT.resolve().is_relative_to(
        Path("/srv/storage")
    ):
        raise RuntimeError("Archive path not on HDD")

    if shutil.disk_usage(
        production.DATABASE.parent
    ).free < MIN_FREE:
        raise RuntimeError(
            "Production SSD free space below 20 GiB"
        )


def sha256(path):

    digest = hashlib.sha256()

    with path.open("rb") as f:

        for block in iter(
            lambda: f.read(8 * 1024**2), b""
        ):
            digest.update(block)

    return digest.hexdigest()


def import_archive(db, key, path, expected_hash):

    progress = db.execute("""
        SELECT scanned, updated, ignored,
               rejected, complete
        FROM import_progress
        WHERE archive_key=? AND sha256=?
    """, (key, expected_hash)).fetchone()

    if progress and progress[4]:

        print("ALREADY IMPORTED:", key)
        return

    print("Verifying SHA-256:", key, flush=True)

    if sha256(path) != expected_hash:
        raise ValueError("Archive checksum mismatch")

    with db:

        db.execute("""
            INSERT OR IGNORE INTO import_progress (
                archive_key, sha256
            ) VALUES (?, ?)
        """, (key, expected_hash))

    scanned, updated, ignored, rejected = (
        progress[:4] if progress else (0, 0, 0, 0)
    )

    started = time.monotonic()

    with zipfile.ZipFile(path) as archive:

        entries = archive.infolist()
        total = len(entries)

        print(
            f"Entries: {total:,}; resuming at {scanned:,}",
            flush=True
        )

        for start in range(scanned, total, BATCH):

            check_storage()

            stop = min(start + BATCH, total)

            with db:

                for index in range(start, stop):

                    entry = entries[index]

                    if entry.is_dir():
                        continue

                    try:

                        if entry.file_size > 4 * 1024**2:
                            raise ValueError(
                                "Oversized notification"
                            )

                        event = json.loads(
                            archive.read(entry)
                        )

                        db.execute(
                            "SAVEPOINT notification"
                        )

                        try:

                            changed = production.apply_event(
                                db, event
                            )

                        except Exception:

                            db.execute(
                                "ROLLBACK TO notification"
                            )

                            db.execute(
                                "RELEASE notification"
                            )

                            raise

                        db.execute(
                            "RELEASE notification"
                        )

                        if changed:
                            updated += 1
                        else:
                            ignored += 1

                    except (
                        ValueError, KeyError,
                        TypeError, OverflowError
                    ) as exc:

                        rejected += 1

                        db.execute("""
                            INSERT OR REPLACE INTO
                            import_rejected
                            VALUES (?, ?, ?, ?, ?)
                        """, (
                            key, expected_hash,
                            index + 1,
                            entry.filename,
                            str(exc)
                        ))

                db.execute("""
                    UPDATE import_progress
                    SET scanned=?, updated=?,
                        ignored=?, rejected=?
                    WHERE archive_key=? AND sha256=?
                """, (
                    stop, updated, ignored, rejected,
                    key, expected_hash
                ))

            if stop % 100000 == 0 or stop == total:

                elapsed = time.monotonic() - started

                print(
                    f"{stop:,}/{total:,} "
                    f"updated={updated:,} "
                    f"ignored={ignored:,} "
                    f"rejected={rejected:,} "
                    f"rate={(stop-scanned)/max(elapsed,0.001):,.0f}/sec",
                    flush=True
                )

    with db:

        db.execute("""
            UPDATE import_progress
            SET complete=1
            WHERE archive_key=? AND sha256=?
        """, (key, expected_hash))

    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    print("IMPORTED:", key, flush=True)


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument("--year", type=int)
    parser.add_argument("--limit", type=int)

    args = parser.parse_args()

    check_storage()

    inventory = {
        item["key"]: item
        for item in json.loads(
            (ROOT / "inventory.json").read_text()
        )
    }

    verified = json.loads(
        (ROOT / "verified.json").read_text()
    )

    recovered = json.loads(
        (ROOT / "recovered-archives.json").read_text()
    )

    keys = sorted(
        inventory,
        key=lambda key: (
            key.split("/")[1],
            key.split("/")[2],
            key.split("/")[0]
        ),
        reverse=True
    )

    if args.year:
        keys = [
            key for key in keys
            if key.split("/")[1] == str(args.year)
        ]

    db = production.initialise()

    processed = 0
    missing = []

    for key in keys:

        if key in verified:

            path = ROOT / key
            expected_hash = verified[key]["sha256"]

        elif key in recovered:

            record = recovered[key]

            path = ROOT / record["recovered_path"]
            expected_hash = record["recovered_sha256"]

        else:

            print("MISSING ARCHIVE:", key)
            missing.append(key)
            continue

        completed = db.execute("""
            SELECT complete FROM import_progress
            WHERE archive_key=? AND sha256=?
        """, (key, expected_hash)).fetchone()

        if completed and completed[0]:
            continue

        print("\nARCHIVE:", key, flush=True)

        import_archive(
            db, key, path, expected_hash
        )

        processed += 1

        if args.limit and processed >= args.limit:
            break

    print("\nPRODUCTION DATABASE")

    for row in db.execute("""
        SELECT object_type, state, COUNT(*)
        FROM objects
        GROUP BY object_type, state
        ORDER BY object_type, state
    """):
        print(row)

    print("Spatially indexed:", db.execute(
        "SELECT COUNT(*) FROM spatial_index"
    ).fetchone()[0])

    print("Completed imports:", db.execute("""
        SELECT COUNT(*) FROM import_progress
        WHERE complete=1
    """).fetchone()[0])

    print("Rejected notifications:", db.execute("""
        SELECT COUNT(*) FROM import_rejected
    """).fetchone()[0])

    print("Missing archives encountered:", len(missing))

    print("Integrity:", db.execute(
        "PRAGMA quick_check"
    ).fetchone()[0])

    db.close()

    if missing:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
