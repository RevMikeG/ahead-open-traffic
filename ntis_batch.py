"""Durable NTIS batch processing with per-payload isolation."""

import gzip
import sqlite3
from contextlib import closing
from xml.etree.ElementTree import ParseError

PAYLOAD_ERRORS = (
    ValueError,
    TypeError,
    OverflowError,
    OSError,
    EOFError,
    ParseError,
)


def run_batch(db, inbox, rows, process_one, record_error):
    if not rows:
        return 0, 0

    completed = errors = 0

    with closing(sqlite3.connect(
        inbox.resolve().as_uri() + "?mode=ro",
        uri=True,
        timeout=15
    )) as source:

        with db:
            db.execute("BEGIN IMMEDIATE")

            for digest, received in rows:
                row = source.execute(
                    "SELECT payload FROM inbox WHERE digest=?",
                    (digest,)
                ).fetchone()

                if row is None:
                    continue

                db.execute("SAVEPOINT ntis_payload")

                try:
                    process_one(
                        db, digest, received,
                        gzip.decompress(row[0])
                    )

                except PAYLOAD_ERRORS as exc:
                    db.execute("ROLLBACK TO ntis_payload")
                    record_error(
                        db, digest, type(exc).__name__
                    )
                    errors += 1

                finally:
                    db.execute("RELEASE ntis_payload")

                completed += 1

    return completed, errors
