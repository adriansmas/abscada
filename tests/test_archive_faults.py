"""What reaches the archive is always storable, and what happens to its files is told, not suffered."""
import os
import sqlite3
import threading
import time

import pytest
from abscada import acquisition, operations as operations_module, recorder as recorder_module, recording, storage, tag_store
from abscada.connectors import REGISTRY, register
from abscada.runtime import Runtime
from abscada.storage import ArchiveReader, ProjectSampleReader, Repository, database_path
from abscada.values import INT_MAX, INT_MIN, TEXT_MAX, clean_text, coerce
from test_core import wait_for
from test_runtime_core import Plc, audit, history, plant

DAY = 86400


def recorded(project, *names, interval=50):
    project.historian = dict(retention_days=90, files=[dict(id="f", name="Proceso", interval_ms=interval, variables=list(names))])
    project.validate()
    return project


def with_text(root, **more):
    project = plant(root, **more)
    project.variables.append(dict(name="Text", type="string", initial="", writable=True))
    return project


# --- one way in for values ------------------------------------------------------------------

@pytest.mark.parametrize("kind,value", [
    ("string", "\ud800"), ("string", "x\udcff"), ("string", "a" * (TEXT_MAX + 1)), ("string", 5),
    ("int", INT_MAX + 1), ("int", INT_MIN - 1), ("int", 10 ** 400), ("int", "1e30000000"), ("int", "-1e30000000"),
    ("int", 1e300), ("int", "1e-30000000"), ("int", 1.5), ("int", "\ud800"), ("int", True), ("int", float("nan")),
    ("float", 10 ** 400), ("float", "1e30000000"), ("float", None), ("bool", 2)])
def test_what_does_not_fit_is_refused_at_once(kind, value):
    started = time.monotonic()
    with pytest.raises(ValueError):
        coerce(value, kind)
    assert time.monotonic() - started < 1


@pytest.mark.parametrize("kind,value,expected", [
    ("int", INT_MAX, 2 ** 64 - 1), ("int", INT_MIN, -2 ** 63), ("int", str(INT_MAX), INT_MAX), ("int", "2e3", 2000),
    ("int", 7.0, 7), ("int", "0e30000000", 0), ("string", "a\0ñ€😀", "a\0ñ€😀"), ("string", "a" * TEXT_MAX, "a" * TEXT_MAX)])
def test_the_limits_themselves_fit(kind, value, expected):
    assert coerce(value, kind) == expected and type(coerce(value, kind)) is type(expected)


def test_a_project_with_an_impossible_initial_value_says_so_at_once(tmp_path):
    project = plant(tmp_path)
    project.variables[0]["initial"] = "1e30000000"
    with pytest.raises(ValueError, match="Level.*fuera de rango"):
        project.validate()


class Odd(Plc):
    """DB1.W0 answers whatever ``value`` holds; DB1.W2, always 20."""
    value = 10

    def read(self, address, kind):
        super().read(address, kind)
        return self.value if address == "DB1.W0" else 20


def test_a_value_that_cannot_be_kept_only_spoils_its_variable(tmp_path):
    device = Odd()
    register("test_odd", device)
    project = recorded(plant(tmp_path, linked=True, protocol="test_odd"), "Level", "Normal")
    runtime = Runtime(project)
    runtime.start()
    try:
        file = runtime.operations.recorder.files[0]
        wait_for(lambda: runtime.sample("Level").quality == "good")
        for value in (10 ** 400, "\ud800", "x" * 10 ** 6):
            device.value = value
            wait_for(lambda: runtime.sample("Level").quality == "bad")
            cycles = file.cycles
            wait_for(lambda: file.cycles > cycles + 2)
            assert runtime.sample("Normal").quality == "good" and not file.refused
            device.value = 10
            wait_for(lambda: runtime.sample("Level").quality == "good")
        for value in (10 ** 400, "\ud800"):
            with pytest.raises(ValueError):
                runtime.write("Level", value)
    finally:
        runtime.stop()
        REGISTRY.pop("test_odd")


def test_recording_isolates_a_row_it_cannot_store_and_names_it(tmp_path):
    """The second barrier: values put in the store behind the first one."""
    project = recorded(with_text(tmp_path), "Normal", "Text", "Level")
    runtime = Runtime(project)
    runtime.start()
    try:
        file, began = runtime.operations.recorder.files[0], time.monotonic()
        runtime.write("Normal", 5)
        runtime.store.set_many([("Text", "\ud800", "good", ""), ("Level", 10 ** 400, "good", "")])
        wait_for(lambda: len(file.refused) == 2)
        cycles = file.cycles
        wait_for(lambda: file.cycles > cycles + 2)
        assert not file.error
        # Each period is either recorded or missed (a slow computer may miss some), never both.
        assert file.cycles + file.missed_total <= (time.monotonic() - began) / file.period + 3
        assert "Proceso" in runtime.operations.notice() and "Level, Text" in runtime.operations.notice()
        runtime.write("Text", "ya"); runtime.write("Level", 1)
        wait_for(lambda: runtime.operations.notice() == "", 20)
        now = time.time()
        rows = ProjectSampleReader(project).raw_samples("Text", now - 60, now + 60)
        assert {(r["value"], r["quality"]) for r in rows} >= {("null", "bad"), ('"ya"', "good")}
        assert any(r["value"] == "5" for r in ProjectSampleReader(project).raw_samples("Normal", now - 60, now + 60))
    finally:
        runtime.stop()
    assert sorted(r["target"] for r in audit(project, "recording_rejected")) == ["Level", "Text"]


# --- audit trail ----------------------------------------------------------------------------

def test_audit_lines_are_cut_and_say_so(tmp_path):
    project = plant(tmp_path)
    runtime = Runtime(project)
    runtime.start()
    huge = "ñ" * 10 ** 6
    runtime.operations.audit("login_failed", huge, actor=huge, detail="a\0b\ud800" + huge)
    runtime.write("Level", 90)
    wait_for(lambda: history(project))
    runtime.operations.acknowledge([history(project)[0]["id"]], "ana", huge)
    runtime.stop()
    row, = audit(project, "login_failed")
    assert [len(row[k]) for k in ("target", "actor", "detail")] == list(storage.AUDIT_LIMITS[1:])
    assert "… [+999488]" in row["target"] and row["detail"].startswith("a\N{REPLACEMENT CHARACTER}b?ñ")
    events = ArchiveReader(database_path(project)).alarms("events")
    assert len(next(e for e in events if e["event"] == "ack")["comment"]) == storage.AUDIT_LIMITS[3]
    assert clean_text("corto", 10) == "corto"


def test_the_audit_trail_is_bounded_without_losing_other_actions(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "AUDIT_ROWS", 50)
    project = plant(tmp_path)
    repository = Repository(database_path(project))
    now = time.time()
    repository.audit(now, "login", "ana")
    repository.audits([(now + n, "login_failed", str(n), "x", "") for n in range(200)])
    repository.connection.commit(); repository.close()
    runtime = Runtime(project)
    runtime.start()
    wait_for(lambda: audit(project, "audit_trimmed"))
    runtime.stop()
    assert [r["target"] for r in audit(project, "login_failed")] == [str(n) for n in range(150, 200)]
    assert len(audit(project, "login")) == 1
    line, = audit(project, "audit_trimmed")
    assert line["target"] == "login_failed" and line["detail"] == "rows=150"


# --- wall clock -----------------------------------------------------------------------------

class WallClock:
    """The time module with the wall clock moved by ``offset``."""
    offset = 0.0

    def time(self):
        return time.time() + self.offset

    def __getattr__(self, name):
        return getattr(time, name)


@pytest.fixture
def clock(monkeypatch):
    clock = WallClock()
    for module in (tag_store, operations_module, recorder_module):
        monkeypatch.setattr(module, "time", clock)
    return clock


def closed_alarm(project):
    """A run that leaves a closed and acknowledged alarm and some samples."""
    runtime = Runtime(project)
    runtime.start()
    runtime.write("Level", 90); runtime.write("Level", 0)
    wait_for(lambda: history(project) and history(project)[0]["returned_at"])
    runtime.operations.acknowledge([history(project)[0]["id"]], "ana")
    wait_for(lambda: runtime.operations.recorder.files[0].cycles > 2)
    runtime.stop()


def run_until_pruned(project, monkeypatch, check=lambda runtime: None):
    pruned = threading.Event()
    prune = operations_module.Operations._prune

    def noted(self, repository):
        prune(self, repository)
        pruned.set()
    with monkeypatch.context() as patch:
        patch.setattr(operations_module.Operations, "_prune", noted)
        runtime = Runtime(project)
        runtime.start()
        try:
            assert pruned.wait(10)
            check(runtime)
        finally:
            runtime.stop()


def test_nothing_expires_when_the_clock_starts_far_ahead(tmp_path, clock, monkeypatch):
    project = recorded(plant(tmp_path), "Normal")
    closed_alarm(project)
    folder = recording.path(project, "f")
    files = set(folder.glob("*.sqlite3"))
    clock.offset = 400 * DAY
    told = lambda runtime: "La hora del equipo" in runtime.operations.notice() or pytest.fail("not told")
    run_until_pruned(project, monkeypatch, told)
    run_until_pruned(project, monkeypatch, told)       # it is remembered: a second start is no proof
    assert len(history(project)) == 1 and files <= set(folder.glob("*.sqlite3"))
    assert len(audit(project, "clock_jump")) == 1
    # Put right: back to normal, with a note of it.
    clock.offset = 0
    run_until_pruned(project, monkeypatch, lambda runtime: runtime.operations._held_at is None or pytest.fail("held"))
    assert len(audit(project, "clock_jump")) == 2 and len(history(project)) == 1
    # It was right (a plant stopped for more than a year): what has expired goes after the wait.
    clock.offset = 400 * DAY
    run_until_pruned(project, monkeypatch)
    clock.offset += operations_module.CLOCK_HOLD_SECONDS + 60
    run_until_pruned(project, monkeypatch, lambda runtime: "La hora del equipo" not in runtime.operations.notice() or pytest.fail("held"))
    assert history(project) == [] and not files & set(folder.glob("*.sqlite3"))


def test_an_ordinary_stop_does_not_delay_the_retention(tmp_path, clock, monkeypatch):
    project = recorded(plant(tmp_path), "Normal")
    closed_alarm(project)
    clock.offset = 10 * DAY
    run_until_pruned(project, monkeypatch, lambda runtime: runtime.operations._held_at is None or pytest.fail("held"))
    assert audit(project, "clock_jump") == []


def test_the_clock_moves_while_running(tmp_path, clock):
    project = recorded(plant(tmp_path, delay=0), "Normal")
    runtime = Runtime(project)
    runtime.start()
    try:
        runtime.write("Level", 90)
        entered = runtime.sample("Level").timestamp
        time.sleep(0.25)                      # what the alarm really lasts
        clock.offset = -7200
        runtime.write("Level", 0)
        wait_for(lambda: audit(project, "clock_jump"))
        clock.offset = 400 * DAY
        wait_for(lambda: len(audit(project, "clock_jump")) == 2)
        assert "La hora del equipo" in runtime.operations.notice()
        clock.offset = 0
        wait_for(lambda: len(audit(project, "clock_jump")) == 3)
        assert "La hora del equipo" not in runtime.operations.notice()
    finally:
        runtime.stop()
    row, = history(project)
    assert row["entered_at"] == entered and 0.2 <= row["returned_at"] - entered < 5


def test_an_alarm_of_another_run_does_not_return_before_it_entered(tmp_path, clock):
    project = plant(tmp_path)
    clock.offset = 7200
    runtime = Runtime(project); runtime.start(); runtime.write("Level", 90); runtime.stop()
    clock.offset = 0
    runtime = Runtime(project); runtime.start()
    wait_for(lambda: history(project))
    runtime.operations.acknowledge([history(project)[0]["id"]], "ana")
    runtime.stop()
    row = history(project)[0]
    assert row["returned_at"] == row["entered_at"] == row["ack_at"]


# --- damaged files --------------------------------------------------------------------------

def damage(path, start=0):
    data = bytearray(path.read_bytes())
    data[start:] = os.urandom(len(data) - start)
    path.write_bytes(data)
    return bytes(data)


def set_aside(folder, name):
    return sorted(p for p in folder.iterdir() if p.name.startswith(name + ".damaged-") and not p.name.endswith(("-wal", "-shm")))


@pytest.mark.parametrize("start", [0, 60, 4096], ids=["header", "version", "pages"])
def test_the_runtime_starts_with_a_damaged_archive_and_keeps_it(tmp_path, start):
    project = recorded(plant(tmp_path), "Normal")
    runtime = Runtime(project); runtime.start(); runtime.write("Level", 90); runtime.stop()
    path = database_path(project)
    data = damage(path, start)
    path.with_name(path.name + "-wal").write_bytes(b"restos del wal")
    path.with_name(path.name + "-shm").write_bytes(b"restos del shm")
    runtime = Runtime(project)
    runtime.start()
    try:
        aside, = set_aside(path.parent, path.name)
        assert aside.name in runtime.operations.notice()
        runtime.write("Level", 90)
        wait_for(lambda: len(history(project)) == 1)
        assert runtime.operations.running()
    finally:
        runtime.stop()
    assert aside.read_bytes()[max(start, 100):] == data[max(start, 100):]
    assert aside.with_name(aside.name + "-wal").exists()
    line, = audit(project, "archive_damaged")
    assert aside.name in line["detail"]
    assert Repository(path).connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_a_wal_left_without_its_database_is_not_deleted(tmp_path):
    project = plant(tmp_path)
    runtime = Runtime(project); runtime.start(); runtime.stop()
    path = database_path(project)
    path.write_bytes(b"")
    path.with_name(path.name + "-wal").write_bytes(b"w" * 5000)
    runtime = Runtime(project); runtime.start(); runtime.stop()
    aside, = set_aside(path.parent, path.name)
    assert aside.with_name(aside.name + "-wal").read_bytes() == b"w" * 5000


def test_an_archive_damaged_while_running_goes_on_in_a_new_file(tmp_path, monkeypatch):
    """The occurrences still open keep their number, their times and their acknowledgement."""
    project = plant(tmp_path)
    project.alarms["items"] += [dict(id=name, message=name, category="p", tag="Normal", condition="high", threshold=limit)
                                for name, limit in (("acked", 10), ("closed", 50))]
    project.validate()
    runtime = Runtime(project)
    runtime.start()
    try:
        runtime.write("Level", 90); runtime.write("Normal", 60)
        wait_for(lambda: len(history(project)) == 3)
        numbers = {r["alarm_id"]: r["id"] for r in history(project)}
        runtime.operations.acknowledge([numbers["acked"]], "ana")
        runtime.write("Normal", 20)                         # «closed» returns, waiting for its ack
        wait_for(lambda: sum(r["returned_at"] is not None for r in history(project)) == 1)
        before = {r["id"]: r for r in history(project)}
        record, broken = Repository.record, [True]

        def failing(repository, events):
            if broken and events:
                broken.clear()
                raise storage.Damaged("database disk image is malformed")
            return record(repository, events)
        monkeypatch.setattr(Repository, "record", failing)
        runtime.write("Level", 0)                            # the return that finds the damage
        wait_for(lambda: len(set_aside(tmp_path / "runtime", "scada.sqlite3")) == 1 and len(history(project)) == 3
                 and all(r["returned_at"] for r in history(project) if r["alarm_id"] == "high"))
        after = {r["id"]: r for r in history(project)}
        assert after.keys() == before.keys()
        for number, row in after.items():
            assert {**row, "returned_at": 0} == {**before[number], "returned_at": 0}
        assert after[numbers["closed"]]["returned_at"] == before[numbers["closed"]]["returned_at"]
        assert after[numbers["acked"]]["ack_by"] == "ana"
        assert runtime.operations.acknowledge([numbers["high"], numbers["closed"]], "eva") == 2
        runtime.write("Level", 95)
        wait_for(lambda: max(r["id"] for r in history(project)) == max(numbers.values()) + 1)
        aside, = set_aside(tmp_path / "runtime", "scada.sqlite3")
        assert len(ArchiveReader(aside).alarms("history")) == 3 and aside.name in runtime.operations.notice()
    finally:
        runtime.stop()


@pytest.mark.parametrize("running", [False, True], ids=["before starting", "while running"])
def test_a_damaged_daily_file_is_set_aside_and_recording_goes_on(tmp_path, monkeypatch, running):
    project = recorded(plant(tmp_path), "Normal")
    target = recording.path(project, "f", time.time())
    broken = []
    if not running:
        writer = recording.DailyArchive(project, "f")
        writer.write([("Normal", tag_store.Sample(1, "good", time.time()))], time.time()); writer.close()
        damage(target)
    samples = Repository.samples

    def failing(repository, items, now):
        if broken:
            broken.clear()
            raise storage.Damaged("malformed")
        return samples(repository, items, now)
    monkeypatch.setattr(Repository, "samples", failing)
    runtime = Runtime(project)
    runtime.start()
    try:
        file = runtime.operations.recorder.files[0]
        wait_for(lambda: file.cycles > 2)
        if running:
            broken.append(True)
            wait_for(lambda: file.damaged)
        assert file.damaged in runtime.operations.notice()
        aside, = set_aside(target.parent, target.name)
        now = time.time()
        assert ProjectSampleReader(project).raw_samples("Normal", now - DAY, now + DAY)     # it does not read the old one
    finally:
        runtime.stop()
    line, = audit(project, "archive_damaged")
    assert line["target"] == "f" and aside.name in line["detail"]


def test_locked_full_or_forbidden_is_not_damaged(tmp_path, monkeypatch):
    path = tmp_path / "a.sqlite3"
    repository = Repository(path)
    repository.audits([(0, "a", "b", "c", "x" * 2000)] * 500); repository.connection.commit()
    errors = []

    def fails(action):
        with pytest.raises(sqlite3.OperationalError) as failure:
            action()
        errors.append(failure.value)
    other = sqlite3.connect(path, timeout=0)
    other.execute("BEGIN IMMEDIATE")
    repository.connection.execute("PRAGMA busy_timeout=0")
    fails(lambda: repository.audit(0, "a", "b"))
    other.rollback(); other.close()
    pages = repository.connection.execute("PRAGMA page_count").fetchone()[0]
    repository.connection.execute(f"PRAGMA max_page_count={pages}")
    fails(lambda: repository.audits([(0, "a", "b", "c", "x" * 2000)] * 500))
    repository.connection.rollback()
    readonly = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    fails(lambda: readonly.execute("DELETE FROM audit"))
    readonly.close()
    fails(lambda: sqlite3.connect((tmp_path / "nada" / "b.sqlite3").as_uri() + "?mode=rw", uri=True).execute("SELECT 1"))
    fails(lambda: repository.connection.execute("SELECT nada FROM audit"))     # ours, not the file's
    assert [storage.is_damaged(e, repository.connection) for e in errors] == [False] * 5
    assert not storage.is_damaged(PermissionError(13, "denegado"))
    repository.close()
    # And starting under a lock fails, or waits, without touching the file.
    connect = sqlite3.connect
    monkeypatch.setattr(storage.sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0}))
    holder = connect(path); holder.execute("PRAGMA locking_mode=EXCLUSIVE"); holder.execute("BEGIN EXCLUSIVE")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        Repository(path, replace_damaged=True)
    holder.close()
    assert set_aside(tmp_path, "a.sqlite3") == []


def test_a_newer_archive_is_not_taken_for_a_damaged_one(tmp_path):
    repository = Repository(tmp_path / "a.sqlite3")
    repository.connection.execute("PRAGMA user_version=99"); repository.close()
    with pytest.raises(ValueError, match="Versión"):
        Repository(tmp_path / "a.sqlite3", replace_damaged=True)
    assert set_aside(tmp_path, "a.sqlite3") == []


# --- watchers -------------------------------------------------------------------------------

def test_a_failing_watcher_costs_nobody_else_a_change(caplog):
    store = tag_store.TagStore({name: dict(initial=0) for name in "ab"})
    seen = []

    def fails(*change):
        raise RuntimeError("fallo propio")
    with store.lock:
        store.watch(["a", "b"], fails)
        store.watch(["a", "b"], lambda sequence, name, sample, monotonic: seen.append((name, sample.value)))
    for value in (1, 2):
        store.set_many([("a", value, "good", ""), ("b", value, "good", "")])
    assert seen == [("a", 1), ("b", 1), ("a", 2), ("b", 2)] and store.samples["b"].value == 2
    assert store.watcher_failures == 4
    assert len([r for r in caplog.records if r.exc_info and "fallo propio" in str(r.exc_info[1])]) == 2   # once each


def test_a_fault_evaluating_an_alarm_is_told(tmp_path, monkeypatch):
    project = plant(tmp_path)
    runtime = Runtime(project)
    runtime.start()
    try:
        monkeypatch.setattr(runtime.operations.engine, "evaluate", lambda *a: 1 / 0)
        runtime.write("Level", 90); runtime.write("Level", 91)
        assert runtime.sample("Level").value == 91
        assert "Error interno al evaluar alarmas: Level" in runtime.operations.notice()
        wait_for(lambda: len(audit(project, "alarm_failed")) == 1)
    finally:
        runtime.stop()


# --- stopping -------------------------------------------------------------------------------

@pytest.fixture
def reading(tmp_path):
    """A Runtime stopped while its device holds a reading: ``(device, runtime, gate)``."""
    device = Odd()
    register("test_odd", device)
    runtime = Runtime(plant(tmp_path, linked=True, protocol="test_odd"))
    runtime.start()
    wait_for(lambda: runtime.accepts_writes("Level"))
    device.hold("read")
    assert device.inside["read"].wait(10)
    yield device, runtime
    device.go("read")
    runtime.stop()
    REGISTRY.pop("test_odd")


def test_every_waiting_order_is_answered_when_stopping(reading):
    device, runtime = reading
    orders = [runtime.write("Level", value) for value in range(900)]     # far more than are served at once
    with pytest.raises(TimeoutError):
        runtime.stop(timeout=0.1)
    device.go("read")
    for order in orders:
        with pytest.raises(acquisition.OrderRejected, match="detenido"):
            order.result(5)
    assert device.sent == []


def test_a_reading_that_arrives_after_stopping_is_not_published(reading):
    device, runtime = reading
    feed = runtime.subscribe(["Level", "Normal"])
    feed.read()
    with pytest.raises(TimeoutError):
        runtime.stop(timeout=0.1)
    device.value = 99
    device.go("read")
    wait_for(lambda: not runtime._threads())
    assert all(t.sample.value != 99 and t.sample.quality == "uncertain" for t in feed.read().items)
    assert runtime.sample("Level").value == 10


# --- who gave an order ----------------------------------------------------------------------

def test_orders_of_a_script_never_push_out_those_of_people(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "AUDIT_ROWS", 50)
    project = plant(tmp_path)
    repository = Repository(database_path(project))
    now = time.time()
    for action in ("write_requested", "write_sent"):
        repository.audits([(now + n, action, "Level", "ana", f"hmi: {n}") for n in range(30)])
        repository.audits([(now + 100 + n, action, "Level", "", f"script: {n}") for n in range(200)])
    repository.connection.commit(); repository.close()
    runtime = Runtime(project)
    runtime.start()
    wait_for(lambda: len(audit(project, "audit_trimmed")) == 2)
    runtime.stop()
    for action in ("write_requested", "write_sent"):
        rows = audit(project, action)
        assert sum(r["actor"] == "ana" for r in rows) == 30
        assert [r["detail"] for r in rows if not r["actor"]] == [f"script: {n}" for n in range(150, 200)]
    assert {r["target"] for r in audit(project, "audit_trimmed")} == {"write_requested (script)", "write_sent (script)"}


def test_the_outcome_of_an_order_tells_who_gave_it_and_its_value():
    from abscada.runtime import Runtime
    lines = []
    class Trail:
        def audit(self, action, target, actor="", detail=""):
            lines.append((action, target, actor, detail))
    from abscada.acquisition import Order
    runtime = Runtime.__new__(Runtime)
    runtime._results_lock, runtime._results, runtime.operations = threading.Lock(), [], Trail()
    runtime._order_result(Order("Level", 7, 1, False, "ana", "opcua: 7"), True, "enviada", "write_sent")
    assert lines == [("write_sent", "Level", "ana", "opcua: 7 · enviada")]
    assert runtime.write_results() == [("Level", True, "enviada")]


def test_a_viewer_that_asks_while_the_archive_is_being_created_finds_it_empty(tmp_path):
    path = tmp_path / "scada.sqlite3"
    tables, _, _ = storage.SCHEMA.partition("CREATE TABLE IF NOT EXISTS alarm_instances")
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.executescript(tables)          # as far as the writer had got
    try:
        assert ArchiveReader(path).alarms("history") == []
        assert ArchiveReader(path).samples("Level", 0, 1e12) == []
    finally:
        connection.close()
