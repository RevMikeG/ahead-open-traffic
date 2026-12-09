"""Owner-only, on-demand German motorway traffic bridge."""

import json
import re
from datetime import datetime, timezone
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError
from urllib.parse import urlencode

MAX_BYTES = 8 * 1024 * 1024
ROAD = re.compile(r'A[1-9][0-9]{0,2}')
ATTRIBUTION = (
    "Source: Die Autobahn GmbH des Bundes; "
    "normalised by Ahead (private evaluation only)"
)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def load(road):
    if not isinstance(road, str) or not ROAD.fullmatch(road):
        raise ValueError("Invalid German motorway")

    url = (
        "http://127.0.0.1:8766/v1/roads/DE?"
        + urlencode({"road": road})
    )

    request = Request(
        url,
        headers={"Accept": "application/json"}
    )

    with build_opener(NoRedirect()).open(
        request, timeout=150
    ) as response:
        raw = response.read(MAX_BYTES + 1)

    if len(raw) > MAX_BYTES:
        raise ValueError("German snapshot too large")

    doc = json.loads(raw)

    if (
        doc.get("schema_version") != 1
        or doc.get("country") != "DE"
        or doc.get("road_ref") != road
        or doc.get("redistribution_allowed") is not False
        or not isinstance(doc.get("incidents"), list)
    ):
        raise ValueError("Invalid German snapshot")

    now = datetime.now(timezone.utc)
    generated = datetime.fromisoformat(doc["generated_at"])
    expires = datetime.fromisoformat(doc["expires_at"])

    if not generated <= now < expires:
        raise ValueError("German snapshot expired")

    items = []

    for item in doc["incidents"]:
        if not isinstance(item, dict):
            continue

        if (
            item.get("country") != "DE"
            or item.get("road_ref") != road
            or item.get("redistribution_allowed") is not False
        ):
            continue

        item["navigation_eligible"] = False
        item["directionVerified"] = False
        item["approximate"] = True
        items.append(item)

    doc["incidents"] = items
    doc["private"] = True
    doc["navigation_eligible"] = False
    doc["attribution"] = ATTRIBUTION

    return doc
