"""The only variable picker, and the forms of alarms, recordings and curves that use it."""
import copy
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QDialogButtonBox, QLabel, QLineEdit, QMessageBox, QPushButton

from abscada.project import Project
from abscada.tag_picker import LINKED, LOCAL, RECORDED, TagLine, TagPicker, TagPickerDialog, of_kinds
from abscada.ui import Window

Key, Left, Save = Qt.Key, Qt.MouseButton.LeftButton, QDialogButtonBox.StandardButton.Save


@pytest.fixture
def studio(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    link = dict(connection="plc", version=1, address=dict(area="holding_registers", offset=0, encoding="int16", byte_order="big", word_order="big"))
    project = Project(tmp_path, dict(schema_version=1, name="P", startup_screen="main", languages=["es"], default_language="es"),
                      {"Motor": {"marcha": "bool", "velocidad": "float"}},
                      [dict(name="Nivel", type="float", initial=0.0, folder="Agua/Pozo"), dict(name="Caudal", type="int", initial=0, folder="Agua", binding=link),
                       dict(name="M1", type="Motor", initial=dict(marcha=False, velocidad=0.0)), dict(name="Texto", type="string", initial="")],
                      [dict(id="plc", protocol="modbus_tcp", host="127.0.0.1", port=502, unit_id=1, poll_ms=500)],
                      {"main": dict(width=1000, height=700, elements=[])}, {}, manifest_file="p.abscada")
    project.historian["files"] = [dict(id="rapido", name="Rápido", interval_ms=500, variables=["Nivel"]), dict(id="lento", name="Lento", interval_ms=5000, variables=[])]
    project.save()
    window = Window(Project.load(tmp_path))
    window.errors = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: window.errors.append(a[2]))
    window.show(); app.processEvents()
    yield window
    window.drafts.discard(); window.dirty = False
    window.close(); app.processEvents()


def modal(*steps):
    """Run each step with the dialog that is open at that time, one after the other."""
    failures = []
    def run(pending):
        dialog = QApplication.activeModalWidget()
        try:
            pending[0](dialog)
        except BaseException as exc:
            failures.append(exc)
            while QApplication.activeModalWidget():
                widget = QApplication.activeModalWidget(); widget.reject(); QApplication.processEvents()
                if widget is QApplication.activeModalWidget():
                    break
    for step in steps:
        QTimer.singleShot(0, lambda step=step: run([step]))
    return failures


def checked(failures):
    if failures:
        raise failures[0]


def press(dialog, button=Save):
    QTest.mouseClick(dialog.findChild(QDialogButtonBox, options=Qt.FindChildOption.FindDirectChildrenOnly).button(button), Left)


def write(dialog, name, text):
    field = dialog.findChild(QLineEdit, name); field.setFocus(); field.selectAll(); QTest.keyClicks(field, text)
    return field


# --- the picker ---------------------------------------------------------------------------------------

def shown(picker):
    tags = picker.studio.index.tags()
    return [path for path in tags if path in picker.model.under]


def test_filters_and_search_combine(studio):
    picker = TagPicker(studio)
    assert shown(picker) == ["Nivel", "Caudal", "M1.marcha", "M1.velocidad", "Texto"]
    picker.connection.setCurrentIndex(picker.connection.findData(LINKED)); assert shown(picker) == ["Caudal"]
    picker.connection.setCurrentIndex(picker.connection.findData(LOCAL))
    picker.kind.setCurrentIndex(picker.kind.findData("float")); assert shown(picker) == ["Nivel", "M1.velocidad"]
    picker.recording.setCurrentIndex(picker.recording.findData(RECORDED)); assert shown(picker) == ["Nivel"]
    picker.recording.setCurrentIndex(0)
    QTest.keyClicks(picker.search, "veloc"); assert shown(picker) == ["M1.velocidad"]


def test_marking_a_folder_or_a_structure_marks_what_is_seen(studio):
    picker = TagPicker(studio, options=of_kinds(studio, {"int", "float", "bool"})); picker.show()
    view, model = picker.view, picker.model
    folder = next(index for row in range(model.rowCount()) if (index := model.index(row, 0)).data() and "Agua" in index.data())
    view.setCurrentIndex(folder); view.setFocus(); QTest.keyClick(view, Key.Key_Space)
    assert picker.chosen() == ["Nivel", "Caudal"]
    assert folder.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked
    QTest.keyClicks(picker.search, "veloc")
    view.setCurrentIndex(model.find("M1")); QTest.keyClick(view, Key.Key_Space)
    assert picker.chosen() == ["Nivel", "Caudal", "M1.velocidad"]
    assert "3 elegidas" in picker.summary.text() and "oculta 2" in picker.summary.text()
    picker.search.clear()
    assert model.find("M1").data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.PartiallyChecked
    view.setCurrentIndex(model.find("Nivel")); QTest.keyClick(view, Key.Key_Space)
    assert picker.chosen() == ["Caudal", "M1.velocidad"]
    picker.close()


def test_choosing_one_with_the_keyboard(studio):
    def pick(dialog):
        QTest.keyClicks(dialog.picker.search, "caud")
        dialog.picker.view.setCurrentIndex(dialog.picker.model.find("Caudal"))
        assert "plc" in dialog.picker.summary.text() and "Solo tiempo real" in dialog.picker.summary.text()
        press(dialog)
    failures = modal(pick)
    dialog = TagPickerDialog(studio, "x", several=False)
    assert dialog.exec() and dialog.picker.chosen() == ["Caudal"]
    checked(failures)


def test_a_folder_is_not_a_choice_when_choosing_one(studio):
    dialog = TagPickerDialog(studio, "x", several=False); dialog.show()
    dialog.picker.view.setCurrentIndex(dialog.picker.model.index(0, 0))
    dialog.accept()
    assert dialog.isVisible() and "Elige" in dialog.validation_error.text()
    dialog.reject()


def test_ten_thousand_variables_are_filtered_and_marked(studio):
    variables = [dict(name=f"V{i}", type="float", initial=0.0, folder=f"F{i % 50}") for i in range(10_000)]
    studio.change(lambda: studio.project.variables.extend(variables))
    times = {}
    def measure(name, action):
        start = time.perf_counter(); result = action(); QApplication.processEvents(); times[name] = round(time.perf_counter() - start, 3)
        return result
    picker = measure("open", lambda: TagPicker(studio)); picker.show()
    picker.search.setText("V99"); measure("search", picker.refresh)
    measure("mark", lambda: picker.model.mark(picker.shown(), True))
    assert len(picker.chosen()) == 111
    picker.search.clear(); measure("all", picker.refresh)
    measure("mark all", lambda: picker.model.mark(picker.shown(), True))
    print(times)
    assert len(picker.chosen()) == 10_005 and max(times.values()) < 3
    picker.close()


# --- alarms -------------------------------------------------------------------------------------------

def test_an_alarm_and_its_category_are_made_together(studio):
    page = studio.operational_editor.alarm_definitions
    studio.navigate("alarms")
    def category(dialog):
        write(dialog, "field_name", "Proceso"); press(dialog)
    def alarm(dialog):
        missing = dialog.findChild(QLabel, "missingFields")
        assert all(name in missing.text() for name in ("Mensaje", "Variable", "Categoría")) and missing.isVisible()
        write(dialog, "field_message", "Nivel alto"); write(dialog, "field_tag", "Nivel")
        failures = modal(category)
        QTest.mouseClick(dialog.findChild(QPushButton, "newCategory"), Left)
        checked(failures)
        assert dialog.findChild(QLineEdit, "field_message").text() == "Nivel alto"      # the draft is as it was
        assert not missing.isVisible() and not studio.project.alarms["categories"]
        press(dialog)
    failures = modal(alarm)
    page.edit(None); checked(failures)
    alarms = studio.project.alarms
    assert alarms["items"][0]["category"] == alarms["categories"][0]["id"] and alarms["categories"][0]["name"] == "Proceso"
    studio.undo()
    assert not studio.project.alarms["items"] and not studio.project.alarms["categories"]


def test_the_error_of_an_alarm_points_at_its_field(studio):
    studio.change(lambda: studio.project.alarms["categories"].append(dict(id="c", name="C", color="#d74c4c")))
    studio.navigate("alarms")
    def alarm(dialog):
        write(dialog, "field_message", "Alta"); tag = write(dialog, "field_tag", "Nivle"); press(dialog)
        assert dialog.isVisible() and "«Nivle»" in dialog.validation_error.text() and "categoría" not in dialog.validation_error.text()
        assert "border" in tag.styleSheet() and dialog.focusWidget() is tag
        write(dialog, "field_tag", "Nivel"); press(dialog)
        assert not dialog.isVisible()
    failures = modal(alarm)
    studio.operational_editor.alarm_definitions.edit(None); checked(failures)
    assert studio.project.alarms["items"][0]["tag"] == "Nivel" and not studio.errors


def test_conditions_follow_the_type_of_the_variable(studio):
    studio.change(lambda: studio.project.alarms["categories"].append(dict(id="c", name="C", color="#d74c4c")))
    def alarm(dialog):
        condition = dialog.findChild(QComboBox, "field_condition")
        write(dialog, "field_tag", "M1.marcha")
        assert [condition.itemData(i) for i in range(condition.count())] == ["true", "false", "bad_quality"]
        write(dialog, "field_tag", "Texto")
        assert [condition.itemData(i) for i in range(condition.count())] == ["bad_quality"]
        dialog.reject()
    failures = modal(alarm)
    studio.operational_editor.alarm_definitions.edit(None); checked(failures)


def test_widths_of_the_alarm_list_are_remembered(studio):
    def fill(studio):
        studio.project.alarms["categories"].append(dict(id="c", name="C", color="#d74c4c"))
        studio.project.alarms["items"].append(dict(id="a", tag="Nivel", category="c", message="Un mensaje largo " * 10, condition="high", threshold=1))
    studio.change(lambda: fill(studio)); studio.navigate("alarms"); QApplication.processEvents()
    table = studio.operational_editor.alarm_definitions.table
    assert table.columnWidth(1) >= 240 and table.columnWidth(1) == max(table.columnWidth(i) for i in range(table.columnCount()))
    table.horizontalHeader().resizeSection(2, 333)
    other = Window(Project.load(studio.project.root)); other.change(lambda: fill(other)); other.navigate("alarms")
    assert other.operational_editor.alarm_definitions.table.columnWidth(2) == 333
    other.dirty = False; other.close()
    QSettings("abSCADA", "Studio").remove("columns/alarms")


def test_a_new_project_can_have_an_alarm_at_once(tmp_path, monkeypatch, studio):
    from abscada import start_dialog
    monkeypatch.setattr(start_dialog.QFileDialog, "getSaveFileName", lambda *a: (str(tmp_path / "Nueva.abscada"), ""))
    monkeypatch.setattr(start_dialog.QInputDialog, "getText", lambda *a, **k: ("Nueva", True))
    monkeypatch.setattr(start_dialog, "ask_first_users", lambda parent, project: False)
    project = Project.load(start_dialog.ask_new_project(None))
    assert [category["name"] for category in project.alarms["categories"]] == ["General"]


# --- recordings and curves ----------------------------------------------------------------------------

def test_a_recording_takes_variables_of_another_one_and_says_so(studio):
    studio.navigate("historian")
    def file(dialog):
        picker = dialog.findChild(TagPicker)
        picker.model.mark(["Nivel", "M1"], True)
        assert "En otro registro, pasarán a este (1)" in picker.summary.text() and "Nivel" in picker.summary.text()
        press(dialog)
    failures = modal(file)
    studio.operational_editor.logs.edit(studio.project.historian["files"][1]); checked(failures)
    assert [file["variables"] for file in studio.project.historian["files"]] == [[], ["Nivel", "M1.marcha", "M1.velocidad"]]
    studio.undo()
    assert studio.project.historian["files"][0]["variables"] == ["Nivel"]


def test_several_curves_at_once_say_whether_they_are_recorded(studio):
    studio.add_element("trend")
    view = studio.scene.selectedItems()[0].element["view"]
    def choose(dialog):
        dialog.picker.model.mark(["Nivel", "Caudal"], True)
        assert "Solo tiempo real, sin histórico: Caudal" in dialog.picker.summary.text()
        assert "Texto" not in shown(dialog.picker)
        press(dialog)
    def trend(dialog):
        page = next(p for p in dialog.findChildren(type(studio.operational_editor.alarm_definitions)) if len(p.columns) == 7)
        failures = modal(choose)
        QTest.mouseClick(page.findChild(QPushButton, "primary"), Left); checked(failures)
        assert [page.table.item(row, 2).text() for row in range(2)] == ["Rápido · cada 0.5 s", "Solo tiempo real"]
        assert studio.project.trends[view]["curves"] == []
        press(dialog)
    failures = modal(trend)
    studio.configure_viewer(); checked(failures)
    curves = studio.project.trends[view]["curves"]
    assert [curve["tag"] for curve in curves] == ["Nivel", "Caudal"] and curves[0]["color"] != curves[1]["color"]
    studio.undo()
    assert studio.project.trends[view]["curves"] == [] and not studio.errors


def test_a_wrong_curve_leaves_the_draft_as_it_was(studio):
    studio.add_element("trend")
    view = studio.scene.selectedItems()[0].element["view"]
    before = copy.deepcopy(studio.project.trends[view])
    def curve(dialog):
        write(dialog, "field_id", "c1"); write(dialog, "field_tag", "Texto"); press(dialog)
        assert dialog.isVisible() and "string" in dialog.validation_error.text()
        dialog.reject()
    def trend(dialog):
        page = next(p for p in dialog.findChildren(type(studio.operational_editor.alarm_definitions)) if len(p.columns) == 7)
        failures = modal(curve); page.edit(None); checked(failures)
        assert page.table.rowCount() == 0
        press(dialog)
    failures = modal(trend)
    studio.configure_viewer(); checked(failures)
    assert studio.project.trends[view] == before


# --- the picker in the rest of Studio -----------------------------------------------------------------

def test_whole_structures_and_parameters_of_the_object_are_picked(studio):
    picker = TagPicker(studio, ["M1"], ["$motor", "$otro", "M1"], several=False); picker.show()
    assert picker.chosen() == ["M1"] and "M1 · Motor" in picker.summary.text() and shown(picker) == ["M1.marcha", "M1.velocidad"]
    picker.view.setCurrentIndex(picker.model.find("M1.marcha"))
    assert picker.chosen() == []                       # a part does not fit where the whole goes
    picker.reference_list.setFocus(); QTest.keyClick(picker.reference_list, Key.Key_Down); QTest.keyClick(picker.reference_list, Key.Key_Down)
    assert picker.chosen() == ["$otro"] and not picker.view.currentIndex().isValid()
    QTest.keyClicks(picker.search, "motor")
    assert [picker.reference_list.item(i).text() for i in range(picker.reference_list.count())] == ["$motor"]
    picker.search.clear()
    picker.view.setCurrentIndex(picker.model.find("M1"))
    assert picker.chosen() == ["M1"] and picker.reference_list.currentItem() is None
    picker.close()


def test_the_variable_of_an_element_is_picked_from_the_panel(studio):
    studio.navigate("screens"); studio.add_element("bar")
    line = studio.inspector.element["tag"]
    assert isinstance(line, TagLine) and line.options() == ["Nivel", "Caudal", "M1.velocidad"]
    def pick(dialog):
        assert shown(dialog.picker) == ["Nivel", "Caudal", "M1.velocidad"]
        dialog.picker.view.setCurrentIndex(dialog.picker.model.find("Caudal")); press(dialog)
    failures = modal(pick)
    line.setFocus(); QTest.keyClick(line, Key.Key_Down, Qt.KeyboardModifier.AltModifier)
    QApplication.processEvents(); checked(failures)
    assert studio.scene.selectedItems()[0].element["tag"] == "Caudal"
    studio.undo()
    assert "tag" not in studio.scene.selectedItems()[0].element


def test_a_path_is_completed_with_the_keyboard(studio):
    studio.navigate("screens"); studio.add_element("bar")
    line = studio.inspector.element["tag"]; line.setFocus()
    QTest.keyClicks(line, "veloc")
    popup = line.completer().popup()
    assert popup.isVisible() and line.completer().completionCount() == 1
    QTest.keyClick(popup, Key.Key_Down); QTest.keyClick(popup, Key.Key_Return); QTest.qWait(10)
    assert studio.scene.selectedItems()[0].element["tag"] == "M1.velocidad"


# --- an alarm that a gauge follows --------------------------------------------------------------------

@pytest.fixture
def followed(studio):
    def make():
        studio.project.alarms["categories"].append(dict(id="c", name="C", color="#d74c4c"))
        studio.project.alarms["items"].append(dict(id="alto", tag="Nivel", category="c", message="Alto", condition="high", threshold=80))
        studio.project.screens["pozo"] = dict(width=400, height=300, elements=[
            dict(id="aguja", kind="gauge", x=0, y=0, w=200, h=200, tag="Nivel", min=0, max=100, limits=dict(alarm="alto"))])
    studio.change(make); studio.navigate("alarms")
    return studio


def went_to_the_gauge(studio):
    for _ in range(3):
        QApplication.processEvents()
    return studio.document_name == "pozo" and [item.element["id"] for item in studio.scene.selectedItems()] == ["aguja"]


def test_deleting_the_alarm_of_a_gauge_says_which_one_and_goes_to_it(followed):
    page = followed.operational_editor.alarm_definitions
    def answer(box):
        assert all(word in box.text() for word in ("«pozo»", "«aguja»", "«alto»"))
        next(b for b in box.buttons() if "pozo" in b.text()).click()
    failures = modal(answer)
    page.table.selectRow(0); page.delete(); checked(failures)
    assert went_to_the_gauge(followed) and len(followed.project.alarms["items"]) == 1


def test_changing_the_variable_of_the_alarm_of_a_gauge_offers_to_go_to_it(followed):
    page = followed.operational_editor.alarm_definitions
    def answer(dialog):
        before = [field.height() for field in dialog.fields.values()]
        write(dialog, "field_tag", "Caudal"); press(dialog)
        assert "«aguja»" in dialog.validation_error.text() and "«pozo»" in dialog.validation_error.text()
        go = dialog.findChild(QPushButton, "goToProblem"); assert go.isVisible()
        QApplication.processEvents()              # the reason does not squeeze the fields
        assert all(field.height() >= height for field, height in zip(dialog.fields.values(), before))
        QTest.mouseClick(go, Left)
    failures = modal(answer)
    page.edit(followed.project.alarms["items"][0]); checked(failures)
    assert went_to_the_gauge(followed) and followed.project.alarms["items"][0]["tag"] == "Nivel"
