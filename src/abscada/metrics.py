"""Small helpers for the times a Runtime reports about itself."""


def percentile(values, fraction):
    """The value below which ``fraction`` of ``values`` lies, or None without values."""
    values = sorted(values)
    return values[min(len(values) - 1, int(fraction * len(values)))] if values else None


def milliseconds(seconds):
    return None if seconds is None else round(seconds * 1000, 1)
