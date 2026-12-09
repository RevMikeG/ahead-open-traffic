"""Resumable Street Manager historical archive downloader."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import time
import zipfile

from pathlib import Path, PurePosixPath
from urllib.parse import quote

BASE = "https://opendata.manage-roadworks.service.gov.uk/"
MOUNT = Path("/srv/storage")

ROOT = Path(
    "data/streetmanager/archive"
).resolve()

INVENTORY = ROOT / "inventory.json"
VERIFIED = ROOT / "verified.json"

MIN_FREE = 20 * 1024**3


def check_storage(required=0):

    if not os.path.ismount(MOUNT):
        raise RuntimeError("Archive HDD is not mounted")

    if not ROOT.is_relative_to(MOUNT):
        raise RuntimeError("Archive directory is not on HDD")

    if shutil.disk_usage(ROOT).free < MIN_FREE + required:
        raise RuntimeError("Insufficient HDD space")


def save_verified(records):

    temporary = VERIFIED.with_suffix(".tmp")

    temporary.write_text(
        json.dumps(records, indent=2)
    )

    temporary.replace(VERIFIED)


def checksum(path):

    digest = hashlib.sha256()

    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024**2), b""):
            digest.update(block)

    return digest.hexdigest()


def verify_zip(path, expected):

    if path.stat().st_size != expected:
        raise ValueError("Archive size mismatch")

    with zipfile.ZipFile(path) as archive:

        failed = archive.testzip()

        if failed is not None:
            raise ValueError("ZIP member failed CRC check")

    return checksum(path)


def download(item, records):

    check_storage()

    key = item["key"]
    parts = PurePosixPath(key)

    if (
        parts.is_absolute()
        or ".." in parts.parts
        or len(parts.parts) != 3
        or parts.parts[0] not in {"permit", "activity"}
        or parts.suffix != ".zip"
    ):
        raise ValueError("Unexpected archive path")

    expected = int(item["bytes"])

    target = ROOT / key
    target.parent.mkdir(parents=True, exist_ok=True)

    if not target.resolve().is_relative_to(ROOT):
        raise RuntimeError("Unsafe destination")

    partial = target.with_suffix(".zip.part")

    previous = records.get(key, {})

    if target.exists():

        if (
            previous.get("bytes") == expected
            and previous.get("etag") == item.get("etag")
            and previous.get("sha256")
            and target.stat().st_size == expected
            and previous.get("mtime_ns") == target.stat().st_mtime_ns
        ):
            print("SKIP:", key, flush=True)
            return

        print("Verifying existing:", key, flush=True)
        digest = verify_zip(target, expected)

    else:

        existing = (
            partial.stat().st_size
            if partial.exists() else 0
        )

        if existing > expected:
            raise RuntimeError("Partial file exceeds expected size")

        check_storage(expected - existing)

        if existing < expected:

            subprocess.run([
                "curl",
                "--fail",
                "--location",
                "--retry", "5",
                "--retry-delay", "5",
                "--connect-timeout", "30",
                "--limit-rate", "10M",
                "--continue-at", "-",
                "--output", str(partial),
                BASE + quote(key, safe="/")
            ], check=True)

        print("Verifying ZIP:", key, flush=True)

        digest = verify_zip(partial, expected)

        partial.replace(target)

    records[key] = {
        "bytes": expected,
        "etag": item.get("etag"),
        "sha256": digest,
        "mtime_ns": target.stat().st_mtime_ns,
        "verified_at": int(time.time())
    }

    save_verified(records)

    print("VERIFIED:", key, flush=True)


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--year", type=int,
        help="Download only this year"
    )

    args = parser.parse_args()

    check_storage()

    items = json.loads(INVENTORY.read_text())

    records = (
        json.loads(VERIFIED.read_text())
        if VERIFIED.exists() else {}
    )

    items = [
        item for item in items
        if item["key"].endswith(".zip")
        and item["key"].split("/")[0]
        in {"permit", "activity"}
        and (
            args.year is None
            or item["key"].split("/")[1]
            == str(args.year)
        )
    ]

    items.sort(
        key=lambda item: (
            item["key"].split("/")[1],
            item["key"].split("/")[2],
            item["key"].split("/")[0]
        ),
        reverse=True
    )

    total = sum(int(item["bytes"]) for item in items)

    print("Archive files:", len(items))
    print(f"Archive size: {total / 1024**3:.2f} GiB")
    print("Destination:", ROOT)

    for number, item in enumerate(items, 1):

        print(
            f"\n[{number}/{len(items)}] "
            f"{item['key']}",
            flush=True
        )

        try:
            download(item, records)
        except (zipfile.BadZipFile, ValueError) as exc:
            print(f"FAILED: {item['key']}: {exc}", flush=True)

            with (ROOT / "failed-archives.jsonl").open("a") as f:
                f.write(json.dumps({
                    "key": item["key"],
                    "error": str(exc),
                    "timestamp": int(time.time())
                }) + "\n")

            print("Skipping defective archive", flush=True)
            continue

    missing = [
        item["key"] for item in items
        if item["key"] not in records
    ]

    print("\nDOWNLOAD SUMMARY")
    print("Selected:", len(items))
    print("Verified:", len(items) - len(missing))
    print("Outstanding:", len(missing))

    for key in missing:
        print("OUTSTANDING:", key)

    if missing:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
