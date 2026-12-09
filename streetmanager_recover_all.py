"""Automatically recover defective Street Manager archives."""

import json
import subprocess
import sys

from streetmanager_repair import ROOT, REPORT, check_storage


def main():

    check_storage()

    failures = {
        json.loads(line)["key"]
        for line in (
            ROOT / "failed-archives.jsonl"
        ).read_text().splitlines()
        if line.strip()
    }

    keys = sorted(failures, reverse=True)

    recovered = 0
    skipped = 0
    failed = []

    for number, key in enumerate(keys, 1):

        records = (
            json.loads(REPORT.read_text())
            if REPORT.exists() else {}
        )

        print(
            f"\n[{number}/{len(keys)}] {key}",
            flush=True
        )

        if key in records:

            target = ROOT / records[key]["recovered_path"]

            if (
                target.is_file()
                and target.stat().st_size
                    == records[key]["recovered_bytes"]
            ):
                print("Already recovered", flush=True)
                skipped += 1
                continue

            print("Existing recovery requires inspection")
            failed.append(key)
            continue

        check_storage()

        result = subprocess.run([
            sys.executable,
            "-u",
            "streetmanager_repair.py",
            "--key", key
        ])

        if result.returncode != 0:

            print(
                "Trying full central directory rebuild",
                flush=True
            )

            result = subprocess.run([
                sys.executable,
                "-u",
                "streetmanager_rebuild.py",
                "--key", key
            ])

        records = (
            json.loads(REPORT.read_text())
            if REPORT.exists() else {}
        )

        if result.returncode == 0 and key in records:

            recovered += 1

            print("SUCCESS:", key, flush=True)

        else:

            failed.append(key)

            print("UNRECOVERED:", key, flush=True)

    print("\nRECOVERY SUMMARY")
    print("Already recovered:", skipped)
    print("Newly recovered:", recovered)
    print("Unrecovered:", len(failed))

    for key in failed:
        print("OUTSTANDING:", key)

    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
