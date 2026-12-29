"""Times of the archive (seconds since 1970, UTC) as the local time that people read."""
from datetime import datetime, timedelta, timezone

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def local_time(timestamp):
    """The local date and time, with its offset. ``datetime.fromtimestamp`` alone fails on Windows
    with dates near 1970 or before, which a computer without its clock battery does produce."""
    moment = _EPOCH + timedelta(seconds=timestamp)
    try:
        return moment.astimezone()
    except (OSError, OverflowError):     # Windows knows no local time for it: with the offset of today
        return moment.astimezone(datetime.now(timezone.utc).astimezone().tzinfo)
