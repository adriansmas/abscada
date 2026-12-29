"""Studio in small screens, and controls that look the same in every system."""
import importlib
import os
import shutil
import tomllib
from pathlib import Path
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractScrollArea, QApplication, QComboBox, QDoubleSpinBox, QHeaderView, QLabel, QLineEdit, QListWidget, QPushButton, QToolButton,
                               QVBoxLayout, QWidget)
from abscada import theme
from abscada.dialogs import EditorDialog
from abscada.project import Project
from abscada.ui import Window
from abscada.viewer_tools import VIEWER_STYLE

ROOT = Path(__file__).resolve().parents[1]
# What a laptop of 1366 × 768 leaves to the inside of a window with the texts at 125 % and at 150 %.
SMALL, SMALLEST = (1093, 536), (911, 434)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def studio(app, tmp_path):
    shutil.copytree(ROOT / "examples/hydro", tmp_path / "hydro", ignore=shutil.ignore_patterns("runtime"))
    window = Window(Project.load(tmp_path / "hydro"))
    window.document_name = "30_grupo1"; window.render_scene(["tacometro"]); window.show()
    yield window
    window.history.reset(window.project); window.dirty = False
    window.close()


def size(window, wanted):
    window.resize(*wanted); QApplication.processEvents(); QApplication.processEvents()
    assert (window.width(), window.height()) == wanted


def cut(button):
    return button.width() < button.minimumSizeHint().width()


# --- sizes ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("wanted", [SMALL, SMALLEST])
def test_every_section_fits_with_its_commands_in_sight(studio, wanted):
    studio.mark_dirty()
    for section in ("screens", "variables", "types", "connections", "alarms", "historian", "automation", "diagnostics"):
        studio.navigate(section); size(studio, wanted)
        inside = studio.centralWidget().rect()
        for widget in studio.findChildren(QPushButton) + studio.findChildren(QToolButton) + studio.findChildren(QLineEdit):
            if not widget.isVisible() or any(isinstance(parent, QAbstractScrollArea) for parent in ancestors(widget)) or not studio.centralWidget().isAncestorOf(widget):
                continue
            place = widget.rect().translated(widget.mapTo(studio.centralWidget(), widget.rect().topLeft()))
            assert inside.contains(place), (section, widget, place)
            if isinstance(widget, QPushButton):
                assert not cut(widget), (section, widget.text())
        rail = studio.section_rail
        assert rail.viewport().rect().contains(rail.visualItemRect(rail.item(rail.count() - 1)))
    studio.navigate("screens"); QApplication.processEvents()
    assert studio.view.viewport().width() > 200 and studio.navigation.height() >= 70 and studio.toolbox.height() >= 70
    assert studio.inspector.horizontalScrollBar().maximum() == 0


def ancestors(widget):
    while widget.parentWidget() is not None:
        widget = widget.parentWidget()
        yield widget


def test_the_header_gives_up_room_in_order_and_takes_it_back(studio):
    full = "● Cambios sin guardar · Guardar (Ctrl+S)"
    studio.mark_dirty(); size(studio, (1600, 800))
    assert studio.unsaved_label.text() == full and studio.mode_label.isVisible() and studio.snap_action.text() == "Ajustar a cuadrícula"
    size(studio, SMALLEST)
    assert studio.unsaved_label.text() == "● Guardar" and not studio.mode_label.isVisible() and studio.snap_action.text() == "Cuadrícula"
    assert studio.unsaved_label.toolTip() and studio.snap_action.toolTip() == "Ajustar a cuadrícula"
    studio.dirty = False; QApplication.processEvents()
    assert not studio.unsaved_label.isVisible()
    studio.dirty = True
    size(studio, (1600, 800))
    assert studio.unsaved_label.text() == full and studio.mode_label.isVisible() and all(b.isVisible() for b in studio.canvas_buttons)


def test_a_long_reason_does_not_push_the_buttons_out(studio):
    size(studio, SMALLEST)
    draft = studio.type_draft
    draft.typed = lambda: {"type": "x"}; draft.reason = "un motivo largo " * 20
    studio.drafts.pending = lambda *a: [draft]
    studio.update_draft_label(); QApplication.processEvents()
    assert studio.draft_label.text() == "✎ Texto sin confirmar" and draft.reason in studio.draft_label.toolTip()
    assert studio.header.rect().contains(studio.run_button.geometry())
    del studio.drafts.pending, draft.typed
    draft.reason = ""


def test_the_first_steps_are_whole_or_scroll(studio, tmp_path):
    empty = Project(tmp_path / "n", dict(schema_version=1, name="N", startup_screen="main"), {}, [], [],
                    {"main": dict(width=800, height=600, elements=[])}, {}, manifest_file="n.abscada")
    empty.save(); studio.dirty = False
    studio.open_project(str(empty.manifest_path))
    for wanted in (SMALL, SMALLEST):
        size(studio, wanted); QApplication.processEvents()
        assert studio.first_steps.isVisible() and studio.view.height() >= 100
        for label in studio.first_steps.findChildren(QLabel):
            assert not label.wordWrap() or label.height() >= label.heightForWidth(label.width()), label.text()


def test_a_narrow_list_scrolls_instead_of_hiding_a_column(studio):
    studio.navigate("variables"); size(studio, SMALLEST)
    assert studio.table.columnWidth(0) >= 190 and studio.table.horizontalScrollBar().maximum() > 0
    size(studio, (1800, 800))
    assert studio.table.horizontalScrollBar().maximum() == 0 and studio.table.columnWidth(0) > 300
    # Resized by Qt with the others: from Python they would all be measured twice for each new variable.
    assert studio.table.header().sectionResizeMode(0) == QHeaderView.ResizeMode.Stretch
    studio.navigate("connections"); size(studio, SMALLEST)
    header = studio.connections_table.horizontalHeader()
    assert all(header.sectionSize(i) >= header.sectionSizeHint(i) for i in range(header.count()))


def test_a_dialog_is_never_larger_than_the_screen(app):
    class Tall(EditorDialog):
        def room(self):
            return QSize(500, 300)
    dialog = Tall()
    layout = QVBoxLayout(dialog); listed = QListWidget(); layout.addWidget(listed); layout.addWidget(QLineEdit())
    dialog.resize(900, 1200); dialog.show(); QApplication.processEvents()
    assert dialog.size() == QSize(500, 300)
    def refuse():
        raise ValueError("un motivo muy largo " * 60)
    dialog.validator = refuse; dialog.accept(); QApplication.processEvents()
    assert dialog.height() <= 300 and dialog.validation_error.isVisible()
    dialog.close()
    plain = EditorDialog(); available = plain.screen().availableSize()
    plain.resize(available * 2); plain.show(); QApplication.processEvents()
    assert plain.width() < available.width() and plain.height() < available.height()
    plain.close()


def first(studio, kind):
    return next(e for screen in studio.project.screens.values() for e in screen["elements"] if e["kind"] == kind)


def opened(name):
    """An entry of the table below for a dialog that is a class of ``abscada``."""
    module, cls = name.split(".")
    return getattr(importlib.import_module("abscada." + module), cls)


DIALOGS = dict(
    alarm=lambda s: s.operational_editor.alarm_definitions.edit(s.project.alarms["items"][0]),
    recording=lambda s: s.operational_editor.logs.edit(s.project.historian["files"][0]),
    alarm_view=lambda s: s.operational_editor.edit_alarm_view(next(iter(s.project.alarm_views))),
    trend=lambda s: s.operational_editor.edit_trend(next(iter(s.project.trends))),
    users=lambda s: importlib.import_module("abscada.security_editor").edit_security(s),
    first_users=lambda s: opened("first_users.FirstUsersDialog")(s, s.project).exec(),
    opcua=lambda s: importlib.import_module("abscada.security_editor").edit_opcua_server(s),
    settings=lambda s: importlib.import_module("abscada.project_settings").edit_project_settings(s),
    libraries=lambda s: opened("library_editor.LibraryDialog")(s).exec(),
    start=lambda s: opened("start_dialog.StartDialog")().exec(),
    connection=lambda s: s.connection_form(None),
    variable=lambda s: s.tag_form(next(iter(s.index.tags()))),
    import_table=lambda s: opened("variable_import_dialog.VariableImportDialog")(s).exec(),
    import_tia=lambda s: opened("tia_import_dialog.TiaImportDialog")(s).exec(),
    dynamic_lamp=lambda s: opened("dynamic_editor.DynamicDialog")(s, first(s, "lamp")).exec(),
    dynamic_text=lambda s: opened("dynamic_editor.DynamicDialog")(s, first(s, "text")).exec(),
    actions=lambda s: opened("button_actions_editor.ButtonActionsDialog")(s, first(s, "button")).exec(),
)


@pytest.mark.parametrize("name", DIALOGS)
def test_the_dialogs_fit_in_a_laptop_with_large_texts(studio, name):
    """1366 × 768 at 150 % without the bar of the system, and no text is squeezed."""
    seen = []
    def look():
        dialog = QApplication.activeModalWidget()
        dialog.resize(895, 464); QApplication.processEvents()
        squeezed = [label.text() for label in dialog.findChildren(QLabel)
                    if label.isVisible() and label.wordWrap() and label.height() < label.heightForWidth(label.width())]
        seen.append((QWidget.size(dialog), squeezed))
        dialog.reject()
    QTimer.singleShot(0, look)
    DIALOGS[name](studio)
    assert seen == [(QSize(895, 464), [])]


# --- look ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("sheet", [theme.STYLE, theme.STYLE + theme.STUDIO_STYLE, VIEWER_STYLE], ids=["runtime", "studio", "viewer"])
def test_no_control_is_left_half_drawn(app, sheet):
    """Without a definition of all their parts Qt draws black edges in lists, numbers and scroll bars."""
    theme.prepare_application()
    window = QWidget(); window.setStyleSheet(sheet); layout = QVBoxLayout(window)
    combo, number, listed = QComboBox(), QDoubleSpinBox(), QListWidget()
    listed.setObjectName("toolbox"); listed.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
    listed.addItems([" "] * 60)
    for widget in (combo, number, listed):
        layout.addWidget(widget)
    window.resize(300, 300); window.show(); listed.setFocus(); QApplication.processEvents()
    for widget in (combo, number, listed.verticalScrollBar(), listed.horizontalScrollBar()):
        image = window.grab(widget.rect().translated(widget.mapTo(window, widget.rect().topLeft()))).toImage()
        if widget is number:
            image = image.copy(image.width() - 20, 0, 20, image.height())       # without its digits
        dark = sum(QColor(image.pixel(x, y)).lightness() < 60 for x in range(image.width()) for y in range(image.height()))
        assert dark == 0, type(widget).__name__
    window.close()


def test_the_look_does_not_depend_on_the_system(app):
    theme.prepare_application()
    assert app.style().name().casefold() == "fusion" or app.style().metaObject().className() == "QFusionStyle"
    palette = app.palette()
    assert palette.base().color() == QColor("#ffffff") and palette.text().color().lightness() < 100


def test_the_images_of_the_style_exist_and_are_delivered():
    import re
    used = {Path(path) for path in re.findall(r'url\("([^"]+)"\)', theme.STYLE + theme.STUDIO_STYLE)} | {theme.ICONS / "search.svg"}
    assert len(used) >= 5 and all(path.is_file() for path in used)
    package = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]["package-data"]["abscada"]
    assert "icons/*.svg" in package
    assert '"abscada/icons"' in (ROOT / "packaging/abscada.spec").read_text(encoding="utf-8")


def test_the_cursor_of_a_search_goes_after_the_magnifying_glass(studio):
    for field in (studio.filter, studio.tool_search):
        assert "🔍" not in field.placeholderText()
    studio.navigate("variables"); QApplication.processEvents()
    glass = [b for b in studio.filter.findChildren(QToolButton) if b.isVisible() and b.x() < 20]
    assert glass and studio.filter.cursorRect().center().x() >= glass[0].geometry().right()
