"""Recover Street Manager archives missing ZIP end records."""

import argparse
import hashlib
import json
import mmap
import os
import re
import shutil
import struct
import time
import zipfile

from pathlib import Path

ROOT = Path("data/streetmanager/archive").resolve()
MOUNT = Path("/srv/storage")

CENTRAL = b"PK\x01\x02"
LOCAL = b"PK\x03\x04"

CENTRAL_HEADER = struct.Struct("<4s6H3I5H2I")

REPORT = ROOT / "recovered-archives.json"


def digest(path, algorithm="sha256"):
    h = hashlib.new(algorithm)

    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024**2), b""):
            h.update(block)

    return h.hexdigest()


def check_storage(required=0):

    if not os.path.ismount(MOUNT):
        raise RuntimeError("Archive HDD not mounted")

    if not ROOT.is_relative_to(MOUNT):
        raise RuntimeError("Archive path not on HDD")

    if shutil.disk_usage(ROOT).free < required + 20*1024**3:
        raise RuntimeError("Insufficient HDD space")


def find_directory(path):

    with path.open("rb") as f:
        with mmap.mmap(
            f.fileno(), 0, access=mmap.ACCESS_READ
        ) as mm:

            size = len(mm)

            if mm[:4] != LOCAL:
                raise ValueError("Missing initial ZIP header")

            candidate = mm.find(CENTRAL)

            while candidate >= 0:

                pos = candidate
                count = 0
                minimum_offset = size

                while pos + 46 <= size:

                    if mm[pos:pos+4] != CENTRAL:
                        break

                    fields = CENTRAL_HEADER.unpack_from(
                        mm, pos
                    )

                    name_len = fields[10]
                    extra_len = fields[11]
                    comment_len = fields[12]
                    disk = fields[13]
                    offset = fields[16]

                    next_pos = (
                        pos + 46
                        + name_len
                        + extra_len
                        + comment_len
                    )

                    if (
                        not name_len
                        or disk != 0
                        or offset >= candidate
                        or next_pos > size
                        or mm[offset:offset+4] != LOCAL
                    ):
                        break

                    name = mm[pos+46:pos+46+name_len]

                    if not name.endswith(b".json"):
                        break

                    # Check that the central directory
                    # filename matches the local header.

                    if offset + 30 > candidate:
                        break

                    local_name_len = struct.unpack_from(
                        "<H", mm, offset+26
                    )[0]

                    local_name = mm[
                        offset+30:
                        offset+30+local_name_len
                    ]

                    if name != local_name:
                        break

                    minimum_offset = min(
                        minimum_offset, offset
                    )

                    count += 1
                    pos = next_pos

                if (
                    count > 0
                    and pos == size
                    and minimum_offset == 0
                ):
                    return candidate, size-candidate, count

                # If this was a substantial directory
                # but did not reach EOF, do not attempt
                # to silently recover an incomplete subset.

                if count > 100:
                    print("DIRECTORY DIAGNOSTICS")
                    print("Archive size:", size)
                    print("Directory start:", candidate)
                    print("Valid entries:", count)
                    print("Stopped at:", pos)
                    print("Remaining bytes:", size-pos)
                    print("Minimum local offset:", minimum_offset)
                    print("Next bytes:", mm[pos:pos+128].hex(" "))

                    if pos + 46 <= size and mm[pos:pos+4] == CENTRAL:

                        fields = CENTRAL_HEADER.unpack_from(mm, pos)

                        name_len = fields[10]
                        extra_len = fields[11]
                        comment_len = fields[12]
                        disk = fields[13]
                        offset = fields[16]

                        name = mm[pos+46:pos+46+name_len]

                        print("Filename:", repr(name))
                        print("Filename length:", name_len)
                        print("Extra length:", extra_len)
                        print("Comment length:", comment_len)
                        print("Disk:", disk)
                        print("Local offset:", offset)
                        print("Local signature:", mm[offset:offset+4].hex())

                        if offset + 30 <= size:
                            local_len = struct.unpack_from(
                                "<H", mm, offset+26
                            )[0]

                            print("Local filename:", repr(
                                mm[offset+30:offset+30+local_len]
                            ))

                    raise ValueError(
                        "Central directory is incomplete "
                        "or contains unsupported entries"
                    )

                candidate = mm.find(
                    CENTRAL, candidate+4
                )

    raise ValueError(
        "Could not locate an intact central directory"
    )


def end_records(offset, size, count, original_size):

    result = bytearray()

    needs_zip64 = (
        count >= 0xffff
        or size >= 0xffffffff
        or offset >= 0xffffffff
    )

    if needs_zip64:

        result.extend(struct.pack(
            "<4sQ2H2I4Q",
            b"PK\x06\x06",
            44,
            45,
            45,
            0,
            0,
            count,
            count,
            size,
            offset
        ))

        result.extend(struct.pack(
            "<4sIQI",
            b"PK\x06\x07",
            0,
            original_size,
            1
        ))

    result.extend(struct.pack(
        "<4s4H2IH",
        b"PK\x05\x06",
        0,
        0,
        min(count, 0xffff),
        min(count, 0xffff),
        min(size, 0xffffffff),
        min(offset, 0xffffffff),
        0
    ))

    return result


def save_report(records):

    temporary = REPORT.with_suffix(".tmp")

    temporary.write_text(
        json.dumps(records, indent=2)
    )

    temporary.replace(REPORT)


def recover(key, item, records):

    if not re.fullmatch(
        r"(permit|activity)/\d{4}/\d{2}\.zip", key
    ):
        raise ValueError("Unexpected archive path")

    source = ROOT / (key + ".part")

    target = (ROOT / key).with_suffix(
        ".recovered.zip"
    )

    temporary = target.with_suffix(".tmp")

    if not source.exists():
        print("Missing original:", key)
        return

    expected = int(item["bytes"])
    actual = source.stat().st_size

    if actual != expected:
        print("Incomplete download:", key)
        return

    check_storage(actual)

    print("Checking original MD5", flush=True)

    md5 = digest(source, "md5")
    etag = str(item.get("etag", "")).strip('"')

    if md5 != etag:
        raise ValueError(
            "Original MD5 does not match source ETag"
        )

    previous = records.get(key, {})

    if (
        target.exists()
        and previous.get("original_md5") == md5
        and previous.get("recovered_sha256")
            == digest(target)
    ):
        print("Already recovered:", key)
        return

    if target.exists():
        raise ValueError(
            "Unrecognised recovered file already exists"
        )

    print("Locating central directory", flush=True)

    offset, size, count = find_directory(source)

    print("Directory offset:", offset)
    print("Directory size:", size)
    print("Notification entries:", f"{count:,}")

    print("Creating recovered archive", flush=True)

    shutil.copyfile(source, temporary)

    with temporary.open("ab") as f:
        f.write(end_records(
            offset, size, count, actual
        ))

    print("Validating recovered ZIP", flush=True)

    with zipfile.ZipFile(temporary) as z:

        entries = z.infolist()

        if len(entries) != count:
            raise ValueError("Recovered entry count mismatch")

        offsets = sorted(
            entry.header_offset for entry in entries
        )

        if len(set(offsets)) != count:
            raise ValueError("Duplicate local header offsets")

        if offsets[0] != 0:
            raise ValueError("Missing initial local entry")

        failed = z.testzip()

        if failed is not None:
            raise ValueError(
                "CRC failure: " + failed
            )

        uncompressed = sum(
            entry.file_size for entry in entries
        )

    sha256 = digest(temporary)

    temporary.replace(target)

    records[key] = {
        "status": "recovered",
        "original_md5": md5,
        "original_bytes": actual,
        "recovered_path": str(
            target.relative_to(ROOT)
        ),
        "recovered_bytes": target.stat().st_size,
        "recovered_sha256": sha256,
        "entries": count,
        "uncompressed_bytes": uncompressed,
        "recovered_at": int(time.time())
    }

    save_report(records)

    print(
        f"RECOVERED: {key} ({count:,} entries)",
        flush=True
    )


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--key",
        help="Recover a single archive"
    )

    args = parser.parse_args()

    check_storage()

    inventory = {
        item["key"]: item
        for item in json.loads(
            (ROOT / "inventory.json").read_text()
        )
    }

    records = (
        json.loads(REPORT.read_text())
        if REPORT.exists()
        else {}
    )

    if args.key:
        keys = [args.key]
    else:
        keys = set()

        for line in (
            ROOT / "failed-archives.jsonl"
        ).read_text().splitlines():

            keys.add(json.loads(line)["key"])

        keys = sorted(keys, reverse=True)

    errors = []

    for number, key in enumerate(keys, 1):

        print(
            f"\n[{number}/{len(keys)}] {key}",
            flush=True
        )

        try:
            recover(key, inventory[key], records)

        except (
            ValueError,
            zipfile.BadZipFile
        ) as exc:

            errors.append((key, str(exc)))

            print("RECOVERY FAILED:", exc, flush=True)

    print("\nRECOVERY SUMMARY")
    print("Recorded recoveries:", len(records))
    print("Errors:", len(errors))

    for key, error in errors:
        print(key, error)

    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
