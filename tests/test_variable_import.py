"""«Importar variables» with real keys and the real clipboard of Qt."""
import copy
import os
import shutil
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QFileDialog, QLabel, QLineEdit, QMessageBox, QPushButton

from abscada import table_text
from abscada.project import Project
from abscada.ui import Window
from abscada.variable_import_dialog import PROBLEMS, VariableImportDialog, copy_variables, export_variables
from abscada.variable_table import SAME

ROOT = Path(__file__).parents[1]
Key, Modifier = Qt.Key, Qt.KeyboardModifier
TABLE = ("Nombre\tTipo\tConexión\tDirección\tCodificación\tÁrea\r\n"
         "Nivel\tfloat\tModbus_Laboratorio\t100\tfloat32\tholding_registers\r\n"
         "Caudal\tfloat\tModbus_Laboratorio\t\tfloat32\tholding_registers\r\n"
         "Marcha\tint\tNada\t\tint16\tholding_registers\r\n")


@pytest.fixture
def studio(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    shutil.copytree(ROOT / "examples/showcase", tmp_path / "p", ignore=shutil.ignore_patterns("runtime"))
    window = Window(Project.load(tmp_path / "p"))
    window.errors = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: window.errors.append(a[2]))
    window.show(); window.navigate("variables"); app.processEvents()
    yield window
    window.drafts.discard(); window.dirty = False
    window.close(); app.processEvents()


def opened(studio):
    dialog = VariableImportDialog(studio)
    dialog.show(); dialog.activateWindow(); QApplication.processEvents()
    dialog.view.setFocus(); QApplication.processEvents()
    return dialog


def clip(text):
    QApplication.clipboard().setText(text)


def keys(widget, text):
    QTest.keySequence(widget, text); QApplication.processEvents()


def at(dialog, row, column):
    """Go to a cell by its key."""
    dialog.view.go(dialog.model.index(row, dialog.model.table.columns.index(column) + 1))


def accept(dialog):
    QTest.mouseClick(dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save), Qt.MouseButton.LeftButton)
    QApplication.processEvents()


def names(project):
    return [v["name"] for v in project.variables]


def test_paste_correct_number_import_and_undo_once(studio):
    before = copy.deepcopy(studio.project.variables)
    clip(TABLE)
    found = {}

    def work():
        dialog = QApplication.activeModalWidget()
        try:
            QTest.qWait(1)
            keys(dialog.view, "Ctrl+V")
            assert [row.failed for row in dialog.model.plan.rows] == [False, True, True]
            # Accepting with errors goes to the first one and shows only the rows to look at.
            accept(dialog)
            assert dialog.isVisible() and "2 filas con errores" in dialog.validation_error.text()
            assert dialog.show_field.currentData() == PROBLEMS and dialog.model.visible == [1, 2]
            assert dialog.view.currentIndex().row() == 0 and dialog.model.table.columns[dialog.view.currentIndex().column() - 1] == "address"
            # The wrong connection is written over; the row stays in sight.
            at(dialog, 1, "connection")
            QTest.keyClick(dialog.view, Key.Key_Return)
            editor = dialog.view.findChild(QLineEdit)
            editor.selectAll(); QTest.keyClicks(editor, "Modbus_Laboratorio"); QTest.keyClick(editor, Key.Key_Return)
            assert dialog.isVisible() and dialog.model.visible == [1, 2]
            dialog.show_field.setCurrentIndex(0)
            dialog.view.selectAll()
            QTest.mouseClick(dialog.findChild(QPushButton, "batchNumber"), Qt.MouseButton.LeftButton)
            assert dialog.model.plan.errors == 0, dialog.model.plan.rows
            accept(dialog)
            found["closed"] = not dialog.isVisible()
        finally:
            dialog.close()
    QTimer.singleShot(0, work)
    studio.import_variables()
    assert found == {"closed": True} and studio.errors == []
    tags = studio.project.tags()
    assert [tags[n]["binding"]["address"]["offset"] for n in ("Nivel", "Caudal", "Marcha")] == [100, 102, 104]
    assert studio.dirty and studio.variable_import_draft is None
    studio.undo()
    assert studio.project.variables == before
    studio.redo()
    assert names(studio.project)[-3:] == ["Nivel", "Caudal", "Marcha"]


def test_what_was_pasted_survives_closing_and_a_refused_import(studio):
    dialog = opened(studio)
    clip(TABLE); keys(dialog.view, "Ctrl+V")
    at(dialog, 0, "name"); dialog.view.edit(dialog.view.currentIndex())
    QTest.keyClicks(dialog.view.findChild(QLineEdit), "Nivel2"); QTest.keyClick(dialog.view.findChild(QLineEdit), Key.Key_Return)
    QApplication.processEvents()
    QTest.keyClick(dialog, Key.Key_Escape)
    assert not dialog.isVisible()
    again = opened(studio)
    assert again.recovered.isVisible() and again.model.table.rows[0][0] == "Nivel2" and len(again.model.table.rows) == 3
    # Refused by the rest of the project, not by a cell: a screen uses that variable with its type.
    name = next(v["name"] for v in studio.project.variables if v["type"] in studio.project.types)
    again.load(f"Nombre\tTipo\n{name}\tint\nOtra\tint\n")
    assert not again.model.plan.errors
    before = copy.deepcopy(studio.project.variables)
    accept(again)
    assert again.isVisible() and again.validation_error.text() and studio.project.variables == before
    assert len(again.model.table.rows) == 2 and not studio.history.past
    # And the dialog goes on from there.
    again.model.edit(lambda table: table.rows.pop(0))
    accept(again)
    assert not again.isVisible() and names(studio.project)[-1] == "Otra"


def test_cells_are_copied_pasted_cleared_and_undone_with_the_keyboard(studio):
    dialog = opened(studio)
    clip(TABLE); keys(dialog.view, "Ctrl+V")
    rows = list(dialog.model.table.rows)
    at(dialog, 0, "address")
    keys(dialog.view, "Shift+Down"); keys(dialog.view, "Shift+Right"); keys(dialog.view, "Ctrl+C")
    assert QApplication.clipboard().text() == "100\tfloat32\r\n\tfloat32\r\n"
    QTest.keyClick(dialog.view, Key.Key_Delete)
    assert dialog.model.table.rows[0][3:5] == ("", "") and dialog.model.table.rows[1][3:5] == ("", "")
    keys(dialog.view, "Ctrl+Z")
    assert dialog.model.table.rows == rows
    # One value fills what is selected; a block goes on in new rows.
    clip("7"); keys(dialog.view, "Ctrl+V")
    assert [row[3:5] for row in dialog.model.table.rows[:2]] == [("7", "7")] * 2
    keys(dialog.view, "Ctrl+Z")
    at(dialog, 2, "name"); clip("X\tint\nY\tbool\nZ\tbool\n"); keys(dialog.view, "Ctrl+V")
    assert [row[0] for row in dialog.model.table.rows] == ["Nivel", "Caudal", "X", "Y", "Z"]
    keys(dialog.view, "Ctrl+Z"); keys(dialog.view, "Ctrl+Shift+Z")
    assert len(dialog.model.table.rows) == 5
    dialog.close()


def test_columns_are_assigned_by_hand(studio):
    dialog = opened(studio)
    clip("Denominación\tFormato PLC\nA\tint\n"); keys(dialog.view, "Ctrl+V")
    assert dialog.model.table.columns == ["name", ""] or dialog.model.table.columns == ["name", "type"]
    dialog.titled.setCurrentIndex(dialog.titled.findData(True))
    assert dialog.model.table.titles == ["Denominación", "Formato PLC"] and dialog.model.table.columns == ["", ""]
    assert "Falta la columna del nombre" in dialog.summary.text()
    for section, text in ((1, "Nombre"), (2, "Tipo")):
        next(a for a in dialog.column_menu(section).actions() if a.text() == text).trigger()
    assert not dialog.model.plan.errors and dialog.model.plan.rows[0].path == "A"
    dialog.close()


def test_batch_changes_and_differences_with_what_exists(studio):
    dialog = opened(studio)
    clip(TABLE); keys(dialog.view, "Ctrl+V")
    keys(dialog.view, "Ctrl+A")
    for column, value in (("connection", "Modbus_Laboratorio"), ("address", None), ("writable", "Sí"), ("link.byte_order", "CDAB")):
        if value is None:
            dialog.number()
            continue
        dialog.batch_field.setCurrentIndex(dialog.batch_field.findData(column))
        dialog.batch_value.setCurrentText(value)
        QTest.mouseClick(dialog.findChild(QPushButton, "batchApply"), Qt.MouseButton.LeftButton)
        assert dialog.view.chosen() == [0, 1, 2]
    assert not dialog.model.plan.errors, [row.issues for row in dialog.model.plan.rows]
    accept(dialog)
    tags = studio.project.tags()
    assert all(tags[n]["writable"] and tags[n]["binding"]["address"]["word_order"] == "little" for n in ("Nivel", "Caudal", "Marcha"))
    dialog = opened(studio)
    clip("Nombre\tValor inicial\nNivel\t5\nCaudal\t0\n"); keys(dialog.view, "Ctrl+V")
    assert dialog.model.index(0, 0).data() == "Cambia · Valor inicial: 0.0 → 5.0" and dialog.model.index(1, 0).data() == "Sin cambios"
    assert dialog.model.index(0, 2).data(Qt.ItemDataRole.ToolTipRole) == "Antes: 0.0"
    dialog.existing.setCurrentIndex(1)
    assert "se deja como está" in dialog.model.index(0, 0).data()
    accept(dialog)
    assert dialog.isVisible() and "no cambia nada" in dialog.validation_error.text()
    dialog.close()


def test_export_and_open_the_file_again(studio, tmp_path, monkeypatch):
    studio.project.variables[0]["description"] = "=HYPERLINK(1); «á»"
    target = tmp_path / "salida.csv"
    for chosen in (0, 1):
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(target), a[3].split(";;")[chosen]))
        export_variables(studio)
        data = target.read_bytes()
        assert data.startswith(b"\xef\xbb\xbf") and b"'=HYPERLINK" in data
        dialog = opened(studio)
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(target), ""))
        QTest.mouseClick(dialog.findChild(QPushButton, "openTable"), Qt.MouseButton.LeftButton)
        assert dialog.model.plan.rows and {row.status for row in dialog.model.plan.rows} == {SAME}
        dialog.close(); studio.variable_import_draft = None
    copy_variables(studio)
    dialog = opened(studio); keys(dialog.view, "Ctrl+V")
    assert {row.status for row in dialog.model.plan.rows} == {SAME}
    dialog.close(); studio.variable_import_draft = None
    target.write_bytes(b"PK\x03\x04....")
    dialog = opened(studio); dialog.open_file()
    assert "CSV" in dialog.details.text() and not dialog.model.table.rows
    dialog.close()


def test_the_example_of_the_guide_is_imported_as_it_says(studio):
    guide = (ROOT / "docs/STUDIO.md").read_text(encoding="utf-8")
    text = guide.split("<!-- tabla de ejemplo -->")[1].split("```")[1].removeprefix("text\n")
    def prepare():
        studio.project.connections.append(dict(id="plc", protocol="modbus_tcp", host="127.0.0.1", port=502, unit_id=1, poll_ms=500))
        studio.project.types["Motor"] = dict(marcha="bool", velocidad="float")
        studio.project.historian["files"].append(dict(id="proceso", name="Proceso", interval_ms=1000, variables=[]))
    studio.change(prepare)
    dialog = opened(studio); clip(text); keys(dialog.view, "Ctrl+V")
    assert not dialog.model.plan.errors, [row.issues for row in dialog.model.plan.rows]
    accept(dialog)
    assert not studio.errors and not dialog.isVisible(), dialog.validation_error.text()
    tags = studio.project.tags()
    assert tags["Nivel"]["binding"]["address"]["word_order"] == "little" and tags["Nivel"]["initial"] == 1.5
    assert tags["Motor1.velocidad"]["writable"] and not tags["Motor1.marcha"]["writable"]
    assert "Nivel" in studio.project.historian["files"][-1]["variables"]


def test_ten_thousand_rows_respond(studio):
    text = "Nombre\tTipo\tConexión\tDirección\tCodificación\tÁrea\n" + "".join(
        f"V{i}\tint\tModbus_Laboratorio\t{1000 + i}\tint16\tholding_registers\n" for i in range(10_000))
    dialog = opened(studio); clip(text)
    times = {}
    def measure(name, action):
        start = time.perf_counter(); action(); QApplication.processEvents(); times[name] = time.perf_counter() - start
    measure("paste", lambda: keys(dialog.view, "Ctrl+V"))
    at(dialog, 5000, "address")
    measure("write a cell", lambda: dialog.model.setData(dialog.view.currentIndex(), "x"))
    measure("scroll", lambda: dialog.view.scrollToBottom())
    measure("only problems", lambda: dialog.show_field.setCurrentIndex(PROBLEMS))
    dialog.show_field.setCurrentIndex(0)
    measure("undo", lambda: keys(dialog.view, "Ctrl+Z"))
    measure("select all", lambda: keys(dialog.view, "Ctrl+A"))
    dialog.batch_field.setCurrentIndex(dialog.batch_field.findData("writable")); dialog.batch_value.setCurrentText("Sí")
    measure("batch", dialog.apply_batch)
    measure("number", dialog.number)
    measure("import", lambda: accept(dialog))
    print({name: round(value, 3) for name, value in times.items()})
    assert not dialog.isVisible() and len(studio.project.variables) > 10_000
    assert times["write a cell"] < 1 and times["scroll"] < 0.5 and times["undo"] < 1.5 and times["paste"] < 6
