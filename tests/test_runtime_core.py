"""Acquisition, alarms, archive and orders: what was acquired is what is evaluated and written.

Threads are held with events, never with sleeps: each test fixes the interleaving it is about.
"""
import multiprocessing
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from abscada import acquisition, operations as operations_module, tag_store
from abscada.connectors import REGISTRY, S7, register
from abscada.project import Project
from abscada.runtime import Runtime
from abscada.storage import ArchiveReader, Repository, RuntimeLease, database_path
from test_core import wait_for


def plant(root, delay=0, off_delay=0, condition="high", linked=False, protocol="s7"):
    """Level (with an alarm above 80) and Normal (without). ``linked``: both read from a PLC."""
    variables = [dict(name="Level", type="int", initial=0, writable=True),
                 dict(name="Normal", type="int", initial=0, writable=True)]
    connections = []
    if linked:
        connections = [dict(id="PLC", protocol=protocol, host="127.0.0.1", poll_ms=50)]
        for index, variable in enumerate(variables):
            variable["binding"] = dict(connection="PLC", address=f"DB1.W{index * 2}")
    project = Project(root, dict(schema_version=1, name="Agua", startup_screen="main"), {}, variables, connections,
                      {"main": dict(width=800, height=600, elements=[])}, {})
    project.alarms = dict(retention_days=30, categories=[dict(id="p", name="Proceso", color="#d74c4c")], items=[
        dict(id="high", message="Alto", category="p", tag="Level", condition=condition, threshold=80,
             on_delay_ms=delay, off_delay_ms=off_delay)])
    project.validate()
    return project


def history(project):
    return sorted(ArchiveReader(database_path(project)).alarms("history"), key=lambda row: row["id"])


def audit(project, action):
    return ArchiveReader(database_path(project)).query("SELECT * FROM audit WHERE action=? ORDER BY id", (action,))


@pytest.fixture
def held_writer(monkeypatch):
    """The archive thread stops in its first maintenance pass until ``resume`` is set."""
    entered, resume = threading.Event(), threading.Event()
    prune = Repository.prune

    def held(repository, *args):
        entered.set()
        assert resume.wait(20)
        return prune(repository, *args)
    monkeypatch.setattr(Repository, "prune", held)
    yield entered, resume
    resume.set()


# --- alarms: clocks and order ---------------------------------------------------------------

def test_a_delayed_alarm_does_not_depend_on_the_archive_being_awake(tmp_path, held_writer):
    entered, resume = held_writer
    project = plant(tmp_path, delay=100)
    runtime = Runtime(project)
    runtime.start()
    try:
        assert entered.wait(10)
        runtime.write("Level", 90)
        start = runtime.sample("Level").timestamp
        time.sleep(0.25)     # the time the level is really high, not a synchronisation
        runtime.write("Level", 0)
        end = runtime.sample("Level").timestamp
        resume.set()
    finally:
        resume.set()
        runtime.stop()
    row, = history(project)
    assert row["entered_at"] == pytest.approx(start + 0.1, abs=0.005)
    assert row["returned_at"] == pytest.approx(end, abs=0.005) and row["value"] == "90"


class Clock:
    """The time module with both clocks set by hand."""
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def time(self):
        return 1_800_000_000 + self.now

    def __getattr__(self, name):
        return getattr(time, name)


SCENARIOS = {
    # (delays) and steps (instant, value or quality) -> expected (entry, return) instants
    "below the delay": ((1000, 0), [(1, 90), (1.999, 0)], []),
    "at the delay": ((1000, 0), [(1, 90), (2, 0)], [(2, 2)]),
    "above the delay": ((1000, 0), [(1, 90), (3, 0)], [(2, 3)]),
    "still high keeps the first start": ((1000, 0), [(1, 90), (1.5, 95), (2.5, 0)], [(2, 2.5)]),
    "return delay not reached": ((0, 1000), [(1, 90), (2, 0), (2.5, 90)], [(1, None)]),
    "return delay reached": ((0, 1000), [(1, 90), (2, 0), (3.5, 90), (4, 91)], [(1, 3), (3.5, None)]),
    "both delays": ((500, 500), [(1, 90), (2, 0), (4, 90), (4.2, 0)], [(1.5, 2.5)]),
    "quality lost before the delay": ((1000, 0), [(1, 90), (1.5, "bad"), (1.8, "good"), (2.5, 0)], []),
    "quality lost after the delay": ((1000, 0), [(1, 90), (2.5, "bad"), (3, "good"), (4, 0)], [(2, 4)]),
    "quality back and the delay again": ((1000, 0), [(1, 90), (1.5, "bad"), (1.8, "good"), (3, 0)], [(2.8, 3)]),
    "two pulses together": ((1000, 0), [(1, 90), (2.5, 0), (2.6, 90), (4, 0)], [(2, 2.5), (3.6, 4)]),
}


@pytest.mark.parametrize("ticks", [False, True], ids=["archive asleep", "archive attentive"])
@pytest.mark.parametrize("name", SCENARIOS)
def test_occurrences_and_logical_times_are_the_same_however_late_they_are_processed(tmp_path, monkeypatch, name, ticks):
    (on, off), steps, expected = SCENARIOS[name]
    clock = Clock()
    monkeypatch.setattr(tag_store, "time", clock)
    monkeypatch.setattr(operations_module, "time", clock)
    project = plant(tmp_path, delay=on, off_delay=off)
    runtime = Runtime(project)
    runtime.start()
    base = clock.now
    try:
        for instant, step in steps + [(steps[-1][0] + 0.0001, None)]:
            while ticks and clock.now + 0.05 < base + instant:
                clock.now += 0.05
                runtime.operations.alarm_summary   # resolves what is due now, as the archive does
            clock.now = base + instant
            if isinstance(step, str):
                runtime.set_quality("Level", step)
            elif step is not None:
                runtime.write("Level", step)
    finally:
        runtime.stop()
    moment = lambda value: None if value is None else round(value - 1_800_000_000 - base, 4)
    assert [(moment(r["entered_at"]), moment(r["returned_at"])) for r in history(project)] == expected


@pytest.mark.parametrize("pause", [0, 1, 5])
def test_a_delay_that_ends_while_the_archive_is_paused_keeps_its_time(tmp_path, monkeypatch, pause):
    clock = Clock()
    monkeypatch.setattr(tag_store, "time", clock)
    monkeypatch.setattr(operations_module, "time", clock)
    project = plant(tmp_path, delay=500)
    runtime = Runtime(project)
    runtime.start()
    try:
        runtime.write("Level", 90)
        start = runtime.sample("Level").timestamp
        clock.now += 0.5 + pause   # nobody evaluated anything in between
        assert runtime.operations.alarm_summary["active"] == 1
    finally:
        runtime.stop()
    assert [row["entered_at"] for row in history(project)] == [pytest.approx(start + 0.5, abs=1e-6)]


def test_several_producers_leave_the_alarm_as_the_last_value(tmp_path, held_writer):
    entered, resume = held_writer
    project = plant(tmp_path)
    runtime = Runtime(project)
    feed = runtime.subscribe(["Level"])
    runtime.start()
    try:
        assert entered.wait(10)
        barrier = threading.Barrier(6)

        def produce(number):
            barrier.wait()
            for index in range(300):
                runtime.write("Level", 90 + number if (index + number) % 2 else number)
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(produce, range(6)))
        final = runtime.sample("Level")
        values = [t.sample.value for t in feed.read().items]
        assert runtime.operations.alarm_summary["active"] == (final.value >= 80)
        resume.set()
    finally:
        resume.set()
        runtime.stop()
    assert values[-1] == final.value
    # One occurrence for every rise in the single sequence, each closed before the next one.
    rises = sum(1 for a, b in zip(values, values[1:]) if a < 80 <= b)
    rows = history(project)
    assert len(rows) == rises
    assert [r for r in rows if r["returned_at"] is None] == (rows[-1:] if final.value >= 80 else [])
    assert all(a["returned_at"] <= b["entered_at"] for a, b in zip(rows, rows[1:]))


# --- alarms and audit do not share anything with ordinary samples ---------------------------

def test_a_flood_of_samples_displaces_neither_alarms_nor_audit(tmp_path, held_writer):
    entered, resume = held_writer
    project = plant(tmp_path)
    runtime = Runtime(project)
    runtime.start()
    try:
        assert entered.wait(10)
        for index in range(25_000):   # more than any queue the archive ever had
            runtime.set_quality("Normal", ("bad", "good")[index % 2])
        runtime.write("Level", 90)
        runtime.write("Level", 0)
        assert runtime.operations.notice() == ""
        resume.set()
    finally:
        resume.set()
        runtime.stop()
    row, = history(project)
    assert row["value"] == "90" and row["returned_at"] is not None
    assert [r["detail"] for r in audit(project, "write_requested")] == ["script: 90", "script: 0"]


def test_audit_overflow_blocks_no_order_and_is_counted_shown_and_recorded(tmp_path, held_writer, monkeypatch):
    entered, resume = held_writer
    monkeypatch.setattr(operations_module, "AUDIT_CAPACITY", 10)
    monkeypatch.setattr(operations_module, "LOSS_NOTICE_SECONDS", 0)
    project = plant(tmp_path)
    runtime = Runtime(project)
    runtime.start()
    service = runtime.operations
    try:
        assert entered.wait(10)
        for value in range(1, 16):
            runtime.write("Level", value)
        assert runtime.sample("Level").value == 15   # every order went ahead
        assert service.diagnostics()["lost_audits"] == 5 and service.diagnostics()["lost_alarms"] == 0
        assert "0 alarmas y 5 acciones" in service.notice()
        resume.set()
        wait_for(lambda: audit(project, "archive_overflow"))
        wait_for(lambda: service.notice() == "", 20)
        runtime.write("Level", 20)
    finally:
        resume.set()
        runtime.stop()
    line, = audit(project, "archive_overflow")
    assert line["detail"].startswith("alarms=0; audit=5; from=")
    assert [r["detail"] for r in audit(project, "write_requested")] == [f"script: {n}" for n in [*range(1, 11), 20]]


def test_alarm_overflow_loses_only_what_came_and_went_and_ends_with_the_real_state(tmp_path, held_writer, monkeypatch):
    entered, resume = held_writer
    monkeypatch.setattr(operations_module, "ALARM_CAPACITY", 2)
    project = plant(tmp_path)
    runtime = Runtime(project)
    runtime.start()
    try:
        assert entered.wait(10)
        for value in (90, 0, 91, 0, 92, 0, 93):   # the first fits; two come and go; the last stays
            runtime.write("Level", value)
        entry = runtime.sample("Level").timestamp
        assert runtime.operations.diagnostics()["lost_alarms"] == 2
        assert runtime.operations.alarm_summary == dict(active=1, unacknowledged=2)
        resume.set()
        wait_for(lambda: len(history(project)) == 2)
    finally:
        resume.set()
        runtime.stop()
    first, last = history(project)
    assert (first["value"], last["value"]) == ("90", "93")
    assert first["returned_at"] is not None and last["returned_at"] is None and last["entered_at"] == entry
    assert audit(project, "archive_overflow")[0]["detail"].startswith("alarms=2; audit=0")


def test_a_failing_disk_loses_nothing_and_stays_on_screen(tmp_path, monkeypatch):
    monkeypatch.setattr(operations_module, "RETRY_SECONDS", 0.01)
    broken, attempts = threading.Event(), []
    record = Repository.record

    def fail(repository, events):
        if broken.is_set():
            attempts.append(1)
            raise sqlite3.OperationalError("database or disk is full")
        return record(repository, events)
    monkeypatch.setattr(Repository, "record", fail)
    project = plant(tmp_path)
    runtime = Runtime(project)
    runtime.start()
    try:
        broken.set()
        runtime.write("Level", 90)
        wait_for(lambda: len(attempts) > 3)
        runtime.write("Level", 0)
        assert "disk is full" in runtime.operations.notice() and runtime.operations.running()
        broken.clear()
        wait_for(lambda: history(project) and history(project)[0]["returned_at"])
        wait_for(lambda: runtime.operations.notice() == "", 20)
    finally:
        broken.clear()
        runtime.stop()
    assert len(history(project)) == 1 and len(audit(project, "write_requested")) == 2


def test_a_dead_archive_leaves_alarms_evaluated_and_the_next_start_saves_them(tmp_path, monkeypatch):
    record, broken = Repository.record, [False]

    def fail(repository, events):
        if broken[0]:
            raise sqlite3.DatabaseError("database disk image is malformed")
        return record(repository, events)
    monkeypatch.setattr(Repository, "record", fail)
    project = plant(tmp_path)
    runtime = Runtime(project)
    runtime.start()
    broken[0] = True
    runtime.write("Level", 90)
    entry = runtime.sample("Level").timestamp
    wait_for(lambda: "malformed" in runtime.operations.notice())
    runtime.write("Level", 91)      # orders go on
    assert runtime.operations.alarm_summary["active"] == 1
    runtime.write("Level", 0)
    assert runtime.operations.alarm_summary["active"] == 0
    runtime.stop()
    assert not runtime.store._watchers and history(project) == []
    broken[0] = False
    runtime.start(); runtime.stop()
    row, = history(project)
    assert row["entered_at"] == entry and row["returned_at"] >= entry
    assert len(audit(project, "write_requested")) == 3


def test_acknowledged_and_restarted_alarms_keep_their_occurrence(tmp_path):
    project = plant(tmp_path)
    runtime = Runtime(project)
    runtime.start()
    try:
        runtime.write("Level", 90)
        wait_for(lambda: history(project))
        assert runtime.operations.alarm_summary == dict(active=1, unacknowledged=1)
        assert runtime.operations.acknowledge([history(project)[0]["id"]], "Ana") == 1
        assert runtime.operations.alarm_summary == dict(active=1, unacknowledged=0)
    finally:
        runtime.stop()
    runtime.start()      # the same object, still at 90: the same occurrence goes on
    try:
        assert runtime.operations.alarm_summary == dict(active=1, unacknowledged=0)
        runtime.write("Level", 0)
    finally:
        runtime.stop()
    row, = history(project)
    assert row["returned_at"] is not None


# --- orders ---------------------------------------------------------------------------------

class Plc:
    """An adapter whose steps can be held or made to fail."""
    definition = S7.definition

    def __init__(self):
        self.values, self.sent, self.connects, self.fail = {}, [], 0, None
        self.gates = {step: threading.Event() for step in ("connect", "read", "write")}
        self.inside = {step: threading.Event() for step in self.gates}
        for gate in self.gates.values():
            gate.set()

    def hold(self, step):
        self.inside[step].clear()
        self.gates[step].clear()

    def go(self, step):
        self.gates[step].set()

    def __call__(self, config):
        return self

    def _step(self, step):
        self.inside[step].set()
        assert self.gates[step].wait(20)
        if self.fail:
            raise ConnectionError(self.fail)

    def connect(self):
        self._step("connect")
        self.connects += 1

    def read(self, address, kind):
        self._step("read")
        value = self.values.get(address, 10)
        if isinstance(value, Exception):
            raise value
        return value

    def write(self, address, kind, value):
        self._step("write")
        self.sent.append(value)

    def close(self):
        pass


@pytest.fixture
def plc(tmp_path, monkeypatch):
    monkeypatch.setattr(acquisition, "RECONNECT_FIRST", 0)
    device = Plc()
    register("test_plc", device)
    project = plant(tmp_path, linked=True, protocol="test_plc")
    runtime = Runtime(project)
    yield device, runtime
    device.fail = None
    for gate in device.gates.values():
        gate.set()
    runtime.stop()
    REGISTRY.pop("test_plc")


def test_no_order_is_admitted_until_connected_and_read(plc):
    device, runtime = plc
    device.hold("connect"); device.hold("read")
    runtime.start()
    assert device.inside["connect"].wait(10)
    for expected, step in (("no disponible", "connect"), ("no se ha leído", "read")):
        assert device.inside[step].wait(10)
        assert not runtime.accepts_writes("Level") and expected in runtime.refusal("Level")
        with pytest.raises(ValueError, match=expected):
            runtime.write("Level", 95, actor="ana", origin="opcua")
        device.go(step)
    wait_for(lambda: runtime.accepts_writes("Level"))
    runtime.write("Level", 50).result(5)
    assert device.sent == [50]
    runtime.stop()
    rejected = audit(runtime.project, "write_rejected")
    assert [r["actor"] for r in rejected] == ["ana", "ana"] and "opcua: 95" in rejected[0]["detail"]


def test_an_order_given_before_a_cut_is_not_sent_after_reconnecting(plc):
    device, runtime = plc
    runtime.start()
    wait_for(lambda: runtime.accepts_writes("Level"))
    device.hold("read")
    assert device.inside["read"].wait(10)
    order = runtime.write("Level", 95)       # admitted: connected and read
    device.fail = "cable"
    device.go("read")
    with pytest.raises(ValueError, match="descartada"):
        order.result(10)
    device.fail = None
    wait_for(lambda: device.connects >= 2 and runtime.accepts_writes("Level"))
    runtime.write("Level", 20).result(5)
    assert device.sent == [20]
    assert (("Level", False) in [r[:2] for r in runtime.write_results()])
    runtime.stop()
    assert len(audit(runtime.project, "write_rejected")) == 1


def test_an_order_belongs_to_the_session_that_admitted_it(plc):
    device, runtime = plc
    worker = runtime._workers["PLC"]
    worker.closed, worker.connected, worker.session, worker.adapter = False, True, 1, device
    worker.group_of[0] = 0      # it has been read
    worker.heard_at = time.monotonic()
    order = worker.admit("Level", 95)
    release = worker.admit("Level", 0, release=True)
    worker.session = 2       # reconnected and read again before serving the queue
    worker._serve()
    for future in (order, release):
        with pytest.raises(ValueError, match="se ha restablecido"):
            future.result(0)
    assert device.sent == []


def test_a_release_needs_a_connection_but_neither_room_nor_a_good_reading(plc, monkeypatch):
    monkeypatch.setattr(acquisition, "ORDER_CAPACITY", 1)
    device, runtime = plc
    with pytest.raises(ValueError):
        runtime.release("Level", 0)
    runtime.start()
    wait_for(lambda: runtime.accepts_writes("Level"))
    device.hold("write")
    first = runtime.write("Level", 1)
    assert device.inside["write"].wait(10)      # being sent, no longer in the queue
    runtime.write("Level", 2)
    assert not runtime.accepts_writes("Level")
    with pytest.raises(ValueError, match="Cola de órdenes llena"):
        runtime.write("Level", 3)
    runtime.store.set_many([("Level", 10, "uncertain", "dudoso")])
    release = runtime.release("Level", 0)
    device.go("write")
    first.result(5); release.result(5)
    assert device.sent[-1] == 0


def test_the_operator_is_told_when_a_release_could_not_be_sent(plc):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from abscada.runtime_window import RuntimeWindow
    device, runtime = plc
    window = RuntimeWindow(runtime.project)
    messages = []
    window.diagnostic.connect(messages.append)
    window.start()
    try:
        wait_for(lambda: window.runtime.accepts_writes("Level"))
        button = dict(id="b", kind="button", action="press_release", tag="Level", press_value=1, release_value=0)
        window.actuate(button, phase="press")
        wait_for(lambda: device.sent == [1])
        device.fail = "cable"
        wait_for(lambda: not window.runtime.accepts_writes("Level"))
        device.hold("connect")
        window.actuate(button, phase="release")
        assert any("puede seguir activa" in m for m in messages)
        device.fail = None; device.go("connect")
        wait_for(lambda: window.runtime.accepts_writes("Level"))
        window.runtime.write("Level", 7).result(5)
        assert device.sent == [1, 7]    # the release was not kept for later
    finally:
        device.fail = None; device.go("connect")
        window.close()


def test_scripts_are_refused_as_a_whole_if_one_order_is(plc):
    device, runtime = plc
    device.hold("connect")
    runtime.start()
    with pytest.raises(ValueError, match="Level: Conexión no disponible"):
        runtime.scripts.apply("s", [("Level", 5)], None, {})
    device.go("connect")


# --- project exclusivity --------------------------------------------------------------------

def _try_lease(path, pipe):
    lease = RuntimeLease(path)
    try:
        lease.acquire()
        lease.close()
        pipe.send(True)
    except RuntimeError:
        pipe.send(False)


def free_for_another_process(project):
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    process = context.Process(target=_try_lease, args=(project.root / "runtime" / "runtime.lock", child))
    process.start()
    assert parent.poll(30)
    process.join(30)
    return parent.recv()


def test_the_project_stays_locked_while_a_communication_thread_lives(plc):
    device, runtime = plc
    runtime.start()
    wait_for(lambda: runtime.accepts_writes("Level"))
    device.hold("read")
    assert device.inside["read"].wait(10)
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="comunicación"):
        runtime.stop()                            # the default time limit
    assert time.monotonic() - started >= 4.9
    assert runtime.sample("Level").quality == "uncertain"
    other = Runtime(runtime.project)
    with pytest.raises(RuntimeError, match="Ya existe"):
        other.start()
    with pytest.raises(RuntimeError, match="sigue terminando"):
        runtime.start()
    assert not free_for_another_process(runtime.project)
    device.go("read")
    runtime._supervisor.join(10)                  # it gives it back by itself
    assert free_for_another_process(runtime.project)
    assert runtime.sample("Level").quality == "uncertain"   # the late answer did not count
    runtime.start()
    wait_for(lambda: runtime.accepts_writes("Level"))


def test_the_project_stays_locked_while_the_archive_thread_lives(tmp_path, held_writer):
    entered, resume = held_writer
    runtime = Runtime(plant(tmp_path))
    runtime.start()
    assert entered.wait(10)
    with pytest.raises(TimeoutError, match="archivo"):
        runtime.stop(0.05)
    with pytest.raises(RuntimeError, match="Ya existe"):
        Runtime(runtime.project).start()
    resume.set()
    runtime._supervisor.join(10)
    other = Runtime(runtime.project)
    other.start(); other.stop()


# --- consumers of changes -------------------------------------------------------------------

def test_a_subscription_gets_every_change_and_marks_its_losses(tmp_path):
    runtime = Runtime(plant(tmp_path))
    feed = runtime.subscribe(["Level"], capacity=4)
    values = lambda read: [(t.name, t.sample.value, t.sample.quality) for t in read.items]
    runtime.write("Level", 90); runtime.write("Normal", 1); runtime.write("Level", 0)
    runtime.set_quality("Level", "bad", "prueba")
    first = feed.read()
    assert values(first) == [("Level", 0, "good"), ("Level", 90, "good"), ("Level", 0, "good"), ("Level", 0, "bad")]
    assert first.lost == 0 and first.gap is None
    assert [t.sequence for t in first.items] == sorted({t.sequence for t in first.items})
    assert feed.read().items == []
    for value in range(1, 8):
        runtime.write("Level", value)
    read = feed.read()
    assert [t.sample.value for t in read.items] == [1, 2, 3, 4, 7]    # what fitted, and how it ended
    assert read.lost == 3 and read.gap == 4
    runtime.write("Level", 8)
    assert [t.sample.value for t in feed.read().items] == [8]
    feed.close()
    runtime.write("Level", 9)
    assert feed.read().items == [] and not runtime.store._watchers
    with pytest.raises(ValueError, match="inexistente"):
        runtime.subscribe(["Nada"])


def test_the_change_log_keeps_the_last_ones_when_it_is_trimmed(tmp_path, monkeypatch):
    monkeypatch.setattr(tag_store, "CHANGE_LOG", 10)
    monkeypatch.setattr(tag_store, "CHANGE_BLOCK", 5)
    runtime = Runtime(plant(tmp_path))
    start = runtime.revision
    for value in range(1, 41):
        since = runtime.revision
        runtime.write("Level", value)
        # Who is up to date never has to refresh everything, whatever is trimmed.
        assert runtime.changes(since) == (start + value, {"Level"})
        revision, samples, complete = runtime.updates(since)
        assert not complete and samples["Level"].value == value and list(samples) == ["Level"]
    assert runtime.changes(runtime.revision - 10)[1] == {"Level"}
    assert runtime.changes(start)[1] is None and runtime.updates(start)[2]
    assert len(runtime.store._log) < 15


# --- how recent the readings are ------------------------------------------------------------

def test_last_correct_reading_is_apart_from_last_change(plc):
    from abscada.protocol_definition import AddressError
    device, runtime = plc
    runtime.start()
    wait_for(lambda: runtime.accepts_writes("Level") and runtime.accepts_writes("Normal"))
    before = runtime.reading("Level")
    wait_for(lambda: runtime.reading("Level")["last_good"] > before["last_good"] + 0.1)
    after = runtime.reading("Level")
    assert after["last_change"] == before["last_change"] and after["cause"] == ""   # constant, not old
    assert runtime.invalid_names() == {"PLC": []}
    device.values["%DB1.DBW2"] = device.values["DB1.W2"] = AddressError("no existe")
    wait_for(lambda: runtime.sample("Normal").quality == "bad")
    assert runtime.invalid_names() == {"PLC": ["Normal"]}
    row = runtime.reading("Normal")
    assert row["connection"] == "PLC" and row["cause"] == "address" and row["reason"] == "no existe"
    assert row["address"] and after["last_good"] - 1 < row["last_good"] <= time.time()


def test_each_invalid_variable_tells_its_cause_and_a_connection_without_data_since_when(plc):
    from abscada.protocol_definition import AddressError, GroupError, Uncertain
    device, runtime = plc
    def answer(value, cause):
        device.values["%DB1.DBW0"] = device.values["DB1.W0"] = value
        wait_for(lambda: runtime.reading("Level")["cause"] == cause)
        return runtime.reading("Level")
    runtime.start()
    wait_for(lambda: runtime.accepts_writes("Level") and runtime.accepts_writes("Normal"))
    assert answer(AddressError("no existe"), "address")["reason"] == "no existe"
    assert answer(GroupError([0], "esclavo mudo"), "no_answer")["reason"] == "esclavo mudo"
    assert answer(float("nan"), "value")["last_good"]
    assert answer(Uncertain(3, "sensor en duda"), "uncertain")["reason"] == "sensor en duda"
    assert runtime.diagnostics()["PLC"]["without_data_ms"] == 0        # the other one is fine
    # It answers, but nothing it says is of use: that is not a connection with data.
    for key in ("%DB1.DBW0", "DB1.W0", "%DB1.DBW2", "DB1.W2"):
        device.values[key] = AddressError("no existe")
    wait_for(lambda: runtime.diagnostics()["PLC"]["without_data_ms"] > 0)
    assert runtime.diagnostics()["PLC"]["connected"] and len(runtime.invalid_names()["PLC"]) == 2
    device.fail = "cable"
    wait_for(lambda: runtime.reading("Level")["cause"] == "disconnected")


def test_a_blocked_controller_shows_as_old_readings(plc):
    device, runtime = plc
    device.hold("connect")
    runtime.start()
    assert runtime.invalid_names() == {"PLC": ["Level", "Normal"]}
    assert runtime.reading("Level")["last_good"] is None and runtime.reading("Level")["cause"] == "disconnected"
    wait_for(lambda: runtime.diagnostics()["PLC"]["without_data_ms"] > 0)
    device.go("connect")
    wait_for(lambda: runtime.accepts_writes("Normal"))
    device.hold("read")
    assert device.inside["read"].wait(10)
    runtime._workers["PLC"].stale_after = 0.05
    runtime._watch.wake.set()
    wait_for(lambda: len(runtime.invalid_names()["PLC"]) == 2)
    row = runtime.reading("Level")
    assert row["cause"] == "stale" and row["quality"] == "uncertain" and "Sin lecturas" in row["reason"]
    assert runtime.diagnostics()["PLC"]["age_ms"] >= 50
    device.go("read")


def test_connection_metrics_are_separate(plc):
    device, runtime = plc
    runtime.start()
    wait_for(lambda: runtime.accepts_writes("Level"))
    runtime.write("Level", 3).result(5)
    wait_for(lambda: runtime.diagnostics()["PLC"]["period_p95_ms"] is not None)
    values = runtime.diagnostics()["PLC"]
    assert values["connected"] and values["connect_ms"] >= 0 and values["without_data_ms"] == 0
    assert values["cycle_p95_ms"] <= values["cycle_max_ms"] and values["period_p50_ms"] <= values["period_p95_ms"] <= values["period_max_ms"]
    assert values["order_p95_ms"] is not None and values["age_ms"] >= 0


def test_a_lasting_condition_stays_in_every_window_until_it_ends(tmp_path, monkeypatch):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from abscada.runtime_window import RuntimeWindow
    project = plant(tmp_path)
    project.screens["other"] = dict(width=300, height=200, elements=[])
    window = RuntimeWindow(project)
    window.start(); window.show()
    messages, text = [], ["Archivo desbordado: 1"]
    window.diagnostic.connect(messages.append)
    monkeypatch.setattr(window.runtime.operations, "notice", lambda: text[0])
    try:
        window.refresh()
        window.statusBar().showMessage("Otra cosa", 60000)
        for text[0] in ("Archivo desbordado: 2", "Archivo desbordado: 3"):
            window.refresh()
        popup = window.open_popup("other")
        window.refresh(); app.processEvents()
        for shown in (window, popup):
            assert shown.conditions_label.text() == "Archivo desbordado: 3" and shown.conditions_label.isVisible()
        assert window.statusBar().currentMessage() == "Otra cosa"
        assert messages == ["Archivo desbordado: 1"]      # not one line in the log per count
        window.setWindowState(Qt.WindowState.WindowFullScreen); app.processEvents()
        assert "desbordado: 3" in window.notice.text() and "Otra cosa" in window.notice.text()
        window.statusBar().clearMessage(); app.processEvents()
        assert window.notice.isVisible() and window.notice.text() == "Archivo desbordado: 3"
        text[0] = ""
        window.refresh()
        assert not window.notice.isVisible() and popup.conditions_label.text() == ""
    finally:
        text[0] = ""
        window.close()


# --- what the connectors answer -------------------------------------------------------------

class Grouped(Plc):
    """Grouped reads: ``answers`` are what each function returns next, or raises."""
    def __init__(self):
        super().__init__()
        self.transport_requests = 0
        self.answers = [{}, {0: 10, 1: 20}]

    def connect(self):
        super().connect()
        self.transport_requests = 0

    def prepare_reads(self, requests):
        def read(number):
            self._step("read")
            self.transport_requests += 3
            answer = self.answers[number]
            if isinstance(answer, Exception):
                raise answer
            return dict(answer)
        return [lambda number=number: read(number) for number in range(len(self.answers))]


@pytest.fixture
def grouped(tmp_path, monkeypatch):
    monkeypatch.setattr(acquisition, "RECONNECT_FIRST", 0)
    device = Grouped()
    register("test_grouped", device)
    runtime = Runtime(plant(tmp_path, linked=True, protocol="test_grouped"))
    runtime.start()
    yield device, runtime
    device.fail = None
    device.go("read"); device.go("connect")
    runtime.stop()
    REGISTRY.pop("test_grouped")


def cycles(runtime, count=3):
    """Wait until ``count`` more full cycles have ended."""
    worker = runtime._workers["PLC"]
    target = worker.telemetry["cycles"] + count
    wait_for(lambda: worker.telemetry["cycles"] >= target)


def test_a_variable_missing_from_an_answer_keeps_everything_it_had(grouped):
    device, runtime = grouped
    wait_for(lambda: runtime.accepts_writes("Level") and runtime.accepts_writes("Normal"))
    device.answers[1] = {0: 11}                 # Normal is not read any more
    cycles(runtime)
    sample, read = runtime.sample("Normal"), runtime.reading("Normal")
    cycles(runtime)
    assert runtime.sample("Normal") is sample and sample.quality == "good" and sample.value == 20
    assert runtime.reading("Normal")["last_good"] == pytest.approx(read["last_good"], abs=0.02)
    assert runtime.reading("Level")["last_good"] > read["last_good"]
    runtime._workers["PLC"].stale_after = 0.05
    runtime._watch.wake.set()
    wait_for(lambda: runtime.reading("Normal")["cause"] == "stale")
    runtime._workers["PLC"].stale_after = 60
    device.answers[1] = {0: 11, 1: 20}
    wait_for(lambda: runtime.reading("Normal")["last_good"] > read["last_good"] + 0.05)


def test_a_variable_not_answered_yet_is_uncertain_without_text(grouped):
    device, runtime = grouped
    runtime.stop()
    device.answers = [{}, {0: 10}]
    runtime.start()
    cycles(runtime)
    sample = runtime.sample("Normal")
    assert (sample.quality, sample.error) == ("uncertain", "") and not runtime.accepts_writes("Normal")
    assert runtime.reading("Normal")["last_good"] is None


def test_requests_are_the_ones_really_sent(grouped):
    device, runtime = grouped
    wait_for(lambda: runtime.accepts_writes("Level"))
    cycles(runtime)
    values = runtime.diagnostics()["PLC"]
    assert values["requests"] == 6 and values["groups"] == 2
    total = values["requests_total"]
    device.fail = "cable"
    wait_for(lambda: not runtime.accepts_writes("Level"))
    device.fail = None
    wait_for(lambda: runtime.accepts_writes("Level"))
    assert runtime.diagnostics()["PLC"]["requests_total"] > total    # goes on over the reconnection


def test_an_order_needs_an_answer_of_the_device_not_a_good_value(grouped):
    from abscada.protocol_definition import AddressError, GroupError, Uncertain
    device, runtime = grouped
    runtime.stop()
    device.answers[1] = {1: 20}             # Level has never been answered in this session
    runtime.start()
    wait_for(lambda: runtime.accepts_writes("Normal"))
    cycles(runtime)
    assert "no se ha leído" in runtime.refusal("Level")
    answers = [
        ({0: float("nan"), 1: 20}, "bad", ""), ({0: "texto", 1: 20}, "bad", ""), ({0: None, 1: 20}, "bad", ""),
        ({0: Uncertain(7, "sensor"), 1: 20}, "uncertain", ""), ({0: 5, 1: 20}, "good", ""),
        (GroupError([0, 1], "el esclavo 2 no responde"), "bad", "última lectura ha fallado.*el esclavo 2"),
        ({0: AddressError("no existe"), 1: 20}, "bad", "Dirección con error.*no existe"),
        ({1: 20}, "bad", "Dirección con error"),        # not read this time: what was known stands
        ({0: float("nan"), 1: 20}, "bad", "")]
    for number, (answer, quality, refusal) in enumerate(answers):
        device.answers[1] = answer
        cycles(runtime)
        assert runtime.sample("Level").quality == quality
        assert bool(runtime.value_problem("Level")) == (quality != "good")
        if refusal:
            with pytest.raises(ValueError, match=refusal):
                runtime.write("Level", number)
            runtime.release("Level", number).result(5)       # stopping is always tried
        else:
            runtime.write("Level", number).result(5)
        assert device.sent[-1] == number and runtime.diagnostics()["PLC"]["connected"]


def test_an_answer_of_the_previous_session_admits_no_order(grouped):
    device, runtime = grouped
    wait_for(lambda: runtime.accepts_writes("Level"))
    device.answers[1] = {1: 20}
    device.fail = "cable"
    wait_for(lambda: not runtime.accepts_writes("Normal"))
    device.fail = None
    wait_for(lambda: runtime.accepts_writes("Normal"))
    cycles(runtime)
    assert "no se ha leído" in runtime.refusal("Level")


def script_outcome(runtime, name):
    """Run a script now; the messages of its failures."""
    runtime.scripts.submit(name)
    done = lambda: [row for row in runtime.scripts.diagnostics() if row["script"] == name]
    wait_for(lambda: done())
    return " ".join(row["message"] for row in done() if row["status"] == "error")


def test_a_script_can_put_right_a_value_that_is_not_valid(grouped):
    device, runtime = grouped
    device.answers[1] = {0: float("nan"), 1: 20}
    wait_for(lambda: runtime.accepts_writes("Level") and runtime.accepts_writes("Normal"))
    runtime.project.scripts.update(fix="ctx.write('Level', 30)", step="ctx.write('Level', ctx.read('Level') + 1)")
    outcome = script_outcome(runtime, "fix")
    wait_for(lambda: device.sent == [30])
    assert not outcome
    assert "Level" in script_outcome(runtime, "step")     # it reads what is not valid
    assert device.sent == [30]


def test_the_connector_error_reaches_whoever_gave_the_order(grouped, monkeypatch):
    class TooBig(ValueError):
        pass
    device, runtime = grouped
    wait_for(lambda: runtime.accepts_writes("Level"))
    monkeypatch.setattr(device, "write", lambda *a: (_ for _ in ()).throw(TooBig("no cabe")))
    with pytest.raises(TooBig):
        runtime.write("Level", 5).result(5)
    assert runtime.accepts_writes("Level")
