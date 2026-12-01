"""Time conversions between Odoo, the local working day, and Timefold.

Odoo stores each datetime in UTC without a time zone. Timefold uses ISO 8601
instants with an offset. A working day is given in local hours.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

ODOO_FORMAT = "%Y-%m-%d %H:%M:%S"


def tz(name: str) -> ZoneInfo:
    """Return the time zone for an IANA name. ``load_config`` validates the name."""
    return ZoneInfo(name)


def from_odoo(value: str | None) -> datetime | None:
    """Parse an Odoo datetime string into an aware UTC datetime."""
    if not value:
        return None
    return datetime.strptime(value, ODOO_FORMAT).replace(tzinfo=timezone.utc)


def to_odoo(value: datetime | None) -> str | None:
    """Format a datetime as the naive UTC string that Odoo stores."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime(ODOO_FORMAT)


def to_timefold(value: datetime | None) -> str | None:
    """Format a datetime as an ISO 8601 instant in UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def from_timefold(value: str | None) -> datetime | None:
    """Parse an ISO 8601 instant into an aware UTC datetime."""
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def local_hour(day: date, hour: float, zone: ZoneInfo) -> datetime:
    """Return a local hour on ``day`` as an aware UTC datetime.

    ``hour`` is a float, as Odoo stores a time of day: 8.5 is 08:30.
    """
    hours = int(hour)
    minutes = int(round((hour - hours) * 60))
    naive = datetime.combine(day, time(hour=hours % 24, minute=minutes))
    return naive.replace(tzinfo=zone).astimezone(timezone.utc)


def local_date(value: datetime, zone: ZoneInfo) -> date:
    """Return the local calendar day of a datetime. A naive value is UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(zone).date()


def day_bounds(day: date, zone: ZoneInfo) -> tuple[datetime, datetime]:
    """Return the start and the end of a local day as aware UTC datetimes."""
    return local_hour(day, 0.0, zone), local_hour(day + timedelta(days=1), 0.0, zone)


def iso_duration(minutes: float) -> str:
    """Format whole minutes as an ISO 8601 duration: 90 becomes PT1H30M."""
    total = int(round(minutes or 0))
    hours, rest = divmod(max(total, 0), 60)
    if hours and rest:
        return f"PT{hours}H{rest}M"
    if hours:
        return f"PT{hours}H"
    return f"PT{rest}M"


def duration_minutes(value: str | None) -> float:
    """Parse an ISO 8601 duration such as PT1H30M into minutes."""
    if not value or not value.startswith("PT"):
        return 0.0
    minutes, number = 0.0, ""
    for char in value[2:]:
        if char.isdigit() or char == ".":
            number += char
            continue
        if not number:
            continue
        amount, number = float(number), ""
        minutes += amount * 60 if char == "H" else amount if char == "M" else amount / 60
    return minutes


def next_weekday(today: date) -> date:
    """Return the first day after ``today`` that is not a Saturday or a Sunday."""
    day = today + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day
