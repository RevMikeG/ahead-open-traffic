import json
import time
import xml.etree.ElementTree as ET

from collections import defaultdict
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

BASE = "https://opendata.manage-roadworks.service.gov.uk/"
NS = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}

OUTPUT = Path("data/streetmanager/archive/inventory.json")
OUTPUT.parent.mkdir(parents=True, exist_ok=True)

files = []
summary = defaultdict(lambda: {"files": 0, "bytes": 0})

for category in ("permit", "activity"):
    for year in range(2020, 2027):

        prefix = f"{category}/{year}/"
        token = None

        print(f"Scanning {prefix}", flush=True)

        while True:
            params = {
                "list-type": "2",
                "prefix": prefix,
                "max-keys": 1000
            }

            if token:
                params["continuation-token"] = token

            url = BASE + "?" + urlencode(params)

            for attempt in range(3):
                try:
                    with urlopen(url, timeout=60) as response:
                        root = ET.fromstring(response.read())
                    break
                except Exception:
                    if attempt == 2:
                        raise
                    time.sleep(2 ** attempt)

            for item in root.findall("s3:Contents", NS):
                key = item.findtext("s3:Key", namespaces=NS)
                size = int(item.findtext("s3:Size", "0", NS))

                if not key or key.endswith("/") or size == 0:
                    continue

                files.append({
                    "key": key,
                    "bytes": size,
                    "modified": item.findtext(
                        "s3:LastModified", namespaces=NS
                    ),
                    "etag": item.findtext(
                        "s3:ETag", namespaces=NS
                    )
                })

                group = summary[(category, year)]
                group["files"] += 1
                group["bytes"] += size

            if root.findtext(
                "s3:IsTruncated", namespaces=NS
            ) != "true":
                break

            next_token = root.findtext(
                "s3:NextContinuationToken",
                namespaces=NS
            )

            if not next_token or next_token == token:
                raise RuntimeError("Invalid pagination token")

            token = next_token
            time.sleep(0.2)

temp = OUTPUT.with_suffix(".tmp")
temp.write_text(json.dumps(files, indent=2))
temp.replace(OUTPUT)

print("\nARCHIVE SUMMARY")
print("-" * 55)

for (category, year), stats in sorted(summary.items()):
    print(
        f"{category:10} {year} "
        f"{stats['files']:8,} files "
        f"{stats['bytes']/1024**3:10.3f} GiB"
    )

total = sum(f["bytes"] for f in files)

print("-" * 55)
print(f"Total files: {len(files):,}")
print(f"Total archive size: {total/1024**3:.3f} GiB")
print(f"Inventory saved: {OUTPUT}")

print("\nLATEST 10 PERMIT FILES")

for item in sorted(
    (f for f in files if f["key"].startswith("permit/")),
    key=lambda f: f["key"],
    reverse=True
)[:10]:
    print(
        f"{item['bytes']/1024**2:8.2f} MiB",
        item["key"]
    )
