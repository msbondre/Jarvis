"""Time handling shared by memory, tasks and the scheduler.

Everything is STORED in UTC as "YYYY-MM-DDTHH:MM:SSZ" (fixed-width, so string comparison orders correctly) and
shown/parsed in the user's local time. Naive datetimes always mean *local wall-clock time*.
"""

from datetime import datetime, timezone

FMT = "%Y-%m-%dT%H:%M:%SZ"


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def to_db(dt: datetime) -> str:
    """Aware -> UTC. Naive -> interpreted as local time (the OS applies the right daylight-saving rule)."""
    return dt.astimezone(timezone.utc).strftime(FMT)


def from_db(value: str) -> datetime:
    return datetime.strptime(value, FMT).replace(tzinfo=timezone.utc)


def parse_iso(value: str) -> datetime:
    """Accepts '...Z', an offset like '+05:30', or a naive local time; returns an aware datetime."""
    v = value.strip()
    if v.endswith(("Z", "z")):
        v = v[:-1] + "+00:00"
    dt = datetime.fromisoformat(v)
    return dt if dt.tzinfo else dt.astimezone()  # naive => local


def local(dt: datetime) -> datetime:
    """An aware datetime as naive local wall-clock time."""
    return dt.astimezone().replace(tzinfo=None)
