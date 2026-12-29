"""Alarm and trend viewers: what the operator sees, live and from the archive."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import csv
import threading
import time
from types import SimpleNamespace
import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QFontMetricsF
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QToolButton, QWidget
from abscada import alarm_viewer, trend_viewer, viewers
from abscada.runtime import Runtime, Sample
from abscada.runtime_window import RuntimeWindow
from abscada.storage import ArchiveReader, Repository, database_path
from abscada.trend_plot import Axis, Curve, TrendPlot, reduce_points, segments, time_ticks, value_ticks
from abscada.viewers import AlarmViewer, TrendViewer
from test_operational_ui import pump_until
from test_operations import enter_alarm, operational_project  # noqa: F401

SIZES = [(400, 280), (570, 285), (720, 420)]
SCALES = [1, 1.25, 1.5]


class Clock:
    """The time of a viewer, moved by the test."""
    def __init__(self, now):
        self.now, self.monotonic_now = now, time.monotonic()

    def time(self):
        return self.now

    def monotonic(self):
        return self.monotonic_now

    def advance(self, seconds):
        self.now += seconds
        self.monotonic_now += seconds


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def runtime(operational_project):
    runtime = Runtime(operational_project)
    yield runtime
    runtime.stop()


def texts(viewer, key):
    column = viewer.model.KEYS.index(key)
    return [viewer.model.index(row, column).data() for row in range(viewer.model.rowCount())]


def shown_columns(viewer):
    header = viewer.table.horizontalHeader()
    order = [header.logicalIndex(place) for place in range(header.count())]
    return [viewer.model.KEYS[column] for column in order if not viewer.table.isColumnHidden(column)]


def choose(combo, data):
    combo.setCurrentIndex(combo.findData(data))


# --- alarms ---------------------------------------------------------------------------------

def test_the_period_ends_now_until_the_operator_sets_dates(app, operational_project, monkeypatch):
    clock = Clock(1_790_000_000.0)
    monkeypatch.setattr(alarm_viewer, "time", clock)
    repository = Repository(database_path(operational_project))
    alarm = operational_project.alarms["items"][0]
    enter_alarm(repository, alarm, 90, clock.now - 7000); repository.connection.commit()
    viewer = AlarmViewer(operational_project)
    viewer.show()
    try:
        choose(viewer.mode, "history"); choose(viewer.range, 3600)
        pump_until(lambda: viewer.future is None and viewer.queried is not None)
        assert viewer.model.rowCount() == 0 and not viewer.dates.isVisible()
        clock.advance(5000)
        enter_alarm(repository, alarm, 91, clock.now - 1); repository.connection.commit()
        pump_until(lambda: viewer.model.rowCount() == 1)      # nobody touched anything
        # Setting a date stops it there, and it shows that it did.
        viewer.end.setDateTime(viewer.end.dateTime().addSecs(-60))
        assert viewer.range.currentData() == "dates" and viewer.dates.isVisible()
        fixed = viewer.start.dateTime(), viewer.end.dateTime()
        pump_until(lambda: viewer.model.rowCount() == 0)
        clock.advance(5000)
        enter_alarm(repository, alarm, 92, clock.now - 1); repository.connection.commit()
        for _ in range(5):
            viewer.poll(); QTest.qWait(1); clock.advance(2)
        pump_until(lambda: viewer.future is None)
        assert (viewer.start.dateTime(), viewer.end.dateTime()) == fixed and viewer.model.rowCount() == 0
        choose(viewer.range, 3600)
        pump_until(lambda: viewer.model.rowCount() == 1)
        assert not viewer.dates.isVisible()
    finally:
        viewer.close(); repository.close()


def test_events_show_who_when_and_the_entry_of_their_alarm(app, operational_project):
    now = time.time()
    repository = Repository(database_path(operational_project))
    alarm = operational_project.alarms["items"][0]
    key = enter_alarm(repository, alarm, 90, now - 50, returned=now - 20)
    repository.acknowledge([key], now - 10, "Ana", "Revisado")
    enter_alarm(repository, dict(alarm, id="other", priority=1000), 90, now - 40)
    repository.connection.commit(); repository.close()
    viewer = AlarmViewer(operational_project)
    viewer.resize(1100, 500); viewer.show()
    try:
        choose(viewer.mode, "events")
        pump_until(lambda: viewer.model.rowCount() == 4)
        assert shown_columns(viewer)[:2] == ["event_at", "state"]
        assert {"actor", "comment", "entered_at"} <= set(shown_columns(viewer))
        title = viewer.model.headerData
        assert title(viewer.model.KEYS.index("event_at"), Qt.Orientation.Horizontal) == "Hora del evento"
        assert title(viewer.model.KEYS.index("entered_at"), Qt.Orientation.Horizontal) == "Entrada de la alarma"
        # By their own time, not by priority nor by the entry of the alarm.
        assert texts(viewer, "state") == ["Reconocimiento", "Salida", "Entrada", "Entrada"]
        assert texts(viewer, "event_at") == [alarm_viewer.stamp(now - ago) for ago in (10, 20, 40, 50)]
        assert texts(viewer, "entered_at") == [alarm_viewer.stamp(now - ago) for ago in (50, 50, 40, 50)]
        assert texts(viewer, "actor") == ["Ana", "—", "—", "—"] and texts(viewer, "comment")[0] == "Revisado"
        choose(viewer.mode, "history")
        pump_until(lambda: viewer.model.rowCount() == 2)
        assert "event_at" not in shown_columns(viewer) and "comment" not in shown_columns(viewer)
        assert texts(viewer, "entered_at") == [alarm_viewer.stamp(now - 40), alarm_viewer.stamp(now - 50)]
    finally:
        viewer.close()


def test_live_alarms_acknowledgement_and_what_it_leaves(app, runtime):
    runtime.start()
    viewer = AlarmViewer(runtime.project, runtime, runtime.project.alarm_views["process"])
    events = AlarmViewer(runtime.project, runtime, dict(runtime.project.alarm_views["process"], mode="events"))
    for each in (viewer, events):
        each.resize(1000, 450); each.show()
    try:
        assert not viewer.ack.isEnabled() and not viewer.ack_visible.isEnabled()      # nothing to acknowledge
        runtime.write("Level", 90)
        pump_until(lambda: viewer.model.rowCount() == 1 and events.model.rowCount() == 1)
        assert texts(viewer, "state") == ["● Activa · pendiente ACK"] and texts(events, "state") == ["Entrada"]
        assert viewer.ack_visible.text() == "Reconocer todas (1)" and viewer.ack_visible.isEnabled()
        assert viewer.ack.text() == "Reconocer selección (0)" and not viewer.ack.isEnabled()
        viewer.table.selectRow(0)
        assert viewer.ack.text() == "Reconocer selección (1)" and viewer.ack.isEnabled()
        viewer.actor.setText("Ana"); viewer.comment.setText("Voy a mirarlo")
        QTest.mouseClick(viewer.ack, Qt.MouseButton.LeftButton)
        pump_until(lambda: texts(viewer, "state") == ["✓ Activa · reconocida"])
        assert viewer.comment.text() == "" and viewer.actor.text() == "Ana"
        assert "Alarmas reconocidas: 1" == viewer.result.text()
        assert not viewer.ack.isEnabled() and not viewer.ack_visible.isEnabled()
        pump_until(lambda: events.model.rowCount() == 2)
        assert texts(events, "state")[0] == "Reconocimiento" and texts(events, "comment")[0] == "Voy a mirarlo"
        runtime.write("Level", 0)
        pump_until(lambda: viewer.model.rowCount() == 0 and events.model.rowCount() == 3)
        assert texts(events, "state")[0] == "Salida"
    finally:
        viewer.close(); events.close()


def test_a_failed_acknowledgement_keeps_the_comment(app, runtime, monkeypatch):
    runtime.start()
    viewer = AlarmViewer(runtime.project, runtime, runtime.project.alarm_views["process"])
    viewer.show()
    def refuse(*args):
        raise RuntimeError("archivo ocupado")
    monkeypatch.setattr(runtime.operations, "acknowledge", refuse)
    try:
        runtime.write("Level", 90)
        pump_until(lambda: viewer.model.rowCount() == 1)
        viewer.comment.setText("Causa"); viewer.ack_visible.click()
        pump_until(lambda: viewer.ack_future is None)
        assert viewer.result.text() == "archivo ocupado" and viewer.comment.text() == "Causa"
        assert viewer.ack_visible.isEnabled()
    finally:
        viewer.close()


def test_more_than_two_thousand_rows_say_so(app, operational_project):
    repository = Repository(database_path(operational_project))
    alarm, now = operational_project.alarms["items"][0], time.time()
    for number in range(2000):
        enter_alarm(repository, alarm, 90, now - 3000 + number)
    repository.connection.commit()
    viewer = AlarmViewer(operational_project)
    viewer.show()
    try:
        choose(viewer.mode, "history")
        pump_until(lambda: viewer.model.rowCount() == 2000)
        assert not viewer.warning.isVisible()
        enter_alarm(repository, alarm, 90, now - 1); repository.connection.commit()
        pump_until(lambda: viewer.warning.isVisible())
        assert viewer.model.rowCount() == 2000 and "2000" in viewer.warning.text()
        assert texts(viewer, "entered_at")[0] == alarm_viewer.stamp(now - 1)      # the newest is there
    finally:
        viewer.close(); repository.close()


def test_the_alarm_csv_is_the_table(app, operational_project, monkeypatch, tmp_path):
    repository = Repository(database_path(operational_project))
    alarm, now = operational_project.alarms["items"][0], time.time()
    for priority, message in ((300, "Bomba"), (900, "Nivel uno"), (500, "Nivel dos")):
        enter_alarm(repository, dict(alarm, id=f"a{priority}", priority=priority, message=message), 90, now - priority)
    repository.connection.commit(); repository.close()
    viewer = AlarmViewer(operational_project)
    viewer.show()
    target = tmp_path / "alarmas.csv"
    monkeypatch.setattr("abscada.viewer_tools.QFileDialog.getSaveFileName", lambda *a: (str(target), "CSV"))
    try:
        pump_until(lambda: viewer.model.rowCount() == 3)
        viewer.search.setText("nivel")
        viewer.table.sortByColumn(viewer.model.KEYS.index("priority"), Qt.SortOrder.AscendingOrder)
        viewer.export_csv()
        rows = list(csv.DictReader(target.open(encoding="utf-8-sig")))
        assert [row["message"] for row in rows] == texts(viewer, "message") == ["Nivel dos", "Nivel uno"]
        assert [row["category"] for row in rows] == ["Proceso", "Proceso"]
        assert rows[0]["state"] == "Activa · pendiente ACK" and rows[0]["entered_at"].endswith("+00:00")
    finally:
        viewer.close()


# --- live trends ----------------------------------------------------------------------------

def test_a_live_trend_draws_what_happened_between_two_refreshes(app, runtime):
    viewer = TrendViewer(runtime.project, runtime.project.trends["process"], runtime)
    viewer.resize(720, 420); viewer.show(); viewer.timer.stop()
    try:
        runtime.store.set_many([("Fault", True, "good", "")])       # a pulse, all before the next look
        runtime.store.set_many([("Fault", False, "good", "")])
        runtime.store.set_many([("Level", 10.0, "good", "")])
        runtime.store.set_many([("Level", 99.0, "bad", "fallo")])   # and a failure of quality
        runtime.store.set_many([("Level", 20.0, "good", "")])
        time.sleep(0.05)       # the clock of Windows moves every 16 ms, and the last value lasts until now
        viewer.poll()
        level, fault = viewer.plot.curves
        assert [value for part in fault.segments for _, value in part] == [0, 0, 1, 1, 0, 0]
        assert len(level.segments) == 2 and len(level.invalid) == 1
        assert 99 not in [value for part in level.segments for _, value in part]
        assert "Tramos sin dato válido: 1" in viewer.readout.text()
        assert all(drawn["invalid"] for drawn in viewer.plot.place()["curves"][:1])
    finally:
        viewer.close()


def test_lost_changes_leave_a_visible_hole_in_the_plot_and_the_csv(app, runtime, monkeypatch, tmp_path):
    subscribe = runtime.subscribe
    monkeypatch.setattr(runtime, "subscribe", lambda names: subscribe(names, capacity=5))
    viewer = TrendViewer(runtime.project, runtime.project.trends["process"], runtime)
    viewer.resize(720, 420); viewer.show(); viewer.timer.stop()
    target = tmp_path / "trend.csv"
    monkeypatch.setattr("abscada.viewer_tools.QFileDialog.getSaveFileName", lambda *a: (str(target), "CSV"))
    try:
        for value in range(1, 21):
            runtime.write("Level", value)
        viewer.poll()
        level = viewer.plot.curves[0]
        assert viewer.lost == 17 and len(level.lost) == 1 and len(level.segments) == 2
        assert level.segments[1][0][1] == 20            # and it ends with the real value
        assert "Cambios perdidos: 17" in viewer.readout.text()
        assert viewer.plot.place()["curves"][0]["lost"][0][1] >= 4      # pixels: seen however short it was
        viewer.curve_visible["fault"].setChecked(False)
        viewer.export_csv()
        pump_until(lambda: viewer.export_future.done())
        rows = list(csv.DictReader(target.open(encoding="utf-8-sig")))
        assert [float(row["value"]) for row in rows] == [0, 1, 2, 3, 20] and {row["tag"] for row in rows} == {"Level"}
        assert [row["changes_lost_before"] for row in rows] == ["", "", "", "", "yes"]
    finally:
        viewer.close()


def live_window(project):
    """A station with a trend and alarms in its screen, in a container and in a pop-up."""
    project.screens["other"] = dict(width=600, height=400, elements=[])
    project.screens["trends"] = dict(width=600, height=600, elements=[
        dict(id="t", kind="trend", view="process", x=0, y=0, w=570, h=285),
        dict(id="a", kind="alarm_view", view="process", x=0, y=300, w=570, h=285)])
    project.screens["layout"] = dict(width=600, height=400, elements=[
        dict(id="c", kind="screen_container", screen="trends", x=0, y=0, w=600, h=400)])
    project.manifest["startup_screen"] = "trends"
    window = RuntimeWindow(project)
    window.show(); window.start()
    return window


def settle():
    # Deferred deletions, which processEvents alone does not carry out here.
    QApplication.processEvents()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def test_a_trend_that_is_no_longer_shown_leaves_nothing_behind(app, operational_project):
    window = live_window(operational_project)
    try:
        def following():
            settle()
            return sum(getattr(watcher, "__func__", None) is SUBSCRIPTION for each in window.runtime.store._watchers.values() for watcher in each)
        from abscada.tag_store import Subscription
        SUBSCRIPTION = Subscription._changed
        assert following() == 2                  # its two variables
        window.select_screen("other")
        assert following() == 0
        window.select_screen("layout")
        assert following() == 2
        window.containers["c"].select_screen("other")
        assert following() == 0
        popup = window.open_popup("trends")
        assert following() == 2
        popup.close()
        assert following() == 0
    finally:
        window.close()
    settle()


def test_closed_viewers_never_ask_again(app, operational_project, monkeypatch):
    window = live_window(operational_project)
    found = [item.proxy.widget() for item in window.items_shown]
    assert [type(viewer) for viewer in found] == [TrendViewer, AlarmViewer]
    window.close()
    assert all(viewer.closed and not viewer.timer.isActive() for viewer in found)
    assert found[0].feed not in [None] and not window.runtime.store._watchers
    asked = []
    monkeypatch.setattr(viewers.READERS, "submit", lambda *a: asked.append(a))
    alone = [AlarmViewer(operational_project), TrendViewer(operational_project, operational_project.trends["process"])]
    for viewer in alone:
        viewer.show(); viewer.close()
        viewer.reload(); viewer.poll()
        assert not viewer.timer.isActive()
    assert not asked


# --- drawing --------------------------------------------------------------------------------

def test_only_good_values_give_extremes_and_points(app, operational_project):
    repository = Repository(database_path(operational_project))
    now = time.time()
    rows = [(10, "good"), (30, "good"), (9999, "bad"), (-9999, "uncertain"), (20, "good")]
    for number, (value, quality) in enumerate(rows):
        repository.sample("Level", Sample(value, quality, now - 40 + number), now - 40 + number)
    repository.connection.commit(); repository.close()
    config = dict(operational_project.trends["process"])
    config["axes"] = [dict(axis, auto=True) for axis in config["axes"]]
    viewer = TrendViewer(operational_project, config)
    viewer.resize(720, 420); viewer.show()
    try:
        pump_until(lambda: viewer.plot.curves and viewer.plot.curves[0].segments)
        level = viewer.plot.curves[0]
        assert [[value for _, value in part] for part in level.segments] == [[10, 30], [20]]
        axis = viewer.axes["level"]
        assert 5 < axis.low < 10 and 30 < axis.high < 35
        drawn = viewer.plot.place()["curves"][0]
        assert len(drawn["invalid"]) == 1 and drawn["dots"]        # the lone reading is a dot
        # And it can be seen: the marks have the colour of the curve at the foot of the plot.
        image, area = viewer.plot.grab().toImage(), viewer.plot.place()["area"]
        x, width = drawn["invalid"][0]
        foot = {image.pixelColor(x + i, int(area.bottom()) - 4).name() for i in range(width)}
        assert "#147d75" in foot and "#ffffff" in foot
    finally:
        viewer.close()


def test_segments_and_reduction_keep_what_matters():
    rows = [dict(recorded_at=at, numeric=value, quality=quality) for at, value, quality in
            [(0, 1.0, "good"), (10, 5.0, "good"), (20, None, "bad"), (30, 2.0, "good")]]
    good, invalid, lost = segments(rows, stepped=True, start=5, until=40)
    assert good == [[(5, 1.0), (10, 1.0), (10, 5.0), (20, 5.0)], [(30, 2.0), (40, 2.0)]]
    assert invalid == [(20, 30)] and lost == []
    rows[3]["lost"] = True
    assert segments(rows, stepped=True, until=40)[2] == [(20, 30)]
    points = [(i, 0.0) for i in range(10_000)]
    points[1234], points[1235] = (1234, 7.0), (1235, -7.0)
    kept = reduce_points(points, 0, 100, 100)
    assert len(kept) <= 400 and kept == sorted(kept, key=lambda point: point[0])
    assert {(1234, 7.0), (1235, -7.0), points[0], points[-1]} <= set(kept)


@pytest.mark.parametrize("low,high", [(0, 100), (-0.0004, 0.0003), (1e6, 1e6 + 3), (-1e12, 4e12), (3, 3.02)])
def test_axis_figures_are_round_apart_and_tell_values_apart(low, high):
    ticks = value_ticks(low, high, 200, 20)
    assert 2 <= len(ticks) <= 11 and all(low - 1e-9 <= value <= high + 1e-9 for value, _ in ticks)
    assert len({text for _, text in ticks}) == len(ticks)
    for (value, text) in ticks:
        assert float(text) == pytest.approx(value, abs=(high - low) / 100)


def test_time_labels_never_touch():
    for span in (0.05, 2, 45, 600, 7200, 86400, 9 * 86400, 400 * 86400):
        start = 1_790_000_000.0
        ticks = time_ticks(start, start + span, 300, lambda text: 7 * len(text))
        assert ticks
        for (a, text), (b, _) in zip(ticks, ticks[1:]):
            assert (b - a) / span * 300 >= 7 * len(text)


def trend_config():
    return dict(title="Proceso", window_seconds=600,
        axes=[dict(id="p", title="Potencia activa (kW)", side="left", auto=False, min=-12000, max=12000, visible=True),
              dict(id="q", title="Caudal (m³/h)", side="right", auto=False, min=0, max=0.5, visible=True)],
        curves=[dict(id=f"c{i}", tag="Level", title=f"Grupo {i} · temperatura", axis="pq"[i % 2], color="#147d75", width=2, visible=True) for i in range(6)])


@pytest.mark.parametrize("width,height", SIZES)
@pytest.mark.parametrize("scale", SCALES)
@pytest.mark.parametrize("bigger", [0, 4])
def test_every_axis_figure_is_whole_at_any_size(app, operational_project, width, height, scale, bigger):
    operational_project.trends["busy"] = trend_config()
    viewer = TrendViewer(operational_project, operational_project.trends["busy"], example="es")
    if bigger:      # a station with large letters
        viewer.setStyleSheet(viewer.styleSheet() + f"QWidget {{ font-size: {12 + bigger}px; }}")
    viewer.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    viewer.setMinimumSize(0, 0); viewer.resize(width, height); viewer.show(); viewer.layout().activate()
    try:
        plot, placed = viewer.plot, viewer.plot.place()
        metrics, whole = QFontMetricsF(plot.font()), plot.rect()
        assert plot.width() == width - 10 and viewer.rect().contains(viewer.readout.geometry())
        for axis in ("p", "q"):
            boxes = [box for owner, _, box, _ in placed["labels"] if owner.id == axis]
            assert len(boxes) >= 3
            assert all(whole.contains(box.toRect()) for box in boxes)
            assert all(below.bottom() - below.height() >= above.top() for below, above in zip(boxes, boxes[1:]))
        for _, _, box, text in placed["labels"]:
            assert box.width() >= metrics.horizontalAdvance(text) and box.height() >= metrics.height()
            assert not box.intersects(placed["area"])
        times = [box for _, box, _ in placed["times"]]
        assert len(times) >= 2 and all(whole.contains(box.toRect()) for box in times)
        assert all(a.right() < b.left() for a, b in zip(times, times[1:]))
        assert placed["area"].height() >= 80 and placed["area"].width() >= width * 0.5
        # The same in pixels, at the density of the screen: every label is drawn from its first
        # figure to its last one, and nothing sticks out of its place.
        image = viewers.picture(operational_project, dict(kind="trend", view="busy"), width, height, scale, "es").toImage()
        assert (image.width(), image.height()) == (round(width * scale), round(height * scale))
        if not bigger:
            origin = plot.mapTo(viewer, plot.rect().topLeft())
            for _, _, box, text in placed["labels"]:
                box = box.adjusted(box.width() - metrics.horizontalAdvance(text), 0, 0, 0).translated(QPointF(origin))
                left, top, right, bottom = (round(v * scale) for v in (box.left(), box.top(), box.right(), box.bottom()))
                # Against the paper: a thin stroke, such as a minus sign, is drawn pale between two pixels.
                paper = max(image.pixelColor(x, y).lightness() for x in range(left, right + 1) for y in range(top, bottom))
                ink = [(x, y) for x in range(left, right + 1) for y in range(top, bottom) if image.pixelColor(x, y).lightness() < paper - 40]
                first, last = min(x for x, _ in ink), max(x for x, _ in ink)
                assert first <= left + 4 * scale and last >= right - 4 * scale, text
    finally:
        viewer.close()


def controls(viewer):
    return [(type(child).__name__, child.geometry().getRect(), child.isVisibleTo(viewer), child.text() if isinstance(child, (QPushButton, QToolButton)) else "")
            for child in viewer.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)]


@pytest.mark.parametrize("kind", ["trend", "alarm_view"])
@pytest.mark.parametrize("width,height", SIZES)
def test_studio_draws_the_controls_of_operation(app, runtime, kind, width, height):
    element = dict(kind=kind, view="process")
    shown = []
    for viewer in (viewers.create(runtime.project, element, runtime), viewers.create(runtime.project, element, example="es")):
        viewer.setMinimumSize(0, 0); viewer.resize(width, height); viewer.show(); viewer.layout().activate()
        if kind == "alarm_view":
            for button in (viewer.ack, viewer.ack_visible):
                button.setText("")          # how many there are is not the same in the example
                viewer.layout().activate()
        shown.append([each for each in controls(viewer) if each[0] != "QLabel"])
        viewer.close()
    assert shown[0] == shown[1]


def test_the_picture_of_a_viewer_follows_its_configuration(app, operational_project):
    element = dict(kind="trend", view="process")
    def picture(language="es"):
        return viewers.picture(operational_project, element, 400, 280, 1, language)
    first = picture()
    assert picture() is first
    operational_project.trends["process"]["title"] = "Otro título"
    assert picture() is not first and picture().toImage() != first.toImage()
    assert viewers.picture(operational_project, dict(element, view="none"), 400, 280, 1, "es") is None


def test_studio_and_visual_test_paint_the_picture(app, operational_project):
    from abscada.graphics import draw_element
    from PySide6.QtGui import QImage, QPainter, QFont
    element = dict(id="t", kind="trend", view="process", x=0, y=0, w=400, h=280)
    images = []
    for design in (True, False):
        host = SimpleNamespace(project=operational_project, design_mode=design, preview_mode=not design, samples={}, font=QFont)
        image = QImage(400, 280, QImage.Format.Format_RGB32); image.fill(Qt.GlobalColor.red)
        painter = QPainter(image); draw_element(painter, element, host); painter.end()
        images.append(image)
    expected = viewers.picture(operational_project, element, 400, 280, 1, "es").toImage().convertToFormat(QImage.Format.Format_RGB32)
    assert images[0] == images[1] == expected


# --- painting -------------------------------------------------------------------------------

def test_painting_does_not_wait_for_busy_threads(app, operational_project):
    """Creating a Qt value lets another thread take the interpreter, and coming back costs a turn
    of all the busy ones: a hundred gauges took eleven seconds instead of forty milliseconds."""
    operational_project.screens["main"]["elements"] = [
        dict(id=f"g{i}", kind="gauge", tag="Level", x=i % 10 * 100, y=i // 10 * 60, w=98, h=58, text="N") for i in range(100)]
    window = RuntimeWindow(operational_project)
    window.resize(1000, 700); window.show(); app.processEvents()
    done = threading.Event()
    def busy():
        while not done.is_set():
            sum(range(2000))
    threads = [threading.Thread(target=busy, daemon=True) for _ in range(2)]
    window.view.viewport().repaint()
    for thread in threads:
        thread.start()
    try:
        times = []
        for value in range(5):
            window.runtime.write("Level", value)
            began = time.perf_counter()
            window.refresh(); window.view.viewport().repaint()
            times.append(time.perf_counter() - began)
        assert min(times) < 1.5, times
    finally:
        done.set()
        for thread in threads:
            thread.join()
        window.close()


@pytest.mark.parametrize("kind", ["text", "gauge", "lamp", "bar", "rectangle"])
def test_painting_again_creates_no_qt_values(app, operational_project, monkeypatch, kind):
    """The cause of the wait, counted: each value created is a chance of losing the interpreter."""
    from abscada import gauges, graphics, paint_objects, vector_graphics
    operational_project.screens["main"]["elements"] = [
        dict(id=f"e{i}", kind=kind, tag="Fault" if kind == "lamp" else "Level", x=i % 10 * 100, y=i // 10 * 60, w=98, h=58, text="N") for i in range(20)]
    window = RuntimeWindow(operational_project)
    window.resize(1000, 700); window.show(); app.processEvents()
    created = []
    def counting(cls):
        return lambda *args: created.append(cls.__name__) or cls(*args)
    try:
        for value in (1.0, 2.0):            # the second time everything has been seen before
            window.runtime.write("Level", value); window.runtime.write("Fault", value == 1); window.refresh(); window.view.viewport().repaint()
        window.runtime.write("Level", 1.0); window.refresh()
        for module in (gauges, graphics, paint_objects, vector_graphics):
            for name in ("QColor", "QPen", "QBrush", "QFont", "QPointF", "QRectF"):
                if hasattr(module, name):
                    monkeypatch.setattr(module, name, counting(getattr(module, name)))
        window.view.viewport().repaint()
        assert len(created) <= 20, created[:20]      # at most one for each element
    finally:
        monkeypatch.undo()
        window.close()


def test_the_windows_share_the_values_and_a_minimized_one_catches_up(app, operational_project):
    operational_project.screens["main"]["elements"] = [dict(id="v", kind="text", text="N", tag="Level", x=0, y=0, w=100, h=40)]
    window = RuntimeWindow(operational_project); window.show(); window.start(); window.timer.stop()
    try:
        popup = window.open_popup("main")
        assert popup.samples is window.samples
        refreshed = []
        popup.items_shown[0].refresh_state = lambda: refreshed.append(popup.samples["Level"].value)
        window.runtime.write("Level", 5); window.refresh(); window.refresh()
        assert refreshed == [5]                  # once: nothing else changed
        popup.showMinimized()
        window.runtime.write("Level", 6); window.refresh()
        assert refreshed == [5]
        popup.showNormal(); window.refresh()
        assert refreshed == [5, 6]
    finally:
        window.close()
