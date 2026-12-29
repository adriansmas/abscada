"""Status bar and window of the communications: signals without a valid value and connections."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import csv
import time
import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from abscada import acquisition, communications_window
from abscada.communications_window import CommunicationsWindow, assessment, cause_text, duration, is_mute
from abscada.protocol_definition import AddressError, Uncertain
from abscada.runtime import Runtime
from abscada.runtime_window import RuntimeWindow
from test_operational_ui import pump_until
from abscada.storage import ArchiveReader, database_path
from test_operations import operational_project  # noqa: F401
from test_runtime_core import REGISTRY, Plc, plant, register


@pytest.fixture
def station(tmp_path, monkeypatch):
    """A main window over a PLC of the test, with its clock stopped: ``tick`` moves it."""
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(acquisition, "RECONNECT_FIRST", 0)
    device = Plc()
    register("test_plc", device)
    window = RuntimeWindow(plant(tmp_path, linked=True, protocol="test_plc"))
    window.show()
    def tick():
        window.next_band = 0.0
        window.refresh()
    yield device, window, tick
    device.fail = None
    for gate in device.gates.values():
        gate.set()
    window.close(); app.processEvents()
    REGISTRY.pop("test_plc")


def refuse(device, *keys):
    for key in keys:
        device.values[key] = AddressError("no existe")


LEVEL, NORMAL = ("%DB1.DBW0", "DB1.W0"), ("%DB1.DBW2", "DB1.W2")


def shown(window, text):
    def check():
        window[2]()
        return window[1].signals_button.text() == text
    pump_until(check)


def rows(view):
    return [[view.model().index(row, column).data() for column in range(view.model().columnCount())] for row in range(view.model().rowCount())]


def test_the_bar_counts_the_signals_without_a_valid_value(station):
    device, window, _ = station
    window.start(); window.timer.stop()
    shown(station, "0 señales sin dato válido")
    assert window.comms_button.text() == "Comunicaciones: 1 de 1" and "c0392b" not in window.signals_button.styleSheet()
    refuse(device, *NORMAL)
    shown(station, "1 señal sin dato válido")
    assert "c0392b" in window.signals_button.styleSheet()
    device.fail = "cable"
    shown(station, "2 señales sin dato válido")
    assert window.comms_button.text() == "Comunicaciones: 0 de 1" and "c0392b" in window.comms_button.styleSheet()


def test_a_connection_that_gives_nothing_of_use_does_not_look_normal(station, monkeypatch):
    device, window, tick = station
    monkeypatch.setattr(communications_window, "MUTE_SECONDS", 0.2)
    refuse(device, *LEVEL, *NORMAL)
    window.start(); window.timer.stop()
    def attention():
        tick()
        return window.conditions_label.text()
    pump_until(attention)
    assert window.runtime.diagnostics()["PLC"]["connected"]
    assert window.comms_button.text() == "Comunicaciones: 0 de 1" and window.conditions_label.text() == "Conectada, pero sin ningún dato válido: PLC"
    device.values.update({key: 3 for key in LEVEL + NORMAL})
    pump_until(lambda: not attention())
    assert window.comms_button.text() == "Comunicaciones: 1 de 1"


@pytest.mark.parametrize("values,invalid,expected", [
    (dict(connected=False, without_data_ms=60_000, connected_ms=0), 2, False),          # that is said already
    (dict(connected=True, without_data_ms=60_000, connected_ms=1_000), 2, False),       # just connected again
    (dict(connected=True, without_data_ms=60_000, connected_ms=60_000), 1, False),      # some of them are good
    (dict(connected=True, without_data_ms=60_000, connected_ms=60_000), 2, True),
    (dict(connected=True, silent=True, without_data_ms=100, connected_ms=60_000), 2, True)])   # all of them old
def test_when_a_connection_is_mute(values, invalid, expected):
    assert is_mute(dict(dict(silent=False), **values), invalid, 2) is expected


def test_signals_window_from_the_keyboard_with_causes_search_and_csv(station, monkeypatch, tmp_path):
    device, window, _ = station
    window.start(); window.timer.stop()
    shown(station, "0 señales sin dato válido")
    device.values[NORMAL[0]] = device.values[NORMAL[1]] = Uncertain(3, "sensor en duda")
    refuse(device, *LEVEL)
    shown(station, "2 señales sin dato válido")
    assert window.signals_button.focusPolicy() & Qt.FocusPolicy.TabFocus
    window.signals_button.setFocus()
    QTest.keyClick(window.signals_button, Qt.Key.Key_Space)
    diagnosis = window.communications
    assert diagnosis.isVisible() and diagnosis.pages.currentIndex() == 0
    level, normal = rows(diagnosis.signals_table)
    assert level[:2] == ["Level", "PLC"] and level[2] and level[3:5] == ["El equipo rechaza la dirección", "no existe"]
    assert level[5] not in ("Nunca", "—") and level[6].split()[1] in ("ms", "s")       # it was good before
    assert normal[3:5] == ["El equipo lo da por incierto", "sensor en duda"]
    # The selection survives the next readings and the search.
    diagnosis.signals_table.selectRow(1)
    diagnosis.search.setText("norm")
    assert [row[0] for row in rows(diagnosis.signals_table)] == ["Normal"] and diagnosis.count.text() == "1 de 2 señales sin dato válido"
    assert [index.row() for index in diagnosis.signals_table.selectionModel().selectedRows()] == [0]
    diagnosis.search.clear()
    diagnosis.cause.setCurrentIndex(diagnosis.cause.findData("address"))
    target = tmp_path / "senales.csv"
    monkeypatch.setattr("abscada.viewer_tools.QFileDialog.getSaveFileName", lambda *a: (str(target), "CSV"))
    diagnosis.export.click()
    line, = csv.DictReader(target.open(encoding="utf-8-sig"))
    assert line["variable"] == "Level" and line["cause"] == "El equipo rechaza la dirección" and line["last_good"].endswith("+00:00")
    diagnosis.cause.setCurrentIndex(0)
    diagnosis.signals_table.horizontalHeader().setSortIndicator(0, Qt.SortOrder.DescendingOrder)
    assert [row[0] for row in rows(diagnosis.signals_table)] == ["Normal", "Level"]
    QTest.keyClick(diagnosis, Qt.Key.Key_Escape)
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert window.communications is None
    # The key works too, also from a pop-up; and it is always the same window.
    popup = window.open_popup(window.document_name)
    popup.diagnosis.activated.emit()
    first = window.communications
    window.diagnosis.activated.emit()
    assert first is not None and window.communications is first


def test_connections_page_explains_itself(station):
    device, window, tick = station
    window.start(); window.timer.stop()
    shown(station, "0 señales sin dato válido")
    window.runtime.write("Level", 4).result(5)
    pump_until(lambda: window.runtime.diagnostics()["PLC"]["period_p50_ms"] is not None)
    window.comms_button.click()
    diagnosis = window.communications
    assert diagnosis.pages.currentIndex() == 1
    row, = rows(diagnosis.connections_table)
    assert row[0] == "PLC" and row[2] == "0 de 2"
    facts = {key: label.text() for key, label in diagnosis.facts.items()}
    assert facts["signals"] == "0 de 2 sin dato válido" and facts["without"] == "No: está dando datos"
    assert facts["period"].startswith("Configurado cada") and "como mucho" in facts["period"]
    assert facts["orders"].startswith("Enviadas casi siempre") and facts["age"].startswith("hace")
    device.fail = "cable"
    pump_until(lambda: not window.runtime.diagnostics()["PLC"]["connected"])
    diagnosis.refresh()
    assert diagnosis.advice.text().startswith("No hay conexión") and diagnosis.facts["without"].text().startswith("desde hace")


def test_assessment_says_what_to_look_at():
    good = dict(connected=True, silent=False, without_data_ms=0, connected_ms=60_000, poll_ms=250, period_p95_ms=260, cycle_p95_ms=40)
    assert assessment(good, 0, 10) == (False, "Funciona con normalidad.")
    assert "Sube el periodo" in assessment(dict(good, period_p95_ms=900, cycle_p95_ms=880), 0, 10)[1]
    assert "ordenador" in assessment(dict(good, period_p95_ms=900), 0, 10)[1]
    assert "algunas" in assessment(good, 3, 10)[1]
    assert "dejado de contestar" in assessment(dict(good, silent=True, without_data_ms=6_000), 10, 10)[1]
    assert "ningún dato válido" in assessment(dict(good, without_data_ms=60_000), 10, 10)[1]
    assert assessment(dict(good, without_data_ms=300, connected_ms=300), 10, 10)[0] is False
    assert [duration(s) for s in (0.25, 12.4, 600, 9000, 200_000)] == ["250 ms", "12 s", "10 min", "2 h 30 min", "2 días 7 h"]


def test_the_state_of_the_own_opcua_server_is_seen(station, monkeypatch):
    from types import SimpleNamespace
    device, window, tick = station
    window.start(); window.timer.stop()
    window.open_communications("connections")
    diagnosis = window.communications
    assert diagnosis.server.isHidden()                # this project has none
    server = SimpleNamespace(error="", restarts=0, config=dict(port=4841))
    monkeypatch.setattr(window.runtime, "opcua", server)
    diagnosis.refresh()
    assert "funciona en el puerto 4841" in diagnosis.server.text() and "vuelto" not in diagnosis.server.text()
    server.error = "Servidor OPC UA parado; se reintenta solo: cable"
    tick(); diagnosis.refresh()
    assert diagnosis.server.text() == server.error == window.conditions_label.text() and "c0392b" in diagnosis.server.styleSheet()
    server.error, server.restarts = "", 1
    tick(); diagnosis.refresh()
    assert "1 vez" in diagnosis.server.text() and window.conditions_label.isHidden()
    monkeypatch.undo()


def test_diagnosis_speaks_the_language_of_the_station(station):
    device, window, _ = station
    window.project.manifest["languages"] = ["es", "en"]
    refuse(device, *LEVEL)
    window.start(); window.timer.stop()
    shown(station, "1 señal sin dato válido")
    window.open_communications("signals")
    window.runtime.set_language("en")
    window.next_band = 0.0; window.refresh()
    assert window.signals_button.text() == "1 signal without a valid value"
    diagnosis = window.communications
    diagnosis.poll()
    assert diagnosis.windowTitle() == "Communications diagnosis" and diagnosis.pages.tabText(1) == "Connections"
    assert diagnosis.search.placeholderText().startswith("Variable, device")
    assert rows(diagnosis.signals_table)[0][3] == "The device refuses the address"
    assert diagnosis.signals.headerData(3, Qt.Orientation.Horizontal) == "Cause"


def test_activity_in_the_windows_of_the_station_keeps_the_session(station, monkeypatch):
    _, window, _ = station
    window.start(); window.timer.stop()
    window.runtime.session = object()
    touched = []
    monkeypatch.setattr(window.runtime.security, "touch", touched.append)
    window.open_communications("signals")
    key = QEvent(QEvent.Type.KeyPress)
    window.eventFilter(window.communications.search, key)
    assert len(touched) == 1
    window.eventFilter(QApplication.instance(), key)
    assert len(touched) == 1
    window.runtime.session = None


def test_ten_thousand_signals_cost_little(tmp_path):
    """Each second the bar looks at all of them, and the window reads the ones that are wrong."""
    app = QApplication.instance() or QApplication([])
    project = plant(tmp_path, linked=True)
    model = project.variables[0]
    project.variables = [dict(model, name=f"V{i}") for i in range(10_000)]
    project.alarms["items"], project.historian = [], dict(files=[], retention_days=1)
    project.trends, project.screens["main"]["elements"] = {}, []
    runtime = Runtime(project)
    def fastest(action):
        times = []
        for _ in range(5):
            began = time.perf_counter(); action(); times.append(time.perf_counter() - began)
        return min(times)
    assert sum(map(len, runtime.invalid_names().values())) == 10_000
    assert fastest(runtime.invalid_names) < 0.02
    window = CommunicationsWindow(runtime, None)
    window.show()
    window.refresh()
    assert window.signals.rowCount() == 10_000
    assert fastest(window.refresh) < 1.0
    assert window.next_refresh - time.monotonic() > 1      # and it is not done again at once
    window.close(); app.processEvents()


def test_every_cause_has_its_text():
    assert all(cause_text(cause) != cause for cause in communications_window.CAUSES)


def test_internal_variables_marked_as_not_valid_count_too(tmp_path):
    runtime = Runtime(plant(tmp_path))
    assert runtime.invalid_names() == {}
    runtime.set_quality("Level", "bad", "marcada por un script")
    assert runtime.invalid_names() == {"": ["Level"]}
    assert runtime.reading("Level")["cause"] == "value" and runtime.reading("Level")["reason"] == "marcada por un script"


# --- a device that goes silent without closing the connection ------------------------------

@pytest.fixture
def silent(station, monkeypatch):
    """The station with values of 10 on screen, and a function that makes the device go silent."""
    device, window, tick = station
    window.project.screens["main"]["elements"] = [
        dict(id="v", kind="text", text="N", tag="Level", x=0, y=0, w=200, h=40),
        dict(id="g", kind="gauge", text="N", tag="Level", x=0, y=50, w=200, h=150)]
    window.render_scene()
    worker = window.runtime._workers["PLC"]
    window.start(); window.timer.stop()
    def refresh():
        window.next_band = 0.0
        window.refresh()
        QApplication.processEvents()   # the band takes room from the screen: laid out in every look
    pump_until(lambda: (refresh(), window.samples["Level"].quality == "good")[1])
    refresh()
    def go_silent():
        device.hold("read")
        assert device.inside["read"].wait(10)
        worker.stale_after = 0.05
        window.runtime._watch.wake.set()
        pump_until(lambda: window.runtime.reading("Level")["cause"] == "stale")
        refresh()
    def answer():
        worker.stale_after = 60
        device.go("read")
        pump_until(lambda: (refresh(), window.samples["Level"].quality == "good")[1])
        refresh()
    return device, window, go_silent, answer


def test_an_old_value_does_not_look_normal_on_the_screen(silent):
    device, window, go_silent, answer = silent
    text, gauge = window.items_shown
    def painted(item):
        return window.view.grab(window.view.mapFromScene(item.sceneBoundingRect()).boundingRect()).toImage()
    before = painted(text), painted(gauge)
    go_silent()
    assert window.samples["Level"].quality == "uncertain" and "Sin lecturas" in window.samples["Level"].error
    assert "Incierta" in text.toolTip()
    after = painted(text), painted(gauge)
    assert before[0] != after[0] and before[1] != after[1]
    # Nothing is worked out from it.
    assert "Sin lecturas" in window.runtime.value_problem("Level")
    answer()                                                         # with the same value
    assert "Incierta" not in text.toolTip() and window.runtime.value_problem("Level") == ""
    assert (painted(text), painted(gauge)) == before


def test_a_live_trend_stops_when_the_value_gets_old_and_goes_on_alone(silent):
    from abscada.viewers import TrendViewer
    device, window, go_silent, answer = silent
    config = dict(title="N", window_seconds=60, axes=[dict(id="a", title="N", side="left", auto=True, min=0, max=1, visible=True)],
                  curves=[dict(id="c", tag="Level", axis="a", color="#147d75", width=2, visible=True)])
    viewer = TrendViewer(window.project, config, window.runtime)
    viewer.show(); viewer.timer.stop()
    def draw():
        viewer.next_draw = 0.0
        viewer.poll()
        return viewer.plot.curves[0]
    try:
        assert not draw().invalid
        go_silent()
        since_old = window.runtime.sample("Level").timestamp
        curve = draw()
        assert curve.segments[-1][-1][0] == pytest.approx(since_old, abs=0.001)
        (since, until), = curve.invalid
        assert since == pytest.approx(since_old, abs=0.001) and until == pytest.approx(viewer.range[1], abs=0.01)
        viewer.cursor(until)
        assert "Incierta" in viewer.readout.text()
        assert len(draw().invalid) == 1                             # noted once, not at every look
        answer()
        curve = draw()
        assert len(curve.segments) == 2 and curve.segments[1][-1][1] == 10 and len(curve.invalid) == 1
        assert curve.segments[1][0][0] > since_old and "uncertain" in [row["quality"] for row in viewer.data["Level"]]
    finally:
        viewer.close()


def test_the_alarm_list_and_the_forcing_page_do_not_take_an_old_value_as_good(silent):
    from abscada.forcing_editor import CURRENT, NAME, STATE
    from abscada.ui import Window
    from abscada.viewers import AlarmViewer
    device, window, go_silent, answer = silent
    alarms = AlarmViewer(window.project, window.runtime)
    studio = Window(window.project)
    studio.runtime_window = window
    page = studio.forcing_page
    page.resize(900, 400); page.show(); page.rebuild()
    row = next(r for r in range(page.table.rowCount()) if page.table.item(r, NAME).text() == "Level")
    def seen():
        alarms.poll(); page.update_values()
        return alarms.quality(dict(tag="Level")), page.table.item(row, CURRENT).text(), "Sin lecturas" in page.table.item(row, STATE).text()
    try:
        assert seen() == ("good", "10", False)
        go_silent()
        assert seen() == ("uncertain", "—", True)
        answer()
        assert seen() == ("good", "10", False)
    finally:
        studio.runtime_window = None   # it belongs to the other window
        alarms.close(); studio.close()


def test_an_expired_session_releases_what_a_popup_holds(operational_project, monkeypatch):
    from abscada.security import UserStore, default_security, users_path
    app = QApplication.instance() or QApplication([])
    project = operational_project
    project.security = dict(default_security(), enabled=True)
    UserStore(users_path(project.root)).create("ana", "operar-la-planta", ["operator"], project.security, must_change=False)
    element = dict(id="hold", kind="button", x=20, y=20, w=160, h=40, text="Marcha", action="momentary", tag="Fault")
    project.screens["hold"] = dict(width=300, height=200, elements=[element])
    window = RuntimeWindow(project); window.show(); window.start(); window.timer.stop()
    try:
        runtime = window.runtime
        runtime.login("ana", "operar-la-planta")
        popup = window.open_popup("hold")
        item, = popup.items_shown
        item.pressed = True
        popup.actuate(item.element, phase="press")
        assert runtime.sample("Fault").value is True and popup.momentary and not window.momentary
        window.refresh()
        assert runtime.sample("Fault").value is True and runtime.session
        monkeypatch.setattr(runtime.security, "expired", lambda *a, **k: True)
        window.refresh()
        assert runtime.session is None
        assert runtime.sample("Fault").value is False and not popup.momentary and not item.pressed
        def released():
            return [row for row in ArchiveReader(database_path(project)).query("SELECT * FROM audit WHERE target='Fault' ORDER BY id")]
        pump_until(lambda: len(released()) >= 2)
        assert {row["actor"] for row in released() if row["actor"]} == {"ana"}      # it is still hers
    finally:
        window.close(); app.processEvents()
