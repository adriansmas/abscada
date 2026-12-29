"""Cyclic recording: fixed grid, one transaction per file and period, rotation, retention, faults."""
import random
import sqlite3
import threading
import time
from datetime import datetime, timezone

import pytest
from abscada import recorder as recorder_module, recording, storage
from abscada.recorder import Recorder
from abscada.runtime import Runtime, Sample
from abscada.storage import ArchiveReader, ProjectSampleReader, Repository, database_path
from abscada.tag_store import TagStore
from test_operations import operational_project, wait_for  # noqa: F401  (fixture)


def epoch(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


class Clock:
    def __init__(self, wall):
        self.now, self.start = 0.0, wall

    def monotonic(self):
        return self.now

    def time(self):
        return self.start + self.now


@pytest.fixture
def manual(operational_project, monkeypatch):
    """A recorder of one file at 1 s whose clock and cycles the test moves."""
    project = operational_project
    project.historian = dict(retention_days=2, files=[dict(id="fast", name="Rápido", interval_ms=1000, variables=["Level", "Fault"])])
    clock, lines = Clock(epoch("2026-10-01T23:59:55")), []
    monkeypatch.setattr(recorder_module, "time", clock)
    recorder = Recorder(project, TagStore(project.tags()), lambda action, target, detail="": lines.append((action, target, detail)))
    file = recorder_module._File(project, project.historian["files"][0], clock.now)
    recorder.files = [file]
    yield project, recorder, file, clock, lines
    file.archive.close()


def test_the_schedule_does_not_drift_and_missed_periods_are_counted(manual):
    project, recorder, file, clock, lines = manual
    for number in range(100):
        clock.now = file.due + 0.03     # the thread always wakes up a little late
        recorder._cycle(file)
    assert file.due == pytest.approx(100) and file.missed_total == 0
    clock.now = 103.5                   # a write or a busy PC took three periods
    recorder._cycle(file)
    assert file.missed_total == 3 and file.due == pytest.approx(104)
    assert "3 periodos" in recorder.notice() and lines == []
    while recorder.notice():
        clock.now = file.due
        recorder._cycle(file)
    assert clock.now - 103.5 == pytest.approx(recorder_module.SETTLED_SECONDS, abs=1)
    (action, target, detail), = lines
    assert (action, target) == ("recording_gap", "fast") and detail.startswith("periods=3; from=")
    values = recorder.diagnostics()["fast"]
    assert values["missed"] == 3 and values["cycles"] == file.cycles and values["period_max_ms"] >= 3500


def test_every_cycle_goes_whole_into_the_file_of_its_day(manual):
    project, recorder, file, clock, _ = manual
    for _ in range(10):                 # 23:59:55 ... 00:00:04
        clock.now = file.due
        recorder._cycle(file)
    for day, count in (("2026-10-01", 5), ("2026-10-02", 5)):
        rows = ArchiveReader(recording.path(project, "fast", epoch(day))).query("SELECT tag,recorded_at FROM samples")
        assert len(rows) == 2 * count
        assert {datetime.fromtimestamp(r["recorded_at"], timezone.utc).date().isoformat() for r in rows} == {day}
    assert len(ProjectSampleReader(project).samples("Level", clock.start, clock.time())) == 10


def test_the_path_is_resolved_once_a_day_and_rows_are_grouped(operational_project, monkeypatch):
    names = [f"V{i}" for i in range(1000)]
    resolved, statements = [], []
    original = recording.path
    monkeypatch.setattr(recording, "path", lambda *a: resolved.append(a) or original(*a))
    archive = recording.DailyArchive(operational_project, "fast")
    now = epoch("2026-10-01T10:00:00")
    archive.write([(n, Sample(1, "good", now)) for n in names], now)
    archive.repository.connection.set_trace_callback(lambda sql: statements.append(sql) if sql.startswith("INSERT") else None)
    for second in range(1, 5):
        archive.write([(n, Sample(second, "good", now)) for n in names], now + second, now + second - 1)
    archive.repository.connection.set_trace_callback(None)
    archive.close()
    assert len(resolved) == 1
    assert len(statements) <= 4 * -(-len(names) // storage.ROWS_PER_STATEMENT)
    assert ArchiveReader(original(operational_project, "fast", now)).query("SELECT count(*) AS n FROM samples")[0]["n"] == 5000


@pytest.mark.parametrize("value,numeric", [(True, 1.0), (7, 7.0), (-0.1, -0.1), (1e300, 1e300), ("ñ \"x\"", None), (2**62, float(2**62))])
def test_values_are_stored_as_json(operational_project, value, numeric):
    import json
    repository = Repository(database_path(operational_project))
    repository.sample("Level", Sample(value, "good", 1), 1)
    repository.connection.commit(); repository.close()
    row, = ArchiveReader(database_path(operational_project)).samples("Level", 0, 2)
    assert json.loads(row["value"]) == value and type(json.loads(row["value"])) is type(value)
    assert row["value"] == json.dumps(value, ensure_ascii=False) and row["numeric"] == numeric


def test_retention_also_covers_retired_files_and_leaves_unknown_folders(operational_project):
    project = operational_project
    project.historian = dict(retention_days=2, files=[dict(id="retired", name="Viejo", interval_ms=1000, variables=["Level"])])
    now = time.time()
    folders = {}
    for identifier in ("retired", "empty", "foreign"):
        archive = recording.DailyArchive(project, identifier)
        for days in (10, 1) if identifier != "empty" else (10,):
            archive.write([("Level", Sample(1, "good", now))], now - days * 86400)
        archive.close()
        folders[identifier] = recording.path(project, identifier)
    catalog = Repository(database_path(project))
    catalog.connection.executemany("INSERT INTO recording_sources VALUES(?,?)", [("Level", "retired"), ("Level", "empty")])
    catalog.connection.commit(); catalog.close()
    project.historian["files"] = []
    runtime = Runtime(project)
    runtime.start()
    try:
        # One pass clears the files one after another, in no particular order.
        wait_for(lambda: not folders["empty"].exists() and len(list(folders["retired"].glob("*.sqlite3"))) == 1)
        assert len(list(folders["foreign"].glob("*.sqlite3"))) == 2   # not known to be ours
    finally:
        runtime.stop()


def test_a_file_that_cannot_be_written_recovers_and_leaves_a_line(operational_project, monkeypatch):
    project = operational_project
    project.historian = dict(retention_days=2, files=[dict(id="fast", name="Rápido", interval_ms=50, variables=["Level"])])
    monkeypatch.setattr(recorder_module, "RETRY_SECONDS", 0.01)
    monkeypatch.setattr(recorder_module, "SETTLED_SECONDS", 0.05)
    broken, tried = threading.Event(), threading.Event()
    samples = Repository.samples

    def fail(repository, *args):
        if broken.is_set():
            tried.set()
            raise sqlite3.OperationalError("disk full")
        return samples(repository, *args)
    monkeypatch.setattr(Repository, "samples", fail)
    runtime = Runtime(project)
    runtime.start()
    try:
        broken.set()
        assert tried.wait(10)
        wait_for(lambda: "Rápido" in runtime.operations.notice() and "disk full" in runtime.operations.notice())
        assert runtime.operations.running()     # alarms and audit go on
        broken.clear()
        wait_for(lambda: runtime.operations.notice() == "", 20)
        gap = lambda: ArchiveReader(database_path(project)).query("SELECT * FROM audit WHERE action='recording_gap'")
        wait_for(gap)
        assert gap()[0]["target"] == "fast" and "error=disk full" in gap()[0]["detail"]
        before = runtime.operations.diagnostics()["recording"]["fast"]["cycles"]
        wait_for(lambda: runtime.operations.diagnostics()["recording"]["fast"]["cycles"] > before)
    finally:
        broken.clear()
        runtime.stop()


# --- reduced queries ------------------------------------------------------------------------

def noisy(count, seed, start=0.0, step=1.0):
    """Values with ties, spikes and stretches without valid data, some of them extreme."""
    source, rows, quality = random.Random(seed), [], "good"
    for index in range(count):
        if source.random() < 0.02:
            quality = source.choice(["good", "good", "bad", "uncertain"])
        value = source.choice([0, 0, 10, 10, source.uniform(-5, 15)])
        if source.random() < 0.01:
            value *= 100
        rows.append((start + index * step, Sample(value if quality == "good" else value * 1000, quality, index)))
    return rows


def check_reduction(raw, reduced, start, end, count, limit):
    def split(rows, key):
        buckets = {}
        for row in rows:
            buckets.setdefault(key(row), []).append(row)
        return buckets
    assert len(reduced) <= limit + 10
    good = lambda rows: [r["numeric"] for r in rows if r["quality"] == "good"]
    # Wide intervals hold several whole buckets: their extremes must be the real ones.
    wide = lambda row: int((row["recorded_at"] - start) / (end - start + 1e-9) * count)
    before, after = split(raw, wide), split(reduced, wide)
    assert before.keys() == after.keys()
    total = lambda rows: (min(good(rows)), max(good(rows)))
    assert total(raw) == total(reduced)
    values = {(r["recorded_at"], r["numeric"], r["quality"]) for r in raw}
    assert all((r["recorded_at"], r["numeric"], r["quality"]) in values for r in reduced)
    # No line can join two good points across a stretch without valid data.
    assert reduced[0]["recorded_at"] == raw[0]["recorded_at"] and reduced[-1]["recorded_at"] == raw[-1]["recorded_at"]


@pytest.mark.parametrize("seed", range(6))
def test_reduced_extremes_are_those_of_the_good_data_in_each_interval(tmp_path, seed):
    count, limit = 6000, 500
    repository = Repository(tmp_path / "a.sqlite3")
    rows = noisy(count, seed)
    for at, sample in rows:
        repository.sample("Level", sample, at)
    repository.connection.commit(); repository.close()
    reader = ArchiveReader(repository.path)
    raw = reader.samples("Level", 0, count, limit=count + 1)
    reduced = reader.samples("Level", 0, count, limit=limit)
    check_reduction(raw, reduced, 0, count, 10, limit)
    width = count / (limit // 5 - 1)
    buckets, chosen = {}, {}
    for source, target in ((raw, buckets), (reduced, chosen)):
        for row in source:
            target.setdefault(int(row["recorded_at"] / width), []).append(row)
    for bucket, full in buckets.items():
        kept = chosen[bucket]
        good = [r["numeric"] for r in full if r["quality"] == "good"]
        if good:
            assert (min(good), max(good)) == tuple(f(r["numeric"] for r in kept if r["quality"] == "good") for f in (min, max))
        # Where validity was lost there is still a cut.
        assert any(r["quality"] != "good" for r in full) == any(r["quality"] != "good" for r in kept)


def test_extremes_survive_the_merge_of_several_days(operational_project):
    project = operational_project
    project.historian = dict(retention_days=9, files=[dict(id="fast", name="Rápido", interval_ms=1000, variables=["Level"])])
    start, step = epoch("2026-10-01T00:00:00"), 40.0
    archive = recording.DailyArchive(project, "fast")
    rows = noisy(6000, 3, start, step)
    for at, sample in rows:
        archive.write([("Level", sample)], at)
    archive.close()
    reader, end = ProjectSampleReader(project), start + 6000 * step
    raw = reader.samples("Level", start, end, limit=100_000)
    assert len(raw) == 6000 and len(list(recording.path(project, "fast").glob("*.sqlite3"))) == 3
    check_reduction(raw, reader.samples("Level", start, end, limit=1000), start, end, 10, 1000)


def test_two_records_of_the_same_instant_do_not_hide_an_extreme(operational_project):
    """A variable moved between files can have two rows at one time; both compete."""
    rows = [dict(recorded_at=float(i // 2), numeric=v, quality="good") for i, v in enumerate([5, 90, 5, 5, -40, 5] + [5] * 200)]
    reduced = storage.reduce_rows(rows, 0, 103, 50)
    assert {90, -40} <= {r["numeric"] for r in reduced} and len(reduced) <= 50
