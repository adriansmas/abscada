import copy
import json
import time
import pytest
from abscada.alarms import AlarmEngine, Occurrence, condition, state
from abscada.project import Project
from abscada.runtime import Runtime, Sample
from abscada.storage import Repository, ArchiveReader, RuntimeLease, database_path, ProjectSampleReader
from test_core import DEMO, wait_for


@pytest.fixture
def operational_project(tmp_path):
    project = Project.load(DEMO)
    project.root = tmp_path
    project.connections = []
    project.types = {}; project.faceplates = {}
    project.variables = [dict(name="Level", type="float", initial=0.0, writable=True),
                         dict(name="Fault", type="bool", initial=False, writable=True)]
    project.screens = {"main": dict(width=1000, height=650, elements=[])}
    project.manifest["startup_screen"] = "main"
    project.alarms = dict(retention_days=30, categories=[dict(id="process", name="Proceso", color="#d74c4c")],
        items=[dict(id="high", message="Nivel alto", tag="Level", category="process", condition="high", threshold=80,
            hysteresis=5, priority=800, ack_required=True, enabled=True, on_delay_ms=0, off_delay_ms=0)])
    project.historian = dict(retention_days=7, files=[
        dict(id="both", name="Registro 50 ms", interval_ms=50, variables=["Level", "Fault"])])
    project.trends = dict(process=dict(title="Proceso", window_seconds=60,
        axes=[dict(id="level", title="Nivel (%)", side="left", auto=False, min=0, max=100, visible=True),
              dict(id="digital", title="Estado", side="right", auto=False, min=0, max=1, visible=False)],
        curves=[dict(id="level", tag="Level", axis="level", color="#147d75", width=3, visible=True),
                dict(id="fault", tag="Fault", axis="digital", color="#d74c4c", width=1, visible=True)]))
    project.alarm_views = dict(process=dict(title="Alarmas de proceso", categories=["process"], min_priority=1, mode="pending", allow_ack=True))
    project.save()
    return Project.load(tmp_path)


@pytest.fixture
def repository(tmp_path):
    repo = Repository(tmp_path/"archive.sqlite3")
    yield repo
    repo.close()


@pytest.mark.parametrize("operator,threshold,entry,hold,clear", [("high",80,85,76,74), ("low",20,15,24,26)])
def test_hysteresis(operator, threshold, entry, hold, clear):
    alarm = dict(condition=operator, threshold=threshold, hysteresis=5)
    assert condition(alarm, entry)
    assert condition(alarm, hold, True)
    assert not condition(alarm, clear, True)
    assert not condition(alarm, hold, False)


def enter_alarm(repository, alarm, value, at, returned=None):
    """An occurrence written straight to the archive; its row id."""
    occurrence = Occurrence(alarm, value, at, True)
    repository.record([("incoming", occurrence)])
    if returned:
        occurrence.returned_at = returned
        repository.record([("outgoing", occurrence)])
    return occurrence.id


class Evaluation:
    """An engine whose events go straight to the repository; it starts from what that holds."""
    def __init__(self, definitions, repository):
        self.repository = repository
        self.engine = AlarmEngine(definitions, lambda *event: repository.record([event]), repository.open_occurrences())

    def observe(self, value, quality, monotonic, wall):
        self.engine.observe("Level", Sample(value, quality, wall), monotonic, wall)

    @property
    def active(self):
        return {key: occurrence.id for key, occurrence in self.engine.active.items()}


def test_alarm_occurrence_ack_return_and_reactivation(repository, operational_project):
    engine = Evaluation(operational_project.alarms["items"], repository)
    engine.observe(90, "good", 1, 100)
    first = engine.active["high"]
    assert state(repository.open_occurrences()[0]) == "Activa · pendiente ACK"
    assert repository.acknowledge([first],101,"Ana","Revisado") == 1
    assert repository.acknowledge([first],102,"Ana") == 0
    assert state(repository.open_occurrences()[0]) == "Activa · reconocida"
    engine.observe(0, "good", 2, 103)
    engine.observe(95, "good", 3, 104)
    second = engine.active["high"]
    assert second != first
    repository.connection.commit()
    reader = ArchiveReader(repository.path)
    events = reader.alarms("events")
    assert [e["event"] for e in reversed(events)] == ["incoming","ack","outgoing","incoming"]
    assert events[-2]["ack_by"] == "Ana"
    history = reader.alarms("history")
    assert next(r for r in history if r["id"] == first)["returned_at"] == 103
    assert len(reader.alarms("pending")) == 1


def test_return_before_ack_keeps_occurrence_pending(repository, operational_project):
    engine = Evaluation(operational_project.alarms["items"], repository)
    engine.observe(90, "good", 1, 100)
    first = engine.active["high"]
    engine.observe(0, "good", 2, 101)
    engine.observe(90, "good", 3, 102)
    repository.connection.commit()
    reader = ArchiveReader(repository.path)
    assert len(reader.alarms()) == 2
    assert state(next(r for r in reader.alarms() if r["id"] == first)) == "Retornada · pendiente ACK"
    repository.acknowledge([first],103,"Luis")
    repository.connection.commit()
    assert len(reader.alarms()) == 1


def test_delay_quality_and_restart_recovery(repository, operational_project):
    alarm = dict(operational_project.alarms["items"][0], on_delay_ms=1000, off_delay_ms=1000)
    engine = Evaluation([alarm], repository)
    engine.observe(90, "good", 0, 100)
    engine.engine.advance(0.9); assert not engine.active
    engine.observe(90, "bad", 0.95, 101)
    engine.engine.advance(2); assert not engine.active
    engine.observe(90, "good", 3, 103)
    engine.engine.advance(4); assert "high" in engine.active
    repository.connection.commit()
    restored = Evaluation([alarm], repository)
    assert restored.active == engine.active
    restored.observe(0, "bad", 5, 105)
    restored.engine.advance(7); assert "high" in restored.active
    restored.observe(0, "good", 8, 108)
    restored.engine.advance(8.9); assert "high" in restored.active
    restored.engine.advance(9); assert not restored.active


def test_retention_preserves_pending_and_active_alarms(repository, operational_project):
    alarm = operational_project.alarms["items"][0]
    active, pending, closed = (enter_alarm(repository, alarm, 90, *times) for times in ((1,), (2, 3), (4, 5)))
    repository.acknowledge([closed],6,"Op")
    repository.sample("Level",Sample(3,"good",1),1)
    repository.prune(864000,1,1); repository.connection.commit()
    reader = ArchiveReader(repository.path)
    assert {r["id"] for r in reader.alarms("history")} == {active,pending}
    assert reader.samples("Level",0,100) == []


def test_runtime_archive_ack_and_restart(operational_project):
    runtime = Runtime(operational_project); runtime.start()
    reader = ArchiveReader(database_path(operational_project))
    try:
        runtime.write("Level",90)
        wait_for(lambda: bool(reader.alarms()))
        first = reader.alarms()[0]
        wait_for(lambda: len(ProjectSampleReader(operational_project).samples("Level",0,time.time()+1))>=3)
        runtime.write("Level",0)
        wait_for(lambda: reader.alarms()[0]["returned_at"] is not None)
        assert runtime.operations.acknowledge([first["id"]],"Operador 1","Corregida") == 1
        assert reader.alarms() == []
        assert reader.alarms("history")[0]["ack_by"] == "Operador 1"
        runtime.write("Level",90)
        wait_for(lambda: len(reader.alarms())==1)
    finally:
        runtime.stop()
    # Restart preserves the open occurrence and returns it on the first valid local value.
    runtime = Runtime(operational_project); runtime.start()
    try:
        wait_for(lambda: reader.alarms()[0]["returned_at"] is not None)
        assert len(reader.alarms()) == 1
        assert runtime.operations.acknowledge([reader.alarms()[0]["id"]],"Operador 2") == 1
    finally:
        runtime.stop()
    assert not runtime.operations.thread.is_alive()


def write_historian(project, document):
    """historian.json as an older version left it."""
    (project.root / "historian.json").write_text(json.dumps(document), encoding="utf-8")


def test_the_old_logging_format_exists_only_until_it_is_loaded(operational_project):
    write_historian(operational_project, dict(retention_days=7, tags=[dict(tag="Level", interval_ms=50)]))
    project = Project.load(operational_project.root)
    project.save()
    saved = json.loads((project.root / "historian.json").read_text(encoding="utf-8"))
    assert "tags" not in saved and saved["files"][0]["variables"] == ["Level"]
    # An empty leftover of the old list is dropped; both forms together are not guessed.
    write_historian(project, dict(saved, tags=[]))
    assert "tags" not in Project.load(project.root).historian
    write_historian(project, dict(saved, tags=[dict(tag="Fault", interval_ms=50)]))
    with pytest.raises(ValueError, match="historian.json.*formato antiguo"):
        Project.load(project.root)
    for wrong, reason in (([dict(tag="Level"), dict(tag="Level", interval_ms=50)], "«Level» está dos veces"),
                          ([dict(tag="Nada")], "no existe la variable «Nada»")):
        write_historian(project, dict(tags=wrong))
        with pytest.raises(ValueError, match=f"historian.json.*{reason}"):
            Project.load(project.root)
    # And nothing in memory takes it back to disk.
    operational_project.historian = dict(tags=[dict(tag="Level", interval_ms=50)])
    with pytest.raises(ValueError, match="files"):
        operational_project.validate()


def test_legacy_tag_logging_is_converted_on_loading_and_recorded_in_files(operational_project):
    """The old historian["tags"] (with «on change» and deadband) no longer reaches the Runtime:
    loading a project turns it into recording files, which are cyclic, and keeps the old rows."""
    write_historian(operational_project, dict(retention_days=7, tags=[
        dict(tag="Level", mode="change", interval_ms=50, deadband=2), dict(tag="Fault", interval_ms=200)]))
    old = Repository(database_path(operational_project))
    old.sample("Level", Sample(5.0, "good", time.time()-60), time.time()-60)
    old.connection.commit(); old.close()
    project = Project.load(operational_project.root)
    assert "tags" not in project.historian
    assert [(f["interval_ms"], f["variables"]) for f in project.historian["files"]] == [(50, ["Level"]), (200, ["Fault"])]
    runtime = Runtime(project); runtime.start()
    reader = ProjectSampleReader(project)
    try:
        wait_for(lambda: len(reader.samples("Level",0,time.time()+1)) >= 3)
    finally:
        runtime.stop()
    assert reader.samples("Level",0,time.time()+1)[0]["numeric"] == 5
    assert len(ArchiveReader(database_path(project)).samples("Level",0,time.time()+1)) == 1   # nothing new there


def test_repository_queries_bounded_extrema_and_gaps(repository):
    for i in range(12000):
        repository.sample("Level", Sample(900 if i==6000 else 1,"bad" if i==8000 else "good",i),i)
    repository.connection.commit()
    rows = ArchiveReader(repository.path).samples("Level",0,11999,limit=500)
    assert len(rows)<=500
    assert rows[0]["recorded_at"] == 0 and rows[-1]["recorded_at"] == 11999
    assert max(row["numeric"] for row in rows) == 900
    assert any(row["quality"]=="bad" for row in rows)


def test_single_writer_lease_and_database_version(tmp_path):
    first, second = RuntimeLease(tmp_path/"runtime.lock"), RuntimeLease(tmp_path/"runtime.lock")
    first.acquire()
    try:
        with pytest.raises(RuntimeError, match="Ya existe"):
            second.acquire()
    finally:
        first.close()
    second.acquire(); second.close()
    repository = Repository(tmp_path/"archive.sqlite3")
    repository.connection.execute("PRAGMA user_version=99"); repository.close()
    with pytest.raises(ValueError, match="Versión"):
        Repository(tmp_path/"archive.sqlite3")


def test_online_backup_includes_committed_wal_records(repository, operational_project, tmp_path):
    instance = enter_alarm(repository, operational_project.alarms["items"][0], 90, time.time())
    repository.sample("Level",Sample(90,"good",time.time()),time.time())
    repository.connection.commit()
    backup = tmp_path/"backup.sqlite3"
    ArchiveReader(repository.path).backup(backup)
    assert ArchiveReader(backup).alarms()[0]["id"] == instance
    assert len(ArchiveReader(backup).samples("Level",0,time.time()+1)) == 1
    with pytest.raises(ValueError):
        ArchiveReader(repository.path).backup(repository.path)


def test_s7_alarm_and_historian_use_acquired_values(plc_project, tmp_path):
    project = copy.deepcopy(plc_project); project.root=tmp_path
    project.alarms=dict(categories=[dict(id="equipment",name="Equipo",color="#d74c4c")],
        items=[dict(id="setpoint_high",message="Consigna alta",tag="Pump1.setpoint",category="equipment",condition="high",threshold=55,priority=700,ack_required=True)])
    project.historian=dict(files=[dict(id="setpoint",name="Consigna",interval_ms=50,variables=["Pump1.setpoint"])],retention_days=7)
    project.connections[0]["poll_ms"]=50
    runtime=Runtime(project); reader=ArchiveReader(database_path(project)); records=ProjectSampleReader(project); runtime.start()
    try:
        wait_for(lambda: bool(reader.alarms()))
        row=reader.alarms()[0]; assert row["value"]=="60.0"
        runtime.write("Pump1.setpoint",20)
        wait_for(lambda: reader.alarms()[0]["returned_at"] is not None)
        wait_for(lambda: any(r["value"]=="20.0" for r in records.samples("Pump1.setpoint",0,time.time()+1)))
        runtime.operations.acknowledge([row["id"]],"Ana")
        assert reader.alarms()==[]
    finally:
        runtime.stop()


@pytest.mark.parametrize("change", [
    lambda p: p.alarms["items"][0].update(tag="Missing"),
    lambda p: p.alarms["items"][0].update(condition="true"),
    lambda p: p.alarms["items"][0].update(hysteresis=-1),
    lambda p: p.alarms["items"][0].update(category="missing"),
    lambda p: p.historian["files"][0].update(interval_ms=0),
    lambda p: p.trends["process"]["curves"][0].update(axis="missing"),
    lambda p: p.trends["process"]["axes"][0].update(min=200,max=100),
    lambda p: p.trends["process"]["curves"][0].update(color="wrong"),
    lambda p: p.alarm_views["process"].update(categories=["missing"]),
])
def test_operational_configuration_rejects_invalid_references(operational_project, change):
    change(operational_project)
    with pytest.raises(ValueError):
        operational_project.validate()


def test_bad_quality_alarm_follows_the_data_not_the_value(repository, operational_project):
    alarm = dict(operational_project.alarms["items"][0], id="no_data", condition="bad_quality", on_delay_ms=1000, off_delay_ms=0)
    engine = Evaluation([alarm], repository)
    engine.observe(90, "good", 0, 100)
    engine.engine.advance(5); assert not engine.active
    engine.observe(90, "bad", 6, 106)
    engine.engine.advance(6.9); assert not engine.active
    engine.engine.advance(7); assert "no_data" in engine.active
    engine.observe(0, "uncertain", 8, 108)
    engine.engine.advance(9); assert "no_data" in engine.active
    engine.observe(0, "good", 10, 110)
    assert not engine.active


def test_bad_quality_alarm_accepts_any_simple_type(operational_project):
    operational_project.variables.append(dict(name="Trama", type="string", initial="", writable=True))
    operational_project.alarms["items"].append(dict(operational_project.alarms["items"][0], id="trama", tag="Trama", condition="bad_quality"))
    operational_project.validate()
    operational_project.alarms["items"][-1]["condition"] = "high"
    with pytest.raises(ValueError):
        operational_project.validate()
