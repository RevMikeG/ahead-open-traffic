import json
import zipfile
import time

from collections import Counter

path = "data/streetmanager/archive/permit-2026-11.zip"

events = Counter()
statuses = Counter()
combinations = Counter()
traffic = Counter()
current_traffic = Counter()
geometry = Counter()
fields = Counter()
errors = Counter()

started = time.monotonic()

with zipfile.ZipFile(path) as z:

    for i, entry in enumerate(z.infolist(), 1):

        if entry.is_dir():
            continue

        try:
            with z.open(entry) as f:
                event = json.load(f)

            data = event["object_data"]

            kind = event.get("event_type")
            permit = data.get("permit_status")
            work = data.get("work_status_ref")

            events[kind] += 1
            statuses[work] += 1
            combinations[(kind, permit, work)] += 1

            traffic[data.get(
                "traffic_management_type_ref"
            )] += 1

            current_traffic[data.get(
                "current_traffic_management_type_ref"
            )] += 1

            coords = data.get(
                "works_location_coordinates"
            )

            if isinstance(coords, str):
                geometry[coords.split("(")[0].strip()] += 1
            else:
                geometry[type(coords).__name__] += 1

            fields.update(data.keys())

        except Exception as exc:
            errors[type(exc).__name__] += 1

        if i % 100000 == 0:
            elapsed = time.monotonic() - started
            print(
                f"Scanned {i:,} notifications "
                f"({i/max(elapsed, 0.001):,.0f}/sec)",
                flush=True
            )

def report(title, counter):
    print("\n" + title)
    for key, count in counter.most_common():
        print(f"{count:10,}  {key}")

report("EVENT TYPES", events)
report("WORK STATUSES", statuses)
report("PLANNED TRAFFIC MANAGEMENT", traffic)
report("CURRENT TRAFFIC MANAGEMENT", current_traffic)
report("GEOMETRY TYPES", geometry)
report("OBJECT DATA FIELDS", fields)
report("EVENT / PERMIT / WORK STATUS COMBINATIONS", combinations)
report("ERRORS", errors)

print(
    "\nElapsed:",
    round(time.monotonic() - started, 1),
    "seconds"
)
