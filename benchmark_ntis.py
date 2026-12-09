import sqlite3
import tempfile
import time
from pathlib import Path

import ntis_processor
import ntis_vms
import ntis_fused

SOURCE = Path("data/ntis/inbox.sqlite3").resolve()
SAMPLE = 5000

with tempfile.TemporaryDirectory(
    prefix="ntis-benchmark-",
    dir="."
) as tmp:

    directory = Path(tmp)
    inbox = directory / "inbox.sqlite3"

    print("Preparing historical sample...", flush=True)

    source = sqlite3.connect(inbox)

    source.execute(
        "ATTACH DATABASE ? AS original",
        (SOURCE.as_uri() + "?mode=ro",)
    )

    source.execute("""
        CREATE TABLE inbox (
            digest TEXT PRIMARY KEY,
            received INTEGER NOT NULL,
            payload BLOB NOT NULL
        )
    """)

    source.execute("""
        INSERT INTO inbox
        SELECT digest, received, payload
        FROM original.inbox
        ORDER BY received DESC, digest DESC
        LIMIT ?
    """, (SAMPLE,))

    source.execute("""
        CREATE INDEX idx_received
        ON inbox(received, digest)
    """)

    source.commit()

    count = source.execute(
        "SELECT COUNT(*) FROM inbox"
    ).fetchone()[0]

    source.close()

    print("Sample payloads:", count)

    db = ntis_processor.connect(
        directory / "live.sqlite3"
    )

    def benchmark(name, function, batch):
        started = time.monotonic()
        total = errors = 0

        while True:
            n, e = function(db, inbox, batch=batch)
            total += n
            errors += e

            if n < batch:
                break

        elapsed = time.monotonic() - started

        print(
            name,
            "| Payloads:", total,
            "| Errors:", errors,
            "| Seconds:", round(elapsed, 2),
            "| Rate:", round(total / max(elapsed, 0.001), 2),
            flush=True
        )

        return elapsed

    started = time.monotonic()

    benchmark("Main processor", ntis_processor.catchup, 200)
    benchmark("VMS processor", ntis_vms.catchup, 200)
    benchmark("Fused processor", ntis_fused.catchup, 50)

    elapsed = time.monotonic() - started

    print("\n=== OVERALL BASELINE ===")
    print("Source payloads:", count)
    print("Total seconds:", round(elapsed, 2))
    print("Combined throughput:",
          round(count / max(elapsed, 0.001), 2),
          "payloads/sec")

    db.close()
