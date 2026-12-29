"""An error of the project takes the user to the place where it is corrected."""
import os
import shutil
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QLineEdit, QMessageBox, QSpinBox, QTabWidget

from abscada.problem_places import place_of
from abscada.project import Project
from abscada.project_documents import DOCUMENTS
from abscada.ui import Window

ROOT = Path(__file__).parents[1]


@pytest.fixture
def studio(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))
    shutil.copytree(ROOT / "examples/showcase", tmp_path / "p", ignore=shutil.ignore_patterns("runtime"))
    window = Window(Project.load(tmp_path / "p"))
    window.messages = shown
    window.show(); app.processEvents()
    yield window
    window.history.reset(window.project); window.drafts.discard(); window.dirty = False
    window.close(); app.processEvents()


def broken(studio, edit):
    """The project as a file edited by hand, or a script being written, may leave it."""
    edit(studio.project)
    studio.history.reset(studio.project)


@pytest.mark.parametrize("command", ["save_project", "start_runtime", "review_project"])
def test_an_element_that_is_wrong_is_shown_selected(studio, command):
    other = next(name for name, screen in studio.project.screens.items()
                 if name != studio.document_name and any(e["kind"] == "text" for e in screen["elements"]))
    element = next(e for e in studio.project.screens[other]["elements"] if e["kind"] == "text")
    studio.navigate("variables")
    broken(studio, lambda project: element.__setitem__("font_size", 500))
    getattr(studio, command)()
    assert "font_size" in studio.messages[0] and other in studio.messages[0]
    assert studio.active_section == "screens" and studio.document_name == other
    assert [item.element["id"] for item in studio.scene.selectedItems()] == [element["id"]]
    assert studio.runtime_window is None


def test_a_script_that_does_not_compile_is_opened_at_its_line(studio):
    name = list(studio.project.scripts)[-1]
    broken(studio, lambda project: project.scripts.__setitem__(name, "a = 1\nb = = 2\n"))
    assert not studio.save_project()
    editor = studio.automation_editor
    assert studio.active_section == "automation" and editor.current == name
    assert editor.code.textCursor().blockNumber() == 1


def test_a_variable_hidden_by_the_filter_is_shown_selected(studio):
    variable = studio.project.variables[-1]
    studio.navigate("variables"); studio.filter.setText("nothing has this")
    studio.navigate("screens")
    broken(studio, lambda project: variable.pop("initial"))
    assert not studio.save_project()
    assert studio.active_section == "variables" and studio.table.current_key() == variable["name"]


def test_a_connection_is_shown_selected(studio):
    connection = studio.project.connections[-1]
    broken(studio, lambda project: connection.__setitem__("poll_ms", 1))
    assert not studio.save_project()
    table = studio.connections_table
    assert studio.active_section == "connections" and table.item(table.currentRow(), 0).text() == connection["id"]


def test_what_is_edited_in_a_dialog_opens_it(studio, monkeypatch):
    opened = []
    monkeypatch.setattr("abscada.project_settings.edit_project_settings", lambda host: opened.append("settings"))
    monkeypatch.setattr("abscada.security_editor.edit_security", lambda host: opened.append("users"))
    broken(studio, lambda project: project.manifest.__setitem__("startup_screen", "none"))
    assert not studio.save_project()
    studio.project.manifest["startup_screen"] = next(iter(studio.project.screens))
    broken(studio, lambda project: project.security.__setitem__("roles", "x"))
    assert not studio.save_project()
    assert opened == ["settings", "users"]


def viewer(studio, kind):
    """(screen, element) of a viewer that is not in the open screen."""
    return next((name, element) for name, screen in studio.project.screens.items() for element in screen["elements"]
                if element["kind"] == kind and name != studio.document_name)


def dialog_after(studio, act):
    """What the window that ``act`` opens shows, already closed."""
    seen = []
    def look():
        dialog = QApplication.activeModalWidget()
        tabs = dialog.findChild(QTabWidget)
        table = tabs.currentWidget().table if tabs else None
        marked = [name for name, field in getattr(dialog, "fields", {}).items() if "ad3030" in getattr(field, "input", field).styleSheet()]
        title = dialog.findChild(QLineEdit, "trendTitle")
        if title is not None and "ad3030" in title.styleSheet():
            marked.append("title")
        if title is not None and any("ad3030" in box.styleSheet() for box in dialog.findChildren(QSpinBox)):
            marked.append("window")
        seen.append(dict(reason=dialog.validation_error.text(), tab=tabs and tabs.tabText(tabs.currentIndex()), marked=marked,
                         row=table.item(table.currentRow(), 0).text() if table and table.currentRow() >= 0 else None))
        dialog.reject()
    QTimer.singleShot(0, look)
    act()
    return seen[0] if seen else None


@pytest.mark.parametrize("collection,tab,key,value", [("curves", "Curvas", "tag", "Gone"), ("curves", "Curvas", "width", 99),
                                                      ("axes", "Ejes", "side", "top"), ("axes", "Ejes", "min", 500)])
def test_a_wrong_curve_or_axis_opens_its_window_with_it_selected(studio, collection, tab, key, value):
    screen, element = viewer(studio, "trend")
    row = studio.project.trends[element["view"]][collection][-1]
    broken(studio, lambda project: row.__setitem__(key, value))
    seen = dialog_after(studio, studio.save_project)
    assert (studio.document_name, [i.element["id"] for i in studio.scene.selectedItems()]) == (screen, [element["id"]])
    assert seen["tab"] == tab and seen["row"] == row["id"] and seen["reason"] in studio.messages[0]


@pytest.mark.parametrize("key,value,marked", [("title", " ", ["title"]), ("window_seconds", 5, ["window"])])
def test_a_wrong_property_of_a_trend_opens_its_window(studio, key, value, marked):
    screen, element = viewer(studio, "trend")
    broken(studio, lambda project: project.trends[element["view"]].__setitem__(key, value))
    seen = dialog_after(studio, studio.save_project)
    assert studio.document_name == screen and seen["marked"] == marked and seen["reason"]


@pytest.mark.parametrize("key,value", [("title", ""), ("categories", ["gone"]), ("min_priority", 0),
                                       ("columns", ["gone"]), ("mode", "gone")])
def test_a_wrong_alarm_viewer_opens_its_window_at_the_field(studio, key, value):
    screen, element = viewer(studio, "alarm_view")
    broken(studio, lambda project: project.alarm_views[element["view"]].__setitem__(key, value))
    seen = dialog_after(studio, studio.save_project)
    assert (studio.document_name, [i.element["id"] for i in studio.scene.selectedItems()]) == (screen, [element["id"]])
    assert seen["marked"] == [key] and element["view"] in seen["reason"]


def test_an_alarm_a_category_and_a_file_are_shown_selected(studio):
    editor = studio.operational_editor
    for collection, page, change in (("items", editor.alarm_definitions, {"priority": 0}), ("categories", editor.categories, {"color": "x"})):
        editor.alarm_definitions.search.setText("nothing has this")
        row = studio.project.alarms[collection][-1]; before = dict(row)
        broken(studio, lambda project: row.update(change))
        assert not studio.save_project()
        assert studio.active_section == "alarms" and editor.alarms.currentWidget() is page and page.selected()["id"] == row["id"]
        row.clear(); row.update(before)
    file = studio.project.historian["files"][-1]
    broken(studio, lambda project: file.__setitem__("interval_ms", 1))
    assert not studio.save_project()
    assert studio.active_section == "historian" and editor.logs.selected()["id"] == file["id"]


def test_every_document_has_its_place(studio):
    def place(document):
        exc = ValueError("x"); exc.document, exc.item = document, ""
        return place_of(studio, exc)
    assert not [document.file for document in DOCUMENTS if place(document.file) is None]
    for document in (studio.project.manifest_file, "screens/", "faceplates/", "scripts/", "screens/gone.json"):
        assert place(document) is not None
    assert place_of(studio, ValueError("x")) is None
