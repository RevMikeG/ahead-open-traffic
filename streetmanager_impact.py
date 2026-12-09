"""Classify Street Manager restrictions by affected road users."""


def classify_impact(data, object_type):

    if object_type == "PERMIT":

        location = data.get("works_location_type")

        footway = str(
            data.get("close_footway_ref") or ""
        ).lower()

    else:

        location = data.get("activity_location_type")
        footway = ""

    locations = {
        item.strip().lower()
        for item in str(location or "").split(",")
        if item.strip()
    }

    carriageway = "carriageway" in locations

    pedestrian = bool(
        locations & {"footway", "footpath"}
    ) or footway.startswith("yes")

    cycling = "cycleway" in locations

    if carriageway:
        impact = "carriageway"

    elif pedestrian or cycling:
        impact = "non_carriageway"

    elif locations:
        impact = "off_carriageway"

    else:
        impact = "unknown"

    return {
        "location_type": location,
        "affected_locations": sorted(locations),
        "road_impact": impact,
        "carriageway_affected": carriageway,
        "pedestrian_affected": pedestrian,
        "cycleway_affected": cycling,
        "footway_closure": footway.startswith("yes")
    }
