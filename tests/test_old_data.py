"""Data that nobody reads any more: a device that goes silent without closing the connection.

It becomes uncertain in the store, once and like any other change, so everybody sees the same.
The device of these tests is really blocked inside its read; the cases about times move the clock
of a worker without threads."""
import threading
import time

import pytest
from abscada import acquisition, tag_store
from abscada.acquisition import OrderRejected
from abscada.connectors import REGISTRY, register
from abscada.protocol_definition import AddressError, Uncertain
from abscada.runtime import Runtime
from abscada.script_runner import Context
from abscada.storage import ArchiveReader, ProjectSampleReader, database_path
from test_core import wait_for
from test_runtime_core import Clock, Grouped, Plc, history, plant, plc  # noqa: F401  (fixture)


def patience(runtime, seconds):
    """How long without readings makes a value old, from now on."""
    runtime._workers["PLC"].stale_after = seconds
    runtime._watch.wake.set()


def silence(device, runtime):
    """The device stops inside a read and its values get old."""
    device.hold("read")
    assert device.inside["read"].wait(10)
    patience(runtime, 0.05)
    wait_for(lambda: runtime.reading("Level")["cause"] == "stale" and runtime.reading("Normal")["cause"] == "stale")


def answer(device, runtime):
    patience(runtime, 60)
    device.go("read")
    wait_for(lambda: runtime.sample("Level").quality == runtime.sample("Normal").quality == "good")


@pytest.fixture
def running(plc):  # noqa: F811
    device, runtime = plc
    runtime.start()
    wait_for(lambda: runtime.sample("Level").quality == runtime.sample("Normal").quality == "good")
    return device, runtime


# --- one truth ------------------------------------------------------------------------------

def test_an_old_value_is_one_change_that_every_way_of_reading_sees(running):
    device, runtime = running
    feed = runtime.subscribe(["Level"])
    feed.read()
    revision = runtime.revision
    silence(device, runtime)
    sample = runtime.sample("Level")
    assert (sample.value, sample.quality) == (10, "uncertain") and "Sin lecturas" in sample.error
    assert runtime.snapshot()["Level"] is sample
    revision, samples, complete = runtime.updates(revision)
    assert samples == {"Level": sample, "Normal": runtime.sample("Normal")} and not complete
    assert runtime.invalid_names() == {"PLC": ["Level", "Normal"]}
    assert runtime.reading("Level")["last_good"] <= sample.timestamp - 0.05
    assert runtime.reading("Level")["quality"] == "uncertain" and runtime.reading("Level")["reason"] == sample.error
    values = runtime.diagnostics()["PLC"]
    assert values["silent"] and values["without_data_ms"] >= 50
    runtime._workers["PLC"].age()                   # looked at again: it was told already
    assert runtime.revision == revision and runtime.sample("Level") is sample
    answer(device, runtime)                          # with the same value
    assert [(item.sample.value, item.sample.quality) for item in feed.read().items] == [(10, "uncertain"), (10, "good")]
    assert runtime.reading("Level")["cause"] == "" and not runtime.diagnostics()["PLC"]["silent"]
    assert runtime.diagnostics()["PLC"]["without_data_ms"] == 0
    silence(device, runtime)                         # and it may happen again
    assert [item.sample.quality for item in feed.read().items] == ["uncertain"]
    feed.close()


def test_a_cut_after_the_silence_has_its_own_cause_and_keeps_the_last_reading(running):
    device, runtime = running
    silence(device, runtime)
    last = runtime.reading("Level")["last_good"]
    device.hold("connect")
    device.fail = "cable"
    device.go("read")
    wait_for(lambda: runtime.reading("Level")["cause"] == "disconnected")
    assert runtime.sample("Level").quality == "bad" and runtime.reading("Level")["last_good"] == pytest.approx(last, abs=0.01)


def test_stopping_with_the_device_blocked_is_the_last_word(running):
    device, runtime = running
    silence(device, runtime)
    watching = runtime._watch.thread
    with pytest.raises(TimeoutError):
        runtime.stop(timeout=0.05)
    assert not watching.is_alive()
    sample = runtime.sample("Level")
    assert (sample.quality, sample.error) == ("uncertain", "Runtime detenido")
    assert runtime.reading("Level")["cause"] != "stale"
    device.go("read")
    wait_for(lambda: not runtime._threads())
    assert runtime.sample("Level") is sample


# --- who uses it ----------------------------------------------------------------------------

def alarmed(root, protocol, **options):
    project = plant(root, linked=True, protocol=protocol, **options)
    runtime = Runtime(project)
    runtime.start()
    wait_for(lambda: runtime.sample("Level").quality == "good")
    return project, runtime


@pytest.fixture
def device():
    device = Plc()
    register("test_old", device)
    yield device
    for gate in device.gates.values():
        gate.set()
    REGISTRY.pop("test_old")


def test_the_alarm_of_no_valid_data_goes_off_with_a_blocked_device_and_returns_alone(tmp_path, device):
    project, runtime = alarmed(tmp_path, "test_old", condition="bad_quality", delay=300)
    try:
        assert history(project) == []
        silence(device, runtime)
        since = runtime.sample("Level").timestamp
        wait_for(lambda: len(history(project)) == 1)
        row, = history(project)
        assert row["entered_at"] == pytest.approx(since + 0.3, abs=0.01) and row["returned_at"] is None
        answer(device, runtime)
        wait_for(lambda: history(project)[0]["returned_at"] is not None)
        assert history(project)[0]["returned_at"] == pytest.approx(runtime.sample("Level").timestamp, abs=0.01)
    finally:
        device.go("read"); runtime.stop()


def test_an_alarm_of_value_stays_as_it_was_while_the_device_is_blocked(tmp_path, device):
    device.values["%DB1.DBW0"] = device.values["DB1.W0"] = 90
    project, runtime = alarmed(tmp_path, "test_old")
    try:
        wait_for(lambda: len(history(project)) == 1)
        silence(device, runtime)
        runtime.operations.alarm_summary             # everything due is resolved
        answer(device, runtime)
    finally:
        device.go("read"); runtime.stop()
    row, = history(project)
    assert row["returned_at"] is None


def test_an_old_value_cancels_the_delay_of_an_alarm_of_value(tmp_path, device):
    project, runtime = alarmed(tmp_path, "test_old", delay=1500)
    try:
        device.values["%DB1.DBW0"] = device.values["DB1.W0"] = 90
        wait_for(lambda: runtime.sample("Level").value == 90)
        high = runtime.sample("Level").timestamp
        silence(device, runtime)
        assert runtime.sample("Level").timestamp < high + 1.5
        time.sleep(max(0, high + 1.7 - time.time()))   # the delay itself, not a synchronisation
        assert runtime.operations.alarm_summary["active"] == 0
    finally:
        device.go("read"); runtime.stop()
    assert history(project) == []


def test_scripts_do_not_read_an_old_value(running):
    from types import SimpleNamespace
    device, runtime = running
    runner = SimpleNamespace(revision=None)
    def context():
        runner.revision = None
        return Context(dict(event="test", samples=runtime.scripts.changes(runner)["samples"]))
    assert context().read("Level") == 10
    silence(device, runtime)
    ctx = context()
    assert ctx.quality("Level") == "uncertain" and ctx.samples["Level"]["value"] == 10
    with pytest.raises(ValueError):
        ctx.read("Level")
    answer(device, runtime)
    assert context().read("Level") == 10


def test_an_old_value_is_recorded_as_uncertain(tmp_path, device):
    project = plant(tmp_path, linked=True, protocol="test_old")
    project.historian = dict(retention_days=2, files=[dict(id="f", name="F", interval_ms=100, variables=["Level"])])
    project.validate()
    runtime = Runtime(project)
    start = time.time()
    def recorded():
        return [row["quality"] for row in ProjectSampleReader(project).samples("Level", start, time.time() + 1)]
    try:
        runtime.start()
        wait_for(lambda: "good" in recorded())
        silence(device, runtime)
        wait_for(lambda: recorded()[-1] == "uncertain")
        answer(device, runtime)
        wait_for(lambda: recorded()[-1] == "good")
    finally:
        device.go("read"); runtime.stop()


# --- orders ---------------------------------------------------------------------------------

def test_no_order_waits_for_a_silent_device_to_wake_up(running):
    device, runtime = running
    device.hold("read")
    assert device.inside["read"].wait(10)
    before = runtime.write("Level", 1)                # nobody knows yet
    ending = runtime.release("Level", 0)
    patience(runtime, 0.05)
    wait_for(lambda: runtime.reading("Level")["cause"] == "stale")
    assert "no contesta" in runtime.refusal("Level") and not runtime.accepts_writes("Level")
    with pytest.raises(OrderRejected, match="no contesta"):
        runtime.write("Level", 2)
    device.go("read")
    with pytest.raises(OrderRejected, match="después de dar la orden"):
        before.result(5)
    answer(device, runtime)
    ending.result(5)                                  # stopping what a button started is always sent
    runtime.write("Level", 3).result(5)
    assert device.sent == [0, 3]


# --- times: a worker without threads --------------------------------------------------------

@pytest.fixture
def manual(tmp_path, monkeypatch):
    """``build(poll_ms, count)`` gives a connected worker, its device and the clock that rules it."""
    clock = Clock()
    monkeypatch.setattr(acquisition, "time", clock)
    monkeypatch.setattr(tag_store, "time", clock)
    device = Grouped()
    device.answers = [{0: 10}, {1: 20}]
    register("test_manual", device)

    def build(poll_ms=1000):
        project = plant(tmp_path, linked=True, protocol="test_manual")
        project.connections[0]["poll_ms"] = poll_ms
        runtime = Runtime(project)
        worker = runtime._workers["PLC"]
        worker.closed = False
        worker._connect()
        return runtime, worker, device, clock
    yield build
    REGISTRY.pop("test_manual")


def qualities(runtime):
    return [runtime.sample(name).quality for name in ("Level", "Normal")]


def test_the_watch_sleeps_until_the_first_reading_that_could_be_old(manual):
    runtime, worker, device, clock = manual()
    worker._cycle(True)
    assert worker.age() == pytest.approx(5)
    clock.now += 2
    worker._read(1)
    assert worker.age() == pytest.approx(3)
    clock.now += 3
    assert worker.age() == 0 and qualities(runtime) == ["good", "good"]    # not more than 5 s yet
    clock.now += 0.001
    assert worker.age() == pytest.approx(1.999)
    assert qualities(runtime) == ["uncertain", "good"]
    assert runtime.sample("Level").timestamp == clock.time()
    assert worker.age() == pytest.approx(1.999)      # the group already told is not waited for


def test_with_a_long_period_it_waits_for_three_cycles(manual):
    runtime, worker, device, clock = manual(60_000)
    worker._cycle(True)
    clock.now += 179
    assert worker.age() == pytest.approx(1) and qualities(runtime) == ["good", "good"]
    assert not worker.silent(clock.now) and worker.refusal("Level") == ""
    clock.now += 2
    worker.age()
    assert qualities(runtime) == ["uncertain", "uncertain"]


def test_a_slow_connection_is_not_a_silent_one(manual):
    runtime, worker, device, clock = manual()
    step = device._step
    def slow(name):
        clock.now += 4                                # each of the three groups: cycles of 12 s
        worker.age()
        step(name)
    device._step = slow
    device.answers = [{0: 10}, {1: 20}, {}]
    worker._connect()
    feed = runtime.subscribe(["Level", "Normal"])
    for _ in range(4):
        worker._cycle(True)
    assert {item.sample.quality for item in feed.read().items[2:]} == {"good"}
    clock.now += 37                                   # three of its cycles
    worker.age()
    assert qualities(runtime) == ["uncertain", "uncertain"]


def test_a_device_blocked_in_its_first_cycle_is_noticed(manual):
    runtime, worker, device, clock = manual()
    worker._read(0)
    clock.now += 5.5
    worker.age()
    assert qualities(runtime) == ["uncertain", "uncertain"] and runtime.reading("Level")["cause"] == "stale"
    assert runtime.reading("Normal")["cause"] == "unread"


def test_only_what_is_missing_from_the_answers_gets_old(manual):
    runtime, worker, device, clock = manual()
    device.answers = [{0: 10, 1: 20}]
    worker.groups = worker.groups[:1]
    worker._cycle(True)
    device.answers = [{0: 10}]
    for _ in range(6):
        clock.now += 1
        worker._cycle(True)
        worker.age()
    assert qualities(runtime) == ["good", "uncertain"]
    assert runtime.reading("Normal")["cause"] == "stale"
    assert worker.refusal("Normal") == ""             # the device is there: the order goes out now
    assert runtime.value_problem("Normal") != ""      # but none is worked out from that value
    device.answers = [{0: 10, 1: 20}]
    worker._cycle(True)
    assert qualities(runtime) == ["good", "good"] and runtime.reading("Normal")["cause"] == ""


def test_what_the_device_already_doubted_keeps_its_own_reason(manual):
    runtime, worker, device, clock = manual()
    device.answers = [{0: Uncertain(3, "sensor en duda"), 1: 20}, {}]
    worker._cycle(True)
    clock.now += 6
    worker.age()
    assert runtime.reading("Level")["cause"] == "uncertain" and runtime.sample("Level").error == "sensor en duda"
    assert runtime.reading("Normal")["cause"] == "stale"
    device.answers = [{0: 3, 1: Uncertain(20, "sensor en duda")}, {}]
    worker._cycle(True)
    assert runtime.reading("Normal")["cause"] == "uncertain"
    device.answers = [{0: 3, 1: AddressError("no existe")}, {}]
    worker._cycle(True)
    assert runtime.reading("Normal")["cause"] == "address"


def test_a_reading_that_arrives_while_the_watch_decides_wins(manual):
    """The reading gets in just before the section in which the watch would have marked it."""
    runtime, worker, device, clock = manual()
    worker._cycle(True)
    before = runtime.sample("Level")
    clock.now += 6
    lock = runtime.store.lock

    class Late:
        def __enter__(self):
            runtime.store.lock = lock
            worker._cycle(True)
            return lock.__enter__()

        def __exit__(self, *error):
            return lock.__exit__(*error)
    runtime.store.lock = Late()
    assert worker.age() == pytest.approx(5)
    assert runtime.sample("Level") is before and qualities(runtime) == ["good", "good"]


def test_nothing_gets_old_without_a_connection_or_stopped(manual):
    runtime, worker, device, clock = manual()
    worker._cycle(True)
    worker.closed = True
    clock.now += 100
    assert worker.age() == 5 and qualities(runtime) == ["good", "good"]
    worker.closed = False
    worker._disconnected(ConnectionError("cable"))
    clock.now += 100
    worker.age()
    assert qualities(runtime) == ["bad", "bad"] and runtime.sample("Level").error == "cable"


# --- all at once ----------------------------------------------------------------------------

def test_ten_thousand_that_get_old_at_once_lose_no_event_and_let_others_in(tmp_path, monkeypatch):
    count = 10_000
    device = Grouped()
    device.answers = [{index: 1 for index in range(count)}]
    register("test_storm", device)
    project = plant(tmp_path, linked=True, protocol="test_storm", condition="bad_quality")
    alarm = project.alarms["items"][0]
    project.variables[:] = [dict(name=f"V{i}", type="int", initial=0, writable=False,
                                 binding=dict(connection="PLC", address=f"DB1.W{i * 2}")) for i in range(count)]
    project.alarms["items"] = [dict(alarm, id=f"a{i}", tag=f"V{i}", on_delay_ms=3000) for i in range(count)]   # not those of the start
    project.validate()
    runtime = Runtime(project)
    sizes, apply = [], runtime.store.apply
    try:
        runtime.start()
        wait_for(lambda: runtime.invalid_names() == {"PLC": []}, 20)
        device.hold("read")
        assert device.inside["read"].wait(10)
        monkeypatch.setattr(runtime.store, "apply", lambda updates: (sizes.append(len(updates)), apply(updates))[1])
        patience(runtime, 0.05)
        wait_for(lambda: len(runtime.invalid_names()["PLC"]) == count, 20)
        assert sizes == [acquisition.AGE_BLOCK] * (count // acquisition.AGE_BLOCK)
        wait_for(lambda: runtime.operations.alarm_summary["active"] == count, 20)
    finally:
        device.go("read")
        runtime.stop(20)
        REGISTRY.pop("test_storm")
    entered, = ArchiveReader(database_path(project)).query("SELECT COUNT(*) AS n, COUNT(DISTINCT alarm_id) AS alarms FROM alarm_instances")
    assert (entered["n"], entered["alarms"]) == (count, count)
