"""Analog indicator (gauge): geometry, validation, faceplate use and rendering."""
import os

import pytest
from abscada import gauges
from abscada.project import Project


def make_project(tmp_path, element, faceplate=False):
    variables = [dict(name="P", type="float", initial=42.0, writable=False),
                 dict(name="Txt", type="string", initial="", writable=False)]
    project = Project(tmp_path / "g", dict(schema_version=1, name="G", startup_screen="main"), {}, variables, [], {}, {})
    if faceplate:
        project.faceplates["fp"] = dict(width=200, height=200, parameters={"v": "float"}, elements=[dict(element, tag="$v")])
        element = dict(id="inst", kind="faceplate", x=0, y=0, w=200, h=200, template="fp", bindings={"v": "P"})
    project.screens["main"] = dict(width=400, height=400, elements=[element])
    return project


def gauge(**extra):
    return dict(dict(id="g", kind="gauge", x=10, y=10, w=200, h=200, tag="P", min=0, max=100), **extra)


def test_nice_ticks():
    assert gauges.ticks(0, 100) == ([0, 20, 40, 60, 80, 100], 20)
    assert gauges.ticks(0, 800)[1] == 200
    assert gauges.ticks(-20, 20)[0] == [-20, -10, 0, 10, 20]
    assert gauges.nice_step(1) == 0.2


def test_angles_and_fraction():
    assert gauges.angle("dial", 0) == 210 and gauges.angle("dial", 1) == -30
    assert gauges.angle("semi", 0) == 180 and gauges.angle("semi", 1) == 0
    assert gauges.fraction(150, 0, 100) == 1 and gauges.fraction(None, 0, 100) == 0


@pytest.mark.parametrize("extra, message", [
    (dict(gauge_style="speedometer"), "Estilo"),
    (dict(min=10, max=10), "máximo"),
    (dict(warning=80, alarm=70), "alarma"),
    (dict(warning="80"), "número"),
    (dict(decimals=12), "decimals"),
])
def test_invalid_gauges_are_rejected(tmp_path, extra, message):
    with pytest.raises(ValueError, match=message):
        make_project(tmp_path, gauge(**extra)).validate()


def test_gauge_needs_a_numeric_tag(tmp_path):
    with pytest.raises(ValueError, match="numérica"):
        make_project(tmp_path, gauge(tag="Txt")).validate()


def linked(tmp_path, element=None, **alarm):
    project = make_project(tmp_path, element or gauge(limits=dict(warning="aviso", alarm="alto")))
    base = dict(tag="P", category="c", message="Alta", condition="high")
    project.alarms = dict(categories=[dict(id="c", name="C")], items=[dict(base, id="aviso", threshold=70), dict(base, id="alto", **{"threshold": 85, **alarm})])
    return project


def test_bands_follow_the_threshold_of_the_alarms(tmp_path):
    project = linked(tmp_path)
    project.validate(); project.save()
    project = Project.load(project.root)
    element = project.screens["main"]["elements"][0]
    assert gauges.with_limits(element, project)["alarm"] == 85
    project.alarms["items"][1]["threshold"] = 90
    shown = gauges.with_limits(element, project)
    assert (shown["warning"], shown["alarm"]) == (70, 90) and "alarm" not in element
    independent = gauge(warning=1, alarm=2)
    assert gauges.with_limits(independent, project) is independent


@pytest.mark.parametrize("element, alarm, message", [
    (None, dict(threshold=60), "umbral de alarma"),
    (None, dict(condition="low"), "variable del indicador"),
    (gauge(limits=dict(alarm="otra")), {}, "«otra», que no existe"),
    (gauge(limits=dict(alarm="alto"), alarm=3), {}, "no las dos"),
    (gauge(limits=dict(low="alto")), {}, "limits"),
    (gauge(limits="alto"), {}, "limits"),
])
def test_a_wrong_link_to_an_alarm_is_rejected(tmp_path, element, alarm, message):
    with pytest.raises(ValueError, match=message):
        linked(tmp_path, element, **alarm).validate()


def test_an_object_cannot_be_linked_to_an_alarm(tmp_path):
    with pytest.raises(ValueError, match="objeto de librería"):
        make_project(tmp_path, gauge(limits=dict(alarm="alto")), faceplate=True).validate()


@pytest.mark.parametrize("style", sorted(gauges.STYLES))
def test_valid_gauge_round_trips_and_works_in_faceplates(tmp_path, style):
    element = gauge(gauge_style=style, unit="bar", decimals=1, text="Presión", warning=70, alarm=85,
                    dynamics=dict(states=[dict(when=dict(tag="P", op="gt", value=90.0), style=dict(color="#ff0000"))]))
    project = make_project(tmp_path, element)
    project.validate()
    project.save()
    assert Project.load(project.root).screens["main"]["elements"][0]["gauge_style"] == style
    make_project(tmp_path / "fp", gauge(gauge_style=style), faceplate=True).validate()


def test_gauges_render_in_runtime(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from abscada.runtime_window import RuntimeWindow
    app = QApplication.instance() or QApplication([])
    project = make_project(tmp_path, gauge())
    for i, style in enumerate(sorted(gauges.STYLES)):
        project.screens["main"]["elements"].append(gauge(id=f"s{i}", x=10 + i * 120, gauge_style=style, warning=60, alarm=80))
    project.validate()
    project.save()
    window = RuntimeWindow(Project.load(project.root))
    window.resize(500, 450)
    window.show()
    app.processEvents()
    image = window.grab().toImage()
    window.close()
    assert not image.isNull() and image.width() > 0


def test_a_limit_is_linked_to_an_alarm_and_released_in_the_panel(tmp_path):
    from PySide6.QtWidgets import QApplication
    from abscada.ui import Window
    app = QApplication.instance() or QApplication([])
    window = Window(linked(tmp_path, gauge(warning=10, alarm=20)))
    window.show(); window.navigate("screens"); window.render_scene(["g"]); app.processEvents()
    panel = window.inspector.element
    element = lambda: window.document()["elements"][0]
    def choose(name, value):
        combo = panel[name]; combo.setCurrentIndex(combo.findData(value)); combo.activated.emit(combo.currentIndex()); app.processEvents()
    choose("alarm_from", "alto")
    assert element()["limits"] == dict(alarm="alto") and "alarm" not in element() and element()["warning"] == 10
    assert not panel["alarm"].isVisible() and panel["warning"].isVisible()
    choose("alarm_from", "")
    assert "limits" not in element() and element()["alarm"] == 85 and panel["alarm"].text() == "85"
    window.dirty = False; window.close()


@pytest.mark.parametrize("style", sorted(gauges.STYLES))
def test_a_linked_band_is_drawn_again_when_the_threshold_changes(tmp_path, style):
    """The face is recorded once: another threshold needs another face, in Studio and in Runtime."""
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtWidgets import QApplication
    from abscada.ui import Window
    app = QApplication.instance() or QApplication([])
    project = linked(tmp_path, gauge(gauge_style=style, limits=dict(alarm="alto"))); project.save()
    window = Window(Project.load(project.root))
    window.show(); window.navigate("screens"); app.processEvents()
    class Paints(QObject):
        count = 0
        def eventFilter(self, watched, event):
            self.count += event.type() == QEvent.Type.Paint
            return False
    paints = Paints(); window.view.viewport().installEventFilter(paints)
    picture = lambda view: view.grab().toImage()
    before = picture(window.view)
    window.mutate(lambda: window.project.alarms["items"][1].update(threshold=30)); app.processEvents()
    assert picture(window.view) != before
    paints.count = 0
    window.undo(); app.processEvents()
    assert paints.count                      # without leaving the drawing
    assert picture(window.view) == before
    window.save_project()
    def in_operation():
        window.start_runtime(); app.processEvents()
        image = picture(window.runtime_window.view)
        window.stop_runtime(); app.processEvents()
        return image
    before = in_operation()
    window.mutate(lambda: window.project.alarms["items"][1].update(threshold=30)); window.save_project()
    assert in_operation() != before
    window.dirty = False; window.close()
