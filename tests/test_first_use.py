"""What somebody who opens Studio for the first time sees, and room for the canvas."""
import os
import shutil
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
import shiboken6
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QStyle

from abscada.geometry import MAX_COORDINATE, minimum_size
from abscada.project import Project
from abscada.project_settings import scale_screens
from abscada.start_dialog import StartDialog
from abscada.ui import Window

ROOT = Path(__file__).parents[1]


@pytest.fixture
def new_project(tmp_path):
    project = Project(tmp_path / "n", dict(schema_version=1, name="Depuradora_de_aguas_residuales_de_San_Bartolome_2026", startup_screen="main",
                                           languages=["es"], default_language="es"),
                      {}, [], [], {"main": dict(width=1280, height=720, elements=[])}, {}, manifest_file="n.abscada")
    project.save()
    return project


@pytest.fixture
def studio(new_project):
    app = QApplication.instance() or QApplication([])
    window = Window(new_project)
    window.show(); app.processEvents()
    yield window
    if not shiboken6.isValid(window):
        return
    window.stop_runtime(); window.drafts.discard(); window.dirty = False
    window.close(); app.processEvents()


@pytest.fixture(autouse=True)
def own_settings():
    QSettings("abSCADA", "Studio").clear()
    yield
    QSettings("abSCADA", "Studio").clear()


def test_descriptions_of_the_examples_are_not_cut():
    QApplication.instance() or QApplication([])
    dialog = StartDialog(); dialog.show(); QApplication.processEvents()
    examples = dialog.examples
    margin = 2 * (examples.style().pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin) + 1)   # what Qt leaves beside the text
    assert examples.count() and not examples.horizontalScrollBar().isVisible()
    for row in range(examples.count()):
        item = examples.item(row); rect = examples.visualItemRect(item)
        needed = examples.fontMetrics().boundingRect(0, 0, examples.viewport().width() - margin, 1000,
                                                     Qt.TextFlag.TextWordWrap, item.text()).height()
        assert rect.width() <= examples.viewport().width() and rect.height() >= needed
    dialog.close()


def test_first_steps_guide_an_empty_project_until_done(studio):
    steps = studio.first_steps
    assert steps.isVisible() and all(button.isEnabled() for _, button in steps.rows)
    steps.rows[1][1].click()
    assert studio.active_section == "variables" and QApplication.focusWidget() is studio.new_variable_field
    QTest.keyClicks(studio.new_variable_field, "Nivel"); QTest.keyClick(studio.new_variable_field, Qt.Key.Key_Return)
    studio.navigate("screens")
    steps.rows[2][1].click()
    assert [button.isEnabled() for _, button in steps.rows] == [True, False, False, True, True]      # the last one is optional
    steps.rows[3][1].click()
    assert studio.runtime and not steps.rows[3][1].isEnabled() and steps.isVisible()
    studio.mutate(lambda: studio.project.connections.append(dict(id="PLC", protocol="s7", host="127.0.0.1")))
    assert not steps.isVisible()


def test_projects_with_content_have_no_guide(studio, tmp_path):
    shutil.copytree(ROOT / "examples/hydro", tmp_path / "h", ignore=shutil.ignore_patterns("runtime"))
    studio.open_project(str(Project.load(tmp_path / "h").manifest_path))
    assert not studio.first_steps.isVisible()


def test_project_name_and_new_screen_are_in_sight(studio, monkeypatch):
    label = studio.project_label
    assert label.toolTip() == studio.project.manifest["name"]
    assert label.sizeHint().width() <= 232 or label.heightForWidth(label.width()) <= label.height()
    assert label.text().replace("\u200b", "") == label.toolTip()
    asked = []
    monkeypatch.setattr(studio, "new_document", lambda faceplate, folder="": asked.append(faceplate))
    assert studio.add_screen_button.isVisible()
    studio.add_screen_button.click()
    assert asked == [False]


def test_side_panels_fold_to_widen_the_canvas_and_are_remembered(studio, new_project):
    width = studio.view.width()
    studio.wide_action.trigger(); QApplication.processEvents()
    assert studio.wide_action.isChecked() and not studio.resources_panel.isVisible() and not studio.inspector.isVisible()
    assert studio.view.width() > width + 400
    studio.add_element("text")                       # selecting does not bring the panel back
    assert not studio.inspector.isVisible()
    studio.navigate("variables"); studio.navigate("screens")
    assert not studio.resources_panel.isVisible()
    studio.inspector_action.trigger()
    assert studio.inspector.isVisible() and not studio.resources_panel.isVisible() and not studio.wide_action.isChecked()
    studio.dirty = False; studio.close()
    again = Window(new_project); again.show(); QApplication.processEvents()
    assert again.inspector.isVisible() and not again.resources_panel.isVisible()
    again.dirty = False; again.close()


def test_a_panel_with_text_that_cannot_be_used_does_not_fold(studio, monkeypatch):
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    studio.add_element("text")
    field = studio.inspector.element["color"].input
    field.setFocus(); field.selectAll(); QTest.keyClicks(field, "nada")
    studio.wide_action.trigger()
    assert studio.inspector.isVisible() and not studio.wide_action.isChecked()


# --- one source for the size limits ---------------------------------------------------------------------

def test_inspector_insertion_handles_and_validation_agree_on_the_size(studio):
    studio.add_element("trend")
    element = studio.scene.selectedItems()[0].element
    least = minimum_size("trend")
    assert least == (400, 280) and element["w"] >= least[0] and element["h"] >= least[1]
    fields = studio.inspector.element
    assert (fields["w"].minimum(), fields["h"].minimum()) == least and fields["w"].maximum() == MAX_COORDINATE
    identifier = element["id"]
    fields["w"].setFocus(); fields["w"].lineEdit().selectAll()
    QTest.keyClicks(fields["w"].lineEdit(), "120"); QTest.keyClick(fields["w"].lineEdit(), Qt.Key.Key_Return)
    element = next(e for e in studio.document()["elements"] if e["id"] == identifier)
    assert element["w"] == 400
    studio.project.validate()
    element["w"] = 399
    with pytest.raises(ValueError, match="400"):
        studio.project.validate()
    element["w"] = 400
    studio.history.reset(studio.project)
    studio.add_element("text")
    assert fields["w"].minimum() == 1


def test_scaling_a_screen_keeps_viewers_usable_and_the_shape_of_paths(studio):
    studio.add_element("trend")
    studio.insert_path("polyline", [[100, 400], [250, 400], [300, 550]])
    points = [list(p) for p in studio.document()["elements"][-1]["points"]]
    scale_screens(studio.project, 640, 360, ["main"])
    trend, path = studio.document()["elements"]
    assert (trend["w"], trend["h"]) == (400, 280)
    assert path["points"] == points and path["w"] == 100
    studio.project.validate()
