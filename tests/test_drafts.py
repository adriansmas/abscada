"""Text typed in Studio and not confirmed: nothing may lose it, save without it or say otherwise."""
import json
import os
import shutil
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit, QMessageBox

from abscada.project import Project
from abscada.ui import Window

ROOT = Path(__file__).parents[1]
Key = Qt.Key


@pytest.fixture
def errors(monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))
    return shown


@pytest.fixture
def studio(tmp_path, errors):
    app = QApplication.instance() or QApplication([])
    shutil.copytree(ROOT / "examples/showcase", tmp_path / "p", ignore=shutil.ignore_patterns("runtime"))
    window = Window(Project.load(tmp_path / "p"))
    window.show(); window.activateWindow(); app.processEvents()
    window.navigate("variables"); app.processEvents()
    yield window
    if shiboken6.isValid(window):       # some tests close it
        window.drafts.discard(); window.dirty = False
        window.close(); app.processEvents()


def answer(monkeypatch, choice):
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or choice)
    return asked


def names(project):
    return [v["name"] for v in project.variables]


def on_disk(studio):
    return names(Project.load(studio.project.manifest_path))


def typing(widget, text):
    line = widget if isinstance(widget, QLineEdit) else widget.lineEdit()
    widget.setFocus(); line.selectAll()
    QTest.keyClicks(line, text)
    return line


# --- the new variable row -----------------------------------------------------------------------

def test_saving_includes_the_name_typed_without_enter(studio, errors):
    typing(studio.new_variable_field, "Sin_Intro")
    assert studio.draft_label.isVisible() and "Nueva variable" in studio.draft_label.text()
    assert studio.save_project()
    assert "Sin_Intro" in on_disk(studio)
    assert not studio.dirty and not studio.draft_label.isVisible() and not errors


@pytest.mark.parametrize("name", ["con.punto", "con[1]", "existing"])
def test_a_name_that_cannot_be_used_stops_the_save_and_stays(studio, errors, name):
    name = studio.project.variables[0]["name"] if name == "existing" else name
    before = on_disk(studio)
    studio.statusBar().clearMessage(); studio.log.clear()
    typing(studio.new_variable_field, name)
    assert not studio.save_project()
    assert len(errors) == 1 and name in errors[0]
    assert "Proyecto guardado" not in studio.statusBar().currentMessage() + studio.log.toPlainText()
    assert studio.new_variable_field.text() == name and studio.draft_label.isVisible()
    assert on_disk(studio) == before


def test_several_variables_are_typed_with_the_keyboard_only(studio):
    count = len(studio.project.variables)
    studio.add_variable()
    for name in ("Uno", "Dos", "Tres"):
        assert QApplication.focusWidget() is studio.new_variable_field
        QTest.keyClicks(studio.new_variable_field, name)
        QTest.keyClick(studio.new_variable_field, Key.Key_Return)
        assert names(studio.project)[-1] == name      # at once, not in a later event
    assert len(studio.project.variables) == count + 3


def test_a_row_between_two_others_is_confirmed_by_saving_and_removed_if_left_empty(studio):
    studio.insert_variable_at(2)
    assert studio.table.find("\0new-variable").row() == 2
    typing(studio.new_variable_field, "En_Medio")
    assert studio.save_project()
    assert names(studio.project)[2] == "En_Medio" and on_disk(studio)[2] == "En_Medio"
    studio.insert_variable_at(2)
    assert studio.pending_variable_index == 2
    studio.filter.setFocus()
    assert studio.pending_variable_index is None


def test_a_variable_created_with_a_filter_is_shown(studio):
    studio.filter.setText("no hay ninguna que se llame asi")
    typing(studio.new_variable_field, "Oculta")
    QTest.keyClick(studio.new_variable_field, Key.Key_Return)
    assert names(studio.project)[-1] == "Oculta"
    assert studio.filter.text() == "" and studio.table.find("Oculta").isValid()


def test_filtering_keeps_the_text_half_typed(studio):
    typing(studio.new_variable_field, "mal.nombre")
    studio.filter.setFocus(); studio.filter.setText("a")
    assert studio.new_variable_field.text() == "mal.nombre"
    assert studio.draft_label.isVisible() and studio.drafts.pending()[0].reason


def test_escape_discards(studio):
    count = len(studio.project.variables)
    typing(studio.new_variable_field, "Nada")
    QTest.keyClick(studio.new_variable_field, Key.Key_Escape)
    assert studio.new_variable_field.text() == "" and not studio.draft_label.isVisible()
    assert len(studio.project.variables) == count and not studio.dirty


# --- what ends the project or uses it ---------------------------------------------------------------

def test_closing_with_only_typed_text_asks(studio, monkeypatch):
    typing(studio.new_variable_field, "Pendiente")
    assert not studio.dirty
    asked = answer(monkeypatch, QMessageBox.StandardButton.Cancel)
    assert not studio.maybe_save()
    assert "Nueva variable" in asked[0] and studio.new_variable_field.text() == "Pendiente"
    answer(monkeypatch, QMessageBox.StandardButton.Save)
    assert studio.maybe_save() and "Pendiente" in on_disk(studio)
    typing(studio.new_variable_field, "Otra")
    answer(monkeypatch, QMessageBox.StandardButton.Discard)
    assert studio.maybe_save()
    assert "Otra" not in on_disk(studio)
    assert studio.new_variable_field.text() == "Otra"      # until the window really closes


def test_closing_with_save_and_a_name_that_cannot_be_used_does_not_close(studio, monkeypatch, errors):
    typing(studio.new_variable_field, "a.b")
    answer(monkeypatch, QMessageBox.StandardButton.Save)
    assert not studio.close()
    assert studio.isVisible() and errors and studio.new_variable_field.text() == "a.b"


def test_replacing_the_project_leaves_no_text_for_the_next_one(studio, monkeypatch, tmp_path):
    shutil.copytree(ROOT / "examples/hydro", tmp_path / "other", ignore=shutil.ignore_patterns("runtime"))
    typing(studio.new_variable_field, "Del_Anterior")
    answer(monkeypatch, QMessageBox.StandardButton.Discard)
    studio.open_project(str(Project.load(tmp_path / "other").manifest_path))
    QApplication.processEvents()
    assert studio.project.root == tmp_path / "other"
    assert not studio.drafts.pending() and "Del_Anterior" not in names(studio.project)
    assert not studio.dirty


def test_reloading_can_save_the_typed_text_first(studio, monkeypatch):
    typing(studio.new_variable_field, "Antes_De_Recargar")
    answer(monkeypatch, QMessageBox.StandardButton.Save)
    studio.reload_project()
    assert "Antes_De_Recargar" in names(studio.project)


def test_the_runtime_starts_with_the_typed_text_or_does_not_start(studio, errors):
    typing(studio.new_variable_field, "x.y")
    studio.start_runtime()
    assert studio.runtime is None and errors
    typing(studio.new_variable_field, "En_Marcha")
    studio.start_runtime()
    assert "En_Marcha" in studio.runtime.tags
    studio.stop_runtime()


def test_an_invalid_project_does_not_start_and_says_why(studio, errors):
    first = studio.project.variables[0]
    studio.project.variables.append(dict(first))       # duplicated
    studio.history.reset(studio.project)
    studio.start_runtime()
    assert studio.runtime is None and len(errors) == 1
    with pytest.raises(ValueError) as reason:
        studio.project.validate()
    assert errors[0].startswith(str(reason.value))
    studio.project.variables.pop()
    studio.history.reset(studio.project)
    studio.start_runtime()
    assert studio.runtime is not None
    studio.stop_runtime()


def test_undo_takes_back_what_was_being_typed(studio):
    typing(studio.new_variable_field, "Deshecha")
    studio.undo()
    assert "Deshecha" not in names(studio.project)
    studio.redo()
    assert "Deshecha" in names(studio.project)


def test_changing_section_confirms_or_stays(studio, errors):
    typing(studio.new_variable_field, "p.q")
    studio.navigate("alarms")
    assert studio.active_section == "variables" and errors
    assert studio.section_rail.currentItem().text() == "Variables"
    typing(studio.new_variable_field, "Pq")
    studio.navigate("alarms")
    assert studio.active_section == "alarms" and names(studio.project)[-1] == "Pq"


# --- the other editors --------------------------------------------------------------------------------

def test_new_type_typed_without_enter(studio, errors):
    studio.navigate("types")
    typing(studio.new_type_field, "Valvula")
    assert studio.save_project() and "Valvula" in Project.load(studio.project.manifest_path).types
    typing(studio.new_type_field, "Valvula")
    assert not studio.save_project() and errors and studio.new_type_field.text() == "Valvula"


def test_new_script_typed_without_enter(studio, errors):
    studio.navigate("automation")
    typing(studio.automation_editor.new_name, "arranque_nuevo")
    assert studio.save_project()
    assert "arranque_nuevo" in Project.load(studio.project.manifest_path).scripts


def test_code_is_saved_and_undone_even_right_after_typing(studio):
    studio.navigate("automation")
    editor = studio.automation_editor
    name = next(iter(studio.project.scripts))
    editor.current = name; editor.refresh()
    before = studio.project.scripts[name]
    editor.code.setFocus()
    QTest.keyClicks(editor.code, "# x")
    typed = studio.project.scripts[name]
    assert typed != before and studio.undo_action.isEnabled()
    studio.undo()
    assert studio.project.scripts[name] == before
    studio.redo()
    assert studio.project.scripts[name] == typed


def test_type_of_the_row_typed_without_enter(studio, errors):
    typing(studio.new_variable_field, "Lista"); assert studio.save_project()
    studio.table.select("Lista")
    combo = studio.table.row_widget(1)
    typing(combo, "float[4]")
    assert studio.save_project()
    assert Project.load(studio.project.manifest_path).variables[-1]["type"] == "float[4]"
    studio.table.select("Lista")
    typing(studio.table.row_widget(1), "Nada[")
    assert not studio.save_project() and errors
    assert studio.table.row_widget(1).currentText() == "Nada["


@pytest.fixture
def text(studio):
    studio.navigate("screens")
    studio.scene.clearSelection()
    studio.add_element("text")
    return studio.scene.selectedItems()[0].element


def test_inspector_text_is_saved_undone_and_refused(studio, errors, text):
    identifier = text["id"]
    element = lambda: next(e for e in studio.document()["elements"] if e["id"] == identifier)
    typing(studio.inspector.element["text"], "Escrito sin salir")
    assert studio.save_project() and "Escrito sin salir" in json.dumps(element())
    typing(studio.inspector.element["text"], "Otro")
    studio.undo()
    assert "Escrito sin salir" in json.dumps(element())
    typing(studio.inspector.element["color"].input, "no es un color")
    assert not studio.save_project() and "Color" in errors[-1]
    assert studio.inspector.element["color"].input.text() == "no es un color"
    typing(studio.inspector.element["color"].input, "#123456")
    assert studio.save_project() and element()["color"] == "#123456"


def test_a_refused_field_keeps_its_element_when_another_screen_is_asked(studio, errors, text):
    typing(studio.inspector.element["color"].input, "zzz")
    kind, name = studio.document_kind, studio.document_name
    other = next(screen for screen in studio.project.screens if screen != name)
    studio.navigation.setCurrentItem(next(i for i in studio._tree_items() if i.data(0, Qt.ItemDataRole.UserRole) == ("screens", other)))
    assert (studio.document_kind, studio.document_name) == (kind, name) and errors
    assert studio.navigation.currentItem().data(0, Qt.ItemDataRole.UserRole) == (kind, name)


def test_screen_fields_typed_and_saved(studio, errors):
    studio.navigate("screens"); studio.scene.clearSelection()
    typing(studio.inspector.screen.width, "1111")
    assert studio.save_project()
    assert Project.load(studio.project.manifest_path).screens[studio.document_name]["width"] == 1111


def test_common_properties_typed_and_saved(studio):
    studio.navigate("screens")
    studio.add_element("text"); first = studio.scene.selectedItems()[0].element["id"]
    studio.add_element("text"); second = studio.scene.selectedItems()[0].element["id"]
    studio.render_scene([first, second])
    typing(studio.inspector.common["font_size"], "33")
    assert studio.save_project()
    sizes = {e["id"]: e.get("font_size") for e in studio.document()["elements"]}
    assert sizes[first] == sizes[second] == 33


def test_point_of_a_path_typed_and_saved_or_kept(studio, errors):
    studio.navigate("screens")
    studio.insert_path("polyline", [[100, 400], [250, 400], [300, 550]])
    properties = studio.inspector.element.points
    index = properties.points.model().index(0, 0)
    properties.points.setCurrentIndex(index); properties.points.edit(index)
    editor = properties.cell_editor.editor
    typing(editor, "abc")
    assert not studio.save_project() and errors
    assert properties.cell_editor.editor.text() == "abc"
    value = float(properties.points.item(0, 0).text()) + 7
    typing(properties.cell_editor.editor, str(value))
    assert studio.save_project()
    assert float(properties.points.item(0, 0).text()) == value


def test_a_menu_command_sees_the_typed_text(studio, text):
    typing(studio.inspector.element["text"], "Copia con esto")
    next(a for a in studio.canvas_actions if a.text() == "Duplicar").trigger()
    copies = [e for e in studio.document()["elements"] if "Copia con esto" in json.dumps(e, ensure_ascii=False)]
    assert len(copies) == 2


def test_nothing_is_applied_after_the_window_changes_project(studio, monkeypatch, tmp_path, capfd):
    """The old implementation postponed the creation and touched fields already destroyed."""
    shutil.copytree(ROOT / "examples/hydro", tmp_path / "other", ignore=shutil.ignore_patterns("runtime"))
    typing(studio.new_variable_field, "Tarde")
    QTest.keyClick(studio.new_variable_field, Key.Key_Return)
    answer(monkeypatch, QMessageBox.StandardButton.Discard)
    studio.open_project(str(Project.load(tmp_path / "other").manifest_path))
    for _ in range(5):
        QApplication.processEvents()
    assert "Tarde" not in names(studio.project)
    assert "already deleted" not in capfd.readouterr().err


# --- leaving a project and changing one's mind -----------------------------------------------------

@pytest.mark.parametrize("leave", ["open_project", "new_project"])
def test_discarding_and_then_cancelling_the_file_dialog_loses_nothing(studio, monkeypatch, leave):
    answer(monkeypatch, QMessageBox.StandardButton.Discard)
    for ask in ("ask_open_project", "ask_new_project"):
        monkeypatch.setattr("abscada.start_dialog." + ask, lambda parent: None)
    studio.change(lambda: studio.project.variables.append(dict(name="Nueva", type="bool", initial=False)))
    before = names(studio.project)
    typing(studio.new_variable_field, "Aun_No")
    getattr(studio, leave)()
    assert studio.new_variable_field.text() == "Aun_No" and studio.draft_label.isVisible()
    assert studio.dirty and names(studio.project) == before


def test_discarding_and_a_runtime_that_does_not_close_loses_nothing(studio, monkeypatch):
    answer(monkeypatch, QMessageBox.StandardButton.Discard)
    typing(studio.new_variable_field, "Aun_No")
    with monkeypatch.context() as busy:
        busy.setattr(studio, "stop_runtime", lambda: False)
        assert not studio.close()
        assert studio.isVisible() and studio.new_variable_field.text() == "Aun_No"
        studio.reload_project()
    assert studio.new_variable_field.text() == "Aun_No"


def test_discarding_and_closing_does_not_apply_the_text(studio, monkeypatch):
    answer(monkeypatch, QMessageBox.StandardButton.Discard)
    before = names(studio.project)
    typing(studio.new_variable_field, "Descartada")
    assert studio.close()
    QApplication.processEvents()
    assert names(studio.project) == before == on_disk(studio)


# --- what refreshes an editor while there is text in it ------------------------------------------------

def test_a_change_elsewhere_does_not_take_the_text_being_corrected(studio, errors, text):
    field = studio.inspector.element["color"].input
    typing(field, "no es un color")
    studio.change(lambda: studio.document()["elements"][0].__setitem__("x", 33))
    assert field.text() == "no es un color" and studio.drafts.pending()
    assert not studio.save_project()


def test_text_refused_by_the_project_stays_although_the_view_is_redrawn(studio, errors, text):
    other = studio.document()["elements"][0]["id"]
    typing(studio.inspector.element["id"], other)
    assert not studio.save_project() and "duplicado" in errors[-1]
    assert studio.inspector.element["id"].text() == other and studio.draft_label.isVisible()


def test_an_order_not_sent_stops_closing_with_save(studio, monkeypatch, errors):
    studio.variables_tabs.setCurrentWidget(studio.forcing_page)
    name = next(name for name, tag in studio.index.tags().items() if tag.get("writable"))
    studio.forcing_page.typed(name, "1")
    answer(monkeypatch, QMessageBox.StandardButton.Save)
    assert not studio.maybe_save()
    assert "no se ha enviado" in errors[-1] and studio.forcing_page.unsent == {name: "1"}


def test_code_just_typed_makes_closing_ask(studio, monkeypatch, errors):
    studio.change(lambda: studio.project.scripts.update(alpha="print(1)"))
    studio.dirty = False
    studio.navigate("automation"); studio.automation_editor.refresh()
    studio.automation_editor.code.insertPlainText("# ")
    asked = answer(monkeypatch, QMessageBox.StandardButton.Cancel)
    studio.close()
    assert asked and studio.isVisible()


@pytest.mark.parametrize("command", ["paste_style", "duplicate_element", "delete_element", "add_element"])
def test_commands_leave_one_recorded_step(studio, errors, command):
    from abscada.selection_editor import copy_style, paste_style
    """Settling right after a command: nothing it changed is outside the history (see conftest)."""
    studio.add_element("text"); source = studio.document()["elements"][-1]
    studio.change(lambda: source.update(color="#123456"))
    studio.render_scene([source["id"]]); copy_style(studio)
    studio.add_element("text")
    before = len(studio.history.past)
    if command == "paste_style":
        paste_style(studio)
        assert studio.document()["elements"][-1]["color"] == "#123456"
    else:
        getattr(studio, command)(*(["lamp"] if command == "add_element" else []))
    assert len(studio.history.past) == before + 1
    studio.settle_edits()
    assert studio.dirty and not errors


def test_selecting_the_first_element_does_not_say_that_a_text_was_lost(studio):
    """The line of a spin box that was never shown is empty; its first number is not typed text."""
    lost = []; studio.drafts.lost.connect(lost.append)
    studio.navigate("screens"); studio.add_element("gauge"); QApplication.processEvents()
    assert lost == [] and not studio.drafts.pending()
