"""Rebuild a truncated Street Manager ZIP central directory."""

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import tempfile
import time
import zipfile
import zlib

from pathlib import Path

from streetmanager_repair import (
    ROOT,
    REPORT,
    check_storage,
    digest,
    end_records,
    save_report
)

LOCAL = struct.Struct("<4s5H3I2H")
CENTRAL = struct.Struct("<4s6H3I5H2I")

MAX_ENTRY = 4 * 1024 * 1024


def read_exact(f, size):
    data = f.read(size)

    if len(data) != size:
        raise ValueError("Unexpected end of file")

    return data


def rebuild_directory(source, directory):

    count = 0
    uncompressed_total = 0
    started = time.monotonic()

    with source.open("rb") as f:

        while True:

            offset = f.tell()
            signature = read_exact(f, 4)

            if signature == b"PK\x01\x02":
                print("Original central directory reached")
                break

            if signature != b"PK\x03\x04":
                raise ValueError(
                    f"Unexpected signature at {offset}: "
                    f"{signature.hex()}"
                )

            fields = LOCAL.unpack(
                signature + read_exact(f, 26)
            )

            (
                _,
                version,
                flags,
                method,
                mtime,
                mdate,
                header_crc,
                header_compressed,
                header_uncompressed,
                name_length,
                extra_length
            ) = fields

            name = read_exact(f, name_length)
            extra = read_exact(f, extra_length)

            if not name.endswith(b".json"):
                raise ValueError(
                    f"Unexpected entry: {name!r}"
                )

            if flags & 1:
                raise ValueError("Encrypted entry")

            if method != 8:
                raise ValueError(
                    f"Unsupported compression: {method}"
                )

            if (
                header_compressed == 0xffffffff
                or header_uncompressed == 0xffffffff
                or offset >= 0xffffffff
            ):
                raise ValueError(
                    "ZIP64 local entry not supported"
                )

            data_start = f.tell()

            decoder = zlib.decompressobj(-15)

            crc = 0
            length = 0

            while not decoder.eof:

                chunk = f.read(4096)

                if not chunk:
                    raise ValueError(
                        "Truncated compressed notification"
                    )

                output = decoder.decompress(
                    chunk,
                    MAX_ENTRY - length + 1
                )

                length += len(output)
                crc = zlib.crc32(output, crc)

                if length > MAX_ENTRY:
                    raise ValueError(
                        "Notification exceeds safety limit"
                    )

                if decoder.unconsumed_tail and not decoder.eof:
                    raise ValueError(
                        "Notification exceeds safety limit"
                    )

            if decoder.unused_data:
                f.seek(-len(decoder.unused_data), 1)

            compressed = f.tell() - data_start

            if flags & 8:

                first = read_exact(f, 4)

                if first == b"PK\x07\x08":
                    expected_crc = struct.unpack(
                        "<I", read_exact(f, 4)
                    )[0]
                else:
                    expected_crc = struct.unpack(
                        "<I", first
                    )[0]

                expected_compressed, expected_length = (
                    struct.unpack(
                        "<II", read_exact(f, 8)
                    )
                )

            else:

                expected_crc = header_crc
                expected_compressed = header_compressed
                expected_length = header_uncompressed

            if (
                crc != expected_crc
                or compressed != expected_compressed
                or length != expected_length
            ):
                raise ValueError(
                    f"CRC or size mismatch at {offset}: "
                    f"{name!r}"
                )

            directory.write(CENTRAL.pack(
                b"PK\x01\x02",
                0x032d,
                version,
                flags,
                method,
                mtime,
                mdate,
                crc,
                compressed,
                length,
                len(name),
                0,
                0,
                0,
                0,
                0x81a40000,
                offset
            ))

            directory.write(name)

            count += 1
            uncompressed_total += length

            if count % 100000 == 0:

                elapsed = time.monotonic() - started

                print(
                    f"Validated {count:,} entries "
                    f"({count / max(elapsed, 0.001):,.0f}/sec)",
                    flush=True
                )

    return offset, count, uncompressed_total


def rebuild(key):

    if not re.fullmatch(
        r"(permit|activity)/\d{4}/\d{2}\.zip", key
    ):
        raise ValueError("Invalid archive key")

    inventory = {
        item["key"]: item
        for item in json.loads(
            (ROOT / "inventory.json").read_text()
        )
    }

    item = inventory[key]

    source = ROOT / (key + ".part")
    target = (ROOT / key).with_suffix(".recovered.zip")
    temporary = target.with_suffix(".rebuild.tmp")

    if target.exists():
        raise ValueError("Recovered archive already exists")

    if source.stat().st_size != int(item["bytes"]):
        raise ValueError("Original file size mismatch")

    check_storage(source.stat().st_size * 2)

    md5 = digest(source, "md5")

    if md5 != str(item["etag"]).strip('"'):
        raise ValueError("Original MD5 mismatch")

    print("Original checksum confirmed")

    with tempfile.TemporaryFile(
        dir=source.parent
    ) as directory:

        offset, count, total = rebuild_directory(
            source, directory
        )

        directory_size = directory.tell()

        print("Local entries recovered:", f"{count:,}")
        print("Data section size:", offset)
        print("New directory size:", directory_size)

        directory.seek(0)

        with temporary.open("wb") as out:

            with source.open("rb") as f:

                remaining = offset

                while remaining:

                    block = read_exact(
                        f, min(8 * 1024**2, remaining)
                    )

                    out.write(block)
                    remaining -= len(block)

            shutil.copyfileobj(
                directory, out, 8 * 1024**2
            )

            out.write(end_records(
                offset,
                directory_size,
                count,
                offset + directory_size
            ))

            out.flush()
            os.fsync(out.fileno())

    print("Performing independent ZIP validation")

    with zipfile.ZipFile(temporary) as z:

        if len(z.infolist()) != count:
            raise ValueError("Entry count mismatch")

        failed = z.testzip()

        if failed is not None:
            raise ValueError(f"ZIP CRC failure: {failed}")

    recovered_sha256 = digest(temporary)

    temporary.replace(target)

    records = (
        json.loads(REPORT.read_text())
        if REPORT.exists() else {}
    )

    records[key] = {
        "status": "recovered",
        "method": "local_header_rebuild",
        "original_md5": md5,
        "original_bytes": source.stat().st_size,
        "recovered_path": str(target.relative_to(ROOT)),
        "recovered_bytes": target.stat().st_size,
        "recovered_sha256": recovered_sha256,
        "entries": count,
        "uncompressed_bytes": total,
        "recovered_at": int(time.time())
    }

    save_report(records)

    print(f"RECOVERED: {key} ({count:,} entries)")


if __name__ == "__main__":

    parser = argparse.ArgumentParser()
    parser.add_argument("--key", required=True)

    args = parser.parse_args()

    rebuild(args.key)
