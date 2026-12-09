"""Date-aware Street Manager restriction classification."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

UK = ZoneInfo("Europe/London")


def parse_date(value):

    if not value:
        return None

    try:
        result = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

        if result.tzinfo is None:
            return None

        return result.astimezone(UK)

    except (ValueError, TypeError, AttributeError, OverflowError):
        return None


def restriction_status(payload, now=None):

    now = now or datetime.now(timezone.utc)
    now = now.astimezone(UK)

    state = payload.get("state")
    dates = payload.get("dates") or {}

    start = parse_date(dates.get("start_date"))
    end = parse_date(dates.get("end_date"))

    actual_start = parse_date(dates.get("actual_start"))
    actual_end = parse_date(dates.get("actual_end"))

    if state == "inactive":
        return "inactive"

    if actual_end and actual_end <= now:
        return "reported_ended"

    if state == "pending":
        return "unapproved"

    if state == "in_progress":

        if actual_start and actual_start > now:
            return "date_conflict"

        if end and end.date() < now.date():
            return "overdue_unconfirmed"

        return "reported_in_progress"

    if state in {"planned", "scheduled"}:

        if not start or not end:
            return "date_unknown"

        if end < start:
            return "date_conflict"

        if end.date() < now.date():
            return "expired"

        if start.date() > now.date():
            return "upcoming"

        if state == "scheduled":
            return "scheduled_today"

        return "planned_today"

    return "unknown"


DEFAULT_VISIBLE = {
    "reported_in_progress",
    "scheduled_today",
    "planned_today"
}


def visible(payload, now=None, include_overdue=False):

    if payload.get("priority", 0) <= 0:
        return False

    status = restriction_status(payload, now)

    if status in DEFAULT_VISIBLE:
        return True

    if include_overdue and status == "overdue_unconfirmed":
        return True

    return False
