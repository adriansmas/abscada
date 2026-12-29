import re
from datetime import datetime
from pathlib import Path
import abscada
from abscada.local_time import local_time


def test_any_date_has_a_local_time():
    now = datetime(2026, 7, 1, 12, 30, 15, 250000).timestamp()
    assert local_time(now).replace(tzinfo=None) == datetime(2026, 7, 1, 12, 30, 15, 250000)
    for timestamp in (0.0, 1.0, 3600.5, -86400.0 * 400):
        assert abs(local_time(timestamp).timestamp() - timestamp) < 1e-5


def test_nobody_converts_to_local_time_alone():
    """``fromtimestamp`` without a zone works here and fails on Windows with dates near 1970."""
    alone = re.compile(r"fromtimestamp\((?:[^()]|\([^()]*\))*\)")
    for path in Path(abscada.__file__).parent.rglob("*.py"):
        for call in alone.findall(path.read_text(encoding="utf-8")):
            assert "utc" in call, f"{path.name}: {call}"
