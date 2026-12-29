"""What was not recorded is seen as a hole: in the trend, under the pointer and in the CSV."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import csv
import sqlite3
import subprocess
import sys
import pytest
from PySide6.QtCore import QDateTime
from PySide6.QtWidgets import QApplication
from abscada import recorder as recorder_module, recording, storage
from abscada.recorder import Recorder
from abscada.runtime import Sample
from abscada.storage import ArchiveReader, ProjectSampleReader, Repository, database_path
from abscada.tag_store import TagStore
from abscada.viewers import TrendViewer
from test_operational_ui import pump_until
from test_operations import operational_project  # noqa: F401
from test_recorder import Clock, epoch

START = epoch("2026-10-01T10:00:00")


@pytest.fixture
def station(operational_project, monkeypatch):
    project = operational_project
    project.historian = dict(retention_days=30, files=[
        dict(id="fast", name="Rápido", interval_ms=1000, variables=["Level"]),
        dict(id="slow", name="Lento", interval_ms=60_000, variables=["Fault"])])
    clock = Clock(START)
    monkeypatch.setattr(recorder_module, "time", clock)
    return project, clock


class Session:
    """One run of the Runtime: a recorder whose cycles the test moves."""
    def __init__(self, project, clock):
        self.clock = clock
        self.recorder = Recorder(project, TagStore(project.tags()), lambda *a, **k: None)
        self.files = {config["id"]: recorder_module._File(project, config, clock.now) for config in self.recorder.configs}

    def record(self, seconds, identifier="fast"):
        file, until = self.files[identifier], self.clock.now + seconds
        while file.due < until:
            self.clock.now = max(self.clock.now, file.due)
            self.recorder._cycle(file)
        self.clock.now = until

    def close(self):
        for file in self.files.values():
            file.archive.close()


def holes(rows):
    """``(seconds before, seconds after)`` of each hole, from START."""
    return [(round(a["recorded_at"] - START), round(b["recorded_at"] - START)) for a, b in zip(rows, rows[1:]) if b.get("lost")]


def seen(project, tag="Level", since=-10, until=10_000_000, limit=5000):
    reader = ProjectSampleReader(project)
    return holes(reader.samples(tag, START + since, START + until, limit)), holes(reader.raw_samples(tag, START + since, START + until))


def as_before(project):
    """The archives as a version that did not note the spans left them."""
    for path in (project.root / "runtime" / "records").glob("*/*.sqlite3"):
        with sqlite3.connect(path) as connection:
            connection.execute("DROP TABLE recording_spans")
        connection.close()


@pytest.mark.parametrize("old", [False, True])
def test_a_stopped_runtime_leaves_a_hole_and_each_file_keeps_its_period(station, old):
    project, clock = station
    for _ in range(2):
        session = Session(project, clock)
        session.record(600, "slow"); clock.now -= 600
        session.record(600); session.close()
        clock.now += 1000
    if old:
        as_before(project)
    assert seen(project) == ([(599, 1600)], [(599, 1600)])
    assert seen(project, "Fault") == ([(540, 1600)], [(540, 1600)])       # one a minute is not a hole


def test_a_short_stop_and_periods_not_recorded_are_holes(station, monkeypatch):
    project, clock = station
    session = Session(project, clock)
    session.record(20)
    clock.now += 1; session.record(20)              # exactly one period without recording
    write = recording.DailyArchive.write
    def fail(*args):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(recording.DailyArchive, "write", fail)
    session.record(3)
    monkeypatch.setattr(recording.DailyArchive, "write", write)
    session.record(20); session.close()
    clock.now += 0.4                                # started again at once: still another run
    session = Session(project, clock); session.record(5); session.close()
    marked = seen(project)
    assert marked[0] == marked[1] and [a for a, _ in marked[0]] == [19, 40, 63]


def test_midnight_is_not_a_hole_and_a_changed_clock_is(station):
    project, clock = station
    clock.start = epoch("2026-10-01T23:59:50")
    session = Session(project, clock)
    session.record(20)
    assert len(list(recording.path(project, "fast").glob("*.sqlite3"))) == 2
    assert seen(project) == ([], [])
    clock.start += 3600                             # the clock of the computer is put forward
    session.record(20); session.close()
    assert len(seen(project)[0]) == 1
    as_before(project)
    assert len(seen(project)[0]) == 1               # and in an old archive midnight joins as well


def test_a_clock_put_back_does_not_break_what_was_recorded(station):
    project, clock = station
    session = Session(project, clock)
    session.record(100); clock.start -= 50; session.record(100); session.close()
    assert seen(project) == ([], [])


def test_only_the_time_in_which_the_variable_was_in_the_file_counts(station):
    project, clock = station
    session = Session(project, clock); session.record(20); session.close()
    recording.assign(project, "Level", "")
    recording.assign(project, "Fault", "fast")
    session = Session(project, clock); session.record(20); session.close()
    recording.assign(project, "Level", "fast")
    session = Session(project, clock); session.record(20); session.close()
    assert seen(project) == ([(19, 40)], [(19, 40)])


def test_the_file_that_used_to_have_the_variable_does_not_cover_the_holes_of_the_present_one(station):
    project, _ = station
    fast, slow = recording.DailyArchive(project, "fast"), recording.DailyArchive(project, "slow")
    def write(archive, tag, times):
        previous = None
        for at in times:
            archive.write([(tag, Sample(1.0, "good", START + at))], START + at, previous)
            previous = START + at
    write(fast, "Level", range(0, 20))              # it was here,
    write(fast, "Fault", range(30, 200))            # the file goes on without it,
    write(slow, "Level", range(30, 80, 10))         # and its new one stops for a while
    write(slow, "Level", range(150, 200, 10))
    fast.close(); slow.close()
    assert seen(project) == ([(19, 30), (70, 150)],) * 2


def test_a_renamed_variable_keeps_its_holes(station):
    from abscada.variable_references import former_periods
    project, clock = station
    session = Session(project, clock); session.record(20); session.close()
    clock.now += 100
    session = Session(project, clock); session.record(20); session.close()
    clock.now += 100
    project.variables[0]["name"] = "Nivel"
    project.historian["files"][0]["variables"] = ["Nivel"]
    project.historian["renames"] = [dict(old="Level", new="Nivel", at=clock.time())]
    assert former_periods(project, "Nivel")
    session = Session(project, clock); session.record(20); session.close()
    assert seen(project, "Nivel") == ([(19, 120), (139, 240)],) * 2


@pytest.mark.parametrize("old", [False, True])
def test_holes_survive_the_reduction_and_several_days(station, old):
    project, clock = station
    archive, at, expected = recording.DailyArchive(project, "fast"), 0, []
    for length in (30_000, 40_000, 50_000):         # at 5 s: three stretches over two days
        previous = None
        for number in range(length // 5):
            archive.write([("Level", Sample(float(number % 7), "good", START + at))], START + at, previous)
            previous, at = START + at, at + 5
        expected.append((at - 5, at + 900)); at += 900
    archive.close()
    if old:
        as_before(project)
    reduced = ProjectSampleReader(project).samples("Level", START, START + at, 1000)
    assert len(reduced) <= 1100 and len(list(recording.path(project, "fast").glob("*.sqlite3"))) == 2
    found = holes(reduced)
    width = at / 100                                # of the intervals of the reduction
    assert len(found) == 2
    for (a, b), (since, until) in zip(found, expected):
        assert since - width <= a <= since and until <= b <= until + width


def test_a_killed_process_leaves_the_file_telling_until_when(operational_project):
    project = operational_project
    project.historian["files"] = [dict(id="fast", name="Rápido", interval_ms=1000, variables=["Level"])]
    project.save()
    code = """if 1:
        import sys, time
        from abscada.project import Project
        from abscada.recording import DailyArchive
        from abscada.runtime import Sample
        archive, start = DailyArchive(Project.load(sys.argv[1]), "fast"), float(sys.argv[2])
        for i in range(10):
            archive.write([("Level", Sample(i, "good", start + i))], start + i, start + i - 1 if i else None)
        print("written", flush=True)
        time.sleep(60)
    """
    process = subprocess.Popen([sys.executable, "-c", code, str(project.root), str(START)], stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == "written"
    finally:
        process.kill(); process.wait(); process.stdout.close()
    archive = recording.DailyArchive(project, "fast")
    for i in range(12, 20):                         # 2 s later: any guess would take it for a delay
        archive.write([("Level", Sample(i, "good", START + i))], START + i, START + i - 1 if i > 12 else None)
    archive.close()
    assert seen(project) == ([(9, 12)], [(9, 12)])


def test_old_archives_tolerate_late_periods_and_short_windows(operational_project):
    repository = Repository(database_path(operational_project))
    times = [0, 1, 2, 3.7, 4, 5, 6, 7, 60, 61, 62, 63]      # one that was late, and a stop
    for at in times:
        repository.sample("Level", Sample(1, "good", START + at), START + at)
    repository.connection.commit(); repository.close()
    assert seen(operational_project) == ([(7, 60)], [(7, 60)])
    # A window with only two samples in it is judged by the ones around.
    assert seen(operational_project, since=4.5, until=6.5) == ([], [])
    assert seen(operational_project, since=6.5, until=60.5) == ([(7, 60)], [(7, 60)])


def test_a_file_started_by_an_old_version_and_continued_by_this_one(station):
    project, clock = station
    session = Session(project, clock); session.record(30); session.close()
    as_before(project)
    clock.now += 200
    session = Session(project, clock); session.record(30); session.close()
    clock.now += 1
    session = Session(project, clock); session.record(30); session.close()
    assert [a for a, _ in seen(project)[0]] == [29, 259]


def test_the_hole_is_seen_in_the_trend_the_pointer_and_the_csv(station, monkeypatch, tmp_path):
    project, clock = station
    for _ in range(2):
        session = Session(project, clock); session.record(20); session.close()
        clock.now += 40
    QApplication.instance() or QApplication([])
    viewer = TrendViewer(project, project.trends["process"])
    viewer.resize(720, 420); viewer.show(); viewer.live.setChecked(False)
    target = tmp_path / "trend.csv"
    monkeypatch.setattr("abscada.viewer_tools.QFileDialog.getSaveFileName", lambda *a: (str(target), "CSV"))
    try:
        for widget, at in ((viewer.start, START - 20), (viewer.end, START + 100)):
            widget.setDateTime(QDateTime.fromMSecsSinceEpoch(int(at * 1000)))
        viewer.reload()
        pump_until(lambda: viewer.plot.curves and viewer.plot.curves[0].segments)
        level = viewer.plot.curves[0]
        assert [(part[0][0] - START, part[-1][0] - START) for part in level.segments] == [(0, 19), (60, 79)]
        assert [(a - START, b - START) for a, b in level.lost] == [(19, 60)] and viewer.plot.lost_text == "Sin registro"
        # Pixels: nothing with the colour of the curve in the middle of the hole.
        image, area = viewer.plot.grab().toImage(), viewer.plot.place()["area"]
        x = round(viewer.plot.x(START + 45, area))
        assert "#147d75" not in {image.pixelColor(x, y).name() for y in range(int(area.top()), int(area.bottom()))}
        for at, expected in ((10, "0.0"), (40, "sin registro"), (-15, "sin registro"), (95, "sin registro"), (70, "0.0")):
            viewer.cursor(START + at)
            assert f"Level: {expected}" in viewer.readout.text(), at
        viewer.export_csv()
        pump_until(lambda: viewer.export_future is None)
        rows = [row for row in csv.DictReader(target.open(encoding="utf-8-sig")) if row["tag"] == "Level"]
        assert len(rows) == 40 and [i for i, row in enumerate(rows) if row["not_recorded_before"]] == [20]
    finally:
        viewer.close()


def test_reading_an_archive_does_not_change_it(station):
    """An archive of a previous version, perhaps on a read-only disk, is read as it is."""
    project, clock = station
    session = Session(project, clock); session.record(5); session.close()
    as_before(project)
    seen(project)
    path, = recording.path(project, "fast").glob("*.sqlite3")
    assert not ArchiveReader(path).query("SELECT 1 FROM sqlite_master WHERE name='recording_spans'")
    assert storage.OLD_HOLE == 2.5


def test_a_damaged_file_set_aside_is_a_hole(station):
    project, clock = station
    clock.start = epoch("2026-10-01T23:59:50")
    session = Session(project, clock); session.record(20)
    today = sorted(recording.path(project, "fast").glob("*.sqlite3"))[-1]
    session.files["fast"].archive.close()
    today.write_bytes(b"this is not a database" * 1000)
    session.files["fast"].archive.repository = None
    session.record(10); session.close()
    assert list(today.parent.glob("*.damaged-*"))
    midnight = epoch("2026-10-02T00:00:00") - START
    assert seen(project) == ([(midnight - 1, midnight + 10)],) * 2
