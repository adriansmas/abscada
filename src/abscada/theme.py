"""Shared visual language for engineering and operation windows."""
from pathlib import Path
import os
import re
import sys
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPalette
from PySide6.QtCore import QTranslator, QLibraryInfo
from PySide6.QtWidgets import QApplication, QLineEdit


def search_field(placeholder):
    """A field that filters what is seen, with a magnifying glass where one types after it."""
    field = QLineEdit()
    field.setPlaceholderText(placeholder)
    field.setClearButtonEnabled(True)
    field.addAction(QIcon(str(ICONS / "search.svg")), QLineEdit.ActionPosition.LeadingPosition)
    return field


def breakable(text):
    """A name or a path that goes on in the next line, although it has no spaces."""
    return re.sub(r"([_./\\-])", "\\1\u200b", text)


def light_palette():
    """The colours of what the style sheet leaves to the style (arrows, scroll bars, disabled texts).
    Those of the desktop would mix a dark theme with our white backgrounds."""
    Role, Group = QPalette.ColorRole, QPalette.ColorGroup
    palette = QPalette(QColor("#eef1f5"))
    for role, color in ((Role.Window, "#f3f5f8"), (Role.Base, "#ffffff"), (Role.AlternateBase, "#f8fafc"), (Role.Button, "#eef1f5"),
                        (Role.WindowText, "#263449"), (Role.Text, "#263449"), (Role.ButtonText, "#263449"), (Role.PlaceholderText, "#8b98a9"),
                        (Role.ToolTipBase, "#ffffff"), (Role.ToolTipText, "#263449"), (Role.Highlight, "#b9dce6"), (Role.HighlightedText, "#17273d"),
                        (Role.Link, "#1769aa")):
        palette.setColor(role, QColor(color))
    for role in (Role.WindowText, Role.Text, Role.ButtonText):
        palette.setColor(Group.Disabled, role, QColor("#99a4b2"))
    return palette


def prepare_application():
    """What every window needs from the application, once; returns the font of the windows.

    The style is always Fusion: it is the same in every system, and the parts that the style sheet
    does not draw (the buttons of lists and numbers, scroll bars) match the rest."""
    app = QApplication.instance()
    if app and not hasattr(app, "abscada_prepared"):
        app.abscada_prepared = True
        app.setStyle("Fusion")
        app.setPalette(light_palette())
        app.spanish_translator = QTranslator(app)
        if app.spanish_translator.load("qtbase_es", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
            app.installTranslator(app.spanish_translator)
    if not QFontDatabase.families():
        directory = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        for filename in ("segoeui.ttf", "segoeuib.ttf", "seguisym.ttf"):
            if (directory / filename).exists():
                QFontDatabase.addApplicationFont(str(directory / filename))
    return QFont("Segoe UI" if sys.platform == "win32" else "DejaVu Sans", 10)


ICONS = Path(__file__).with_name("icons")

# A list or a number field with a border of ours loses the native drawing of its buttons, and so do
# the scroll bars inside something transparent: Qt draws them then as in Windows 95, in every
# system. All their parts are defined here, for the windows and for the viewers.
CONTROLS = """
QComboBox::drop-down, QDateTimeEdit::drop-down { subcontrol-origin: border; subcontrol-position: center right; width: 20px; border: none; }
QComboBox::down-arrow, QDateTimeEdit::down-arrow { image: url("@/down.svg"); width: 10px; height: 10px; }
QComboBox::down-arrow:disabled, QDateTimeEdit::down-arrow:disabled { image: url("@/down-disabled.svg"); }
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button { subcontrol-origin: border; width: 18px; border: none; background: transparent; }
QAbstractSpinBox::up-button { subcontrol-position: top right; margin-top: 1px; }
QAbstractSpinBox::down-button { subcontrol-position: bottom right; margin-bottom: 1px; }
QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover { background: #e6edf5; }
QAbstractSpinBox::up-arrow { image: url("@/up.svg"); width: 8px; height: 8px; }
QAbstractSpinBox::down-arrow { image: url("@/down.svg"); width: 8px; height: 8px; }
QAbstractSpinBox::up-arrow:disabled, QAbstractSpinBox::up-arrow:off { image: url("@/up-disabled.svg"); }
QAbstractSpinBox::down-arrow:disabled, QAbstractSpinBox::down-arrow:off { image: url("@/down-disabled.svg"); }
QScrollBar { background: transparent; border: none; margin: 0; }
QScrollBar:vertical { width: 12px; }
QScrollBar:horizontal { height: 12px; }
QScrollBar::handle { background: #c3ccd7; border-radius: 4px; margin: 2px; }
QScrollBar::handle:vertical { min-height: 26px; }
QScrollBar::handle:horizontal { min-width: 26px; }
QScrollBar::handle:hover, QScrollBar::handle:pressed { background: #9caabb; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; border: none; background: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
QAbstractScrollArea::corner { background: transparent; border: none; }
""".replace("@", ICONS.as_posix())

STYLE = """
QWidget { color: #263449; font-size: 13px; }
QMainWindow, QDialog { background: #f3f5f8; }
QWidget#sidebar { background: #142237; }
QWidget#sidebar QLabel { color: #a5b4c8; }
QWidget#sidebar QLabel#brand { color: white; font-size: 24px; font-weight: 700; }
QLabel#pageTitle { font-size: 23px; font-weight: 700; color: #17273d; }
QLabel#sectionTitle { font-weight: 600; color: #506176; font-size: 11px; }
QLabel#muted { color: #738197; }
QLabel#designBadge { background: #e1eaf8; color: #315a92; border-radius: 5px; padding: 5px 10px; font-weight: 600; }
QLabel#runtimeBadge { background: #d9f5e8; color: #13714b; border-radius: 5px; padding: 5px 10px; font-weight: 600; }
QFrame#panel { background: white; border: 1px solid #dee5ed; border-radius: 7px; }
QWidget#inspector, QWidget#resources { background: white; }
QPushButton { background: white; border: 1px solid #d3dce7; padding: 7px 12px; border-radius: 5px; font-weight: 500; }
QPushButton:hover { background: #edf3fa; border-color: #a4b6ce; }
QPushButton:pressed { background: #dfe9f5; }
QLineEdit:disabled, QComboBox:disabled, QAbstractSpinBox:disabled { color: #99a4b2; background: #f5f7fa; }
QLabel:disabled, QCheckBox:disabled, QListWidget:disabled, QTreeView:disabled { color: #99a4b2; }
QPushButton:disabled { color: #99a4b2; background: #f5f7fa; border-color: #e5eaf0; }
QPushButton#primary { background: #147d75; border-color: #147d75; color: white; font-weight: 600; }
QPushButton#primary:hover { background: #0f6963; }
QPushButton#danger { color: #b54747; }
QPushButton#nav { background: transparent; border: none; color: #b5c2d3; text-align: left; padding: 12px; border-radius: 5px; }
QPushButton#nav:checked { background: #293e59; color: white; }
QPushButton#nav:hover { background: #21344c; color: white; }
QPushButton#nav:disabled { color: #6e8099; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox { background: white; border: 1px solid #d3dce7; border-radius: 4px; padding: 5px; min-height: 20px; selection-background-color: #d5e9f8; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus { border-color: #3b8fba; }
QComboBox QAbstractItemView { background: white; selection-background-color: #e0edf8; selection-color: #17273d; }
%(controls)s
QPlainTextEdit { background: white; border: 1px solid #dce3ec; padding: 6px; selection-background-color: #d5e9f8; }
QListWidget, QTreeView { background: white; border: none; outline: none; }
QListWidget::item, QTreeView::item { padding: 7px; border-radius: 4px; }
QListWidget::item:selected, QTreeView::item:selected { background: #e4f1f5; color: #12696e; }
QListWidget::item:hover, QTreeView::item:hover { background: #f1f5f9; }
QListWidget#toolbox::item { background: #f6f8fb; border: 1px solid #e0e7ef; padding: 9px; margin: 3px; }
QListWidget#toolbox::item:selected { background: #dff1f0; border-color: #65b1aa; }
QTableWidget { background: white; alternate-background-color: #f8fafc; border: 1px solid #e0e6ee; gridline-color: #edf1f6; selection-background-color: #e1eef8; selection-color: #1c3b59; outline: none; }
QHeaderView::section { background: #f4f7fa; color: #627289; border: none; border-bottom: 1px solid #dfe5ec; padding: 10px; font-weight: 600; }
QToolBar { background: white; border: none; border-bottom: 1px solid #dde4ed; spacing: 8px; padding: 9px; }
QToolButton { padding: 6px 10px; border-radius: 4px; }
QToolButton:hover { background: #eef3f8; }
QToolButton:checked { background: #e0edf8; }
QStatusBar { background: white; border-top: 1px solid #dfe5ed; color: #6c7c90; }
QSplitter::handle { background: #e4e9f0; width: 1px; }
QScrollArea { border: none; background: transparent; }
QGroupBox { font-weight: 600; border: 1px solid #e1e7ef; border-radius: 5px; margin-top: 12px; padding-top: 12px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QDialogButtonBox QPushButton { min-width: 70px; }
""".replace("%(controls)s", CONTROLS)

STUDIO_STYLE = """
QListWidget#toolbox { font-size: 12px; }
QListWidget#toolbox::item { padding: 4px; margin: 2px; }
QLabel#pageTitle { font-size: 20px; }
QWidget#sidebar QLabel#brand { font-size: 21px; }
QPushButton#nav { padding: 8px; }
QToolBar { padding: 5px; spacing: 5px; }
QToolButton { padding: 4px 8px; }
QToolButton[popupMode="2"] { padding-right: 20px; }
QToolButton::menu-indicator { image: url("@/down.svg"); width: 10px; height: 10px; subcontrol-origin: border; subcontrol-position: center right; right: 6px; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox { padding: 3px; min-height: 18px; }
QPushButton { padding: 5px 9px; }
QWidget#resources QPushButton { padding: 4px 5px; font-size: 12px; }
QGroupBox { margin-top: 9px; padding-top: 8px; }
""".replace("@", ICONS.as_posix())

STUDIO_STYLE += """
QMainWindow { background: #e9edf2; }
QWidget#resources { border-right: 1px solid #d5dde6; background: #f8fafc; }
QLabel#projectName { font-size: 14px; font-weight: 600; color: #23374b; padding-bottom: 6px; }
QListWidget#toolbox { background: transparent; font-size: 11px; }
QListWidget#toolbox::item { background: transparent; border: 1px solid transparent; padding: 1px; margin: 1px; border-radius: 3px; }
QListWidget#toolbox::item:hover { background: #e8eef5; border-color: #d5e0eb; }
QListWidget#toolbox::item:selected { background: #dbeceb; border-color: #7faea9; }
QTreeView::item { padding: 5px 3px; border-radius: 2px; }
QTreeView { alternate-background-color: #eff4f9; }
QTreeView::item:hover { background: #e2ecf5; }
QTreeView::item:selected, QTreeView::item:selected:active, QTreeView::item:selected:!active { background: #b9dce6; color: #08444a; }
QTabWidget::pane { border: 1px solid #dae2eb; background: white; }
QTabBar::tab { background: #edf1f6; padding: 7px 12px; border-bottom: 2px solid transparent; }
QTabBar::tab:selected { background: white; border-bottom-color: #147d75; }
QLabel#pageTitle { font-size: 17px; }
QGroupBox { border-radius: 3px; }
QMenuBar { background: white; border-bottom: 1px solid #e3e8ef; padding: 2px 4px; }
QMenuBar::item { padding: 5px 10px; border-radius: 4px; }
QMenuBar::item:selected { background: #eef3f8; }
QMenu { background: white; border: 1px solid #d3dce7; padding: 4px; }
QMenu::item { padding: 6px 22px 6px 14px; border-radius: 3px; }
QMenu::item:selected { background: #e4f1f5; color: #12696e; }
QMenu::separator { height: 1px; background: #e3e8ef; margin: 4px 8px; }
QListWidget#sectionRail { background: #142237; border: none; padding-top: 6px; font-size: 11px; }
QListWidget#sectionRail::item { color: #b5c2d3; padding: 4px 0; margin: 2px 4px; border-radius: 6px; }
QListWidget#sectionRail::item:hover { background: #21344c; color: white; }
QListWidget#sectionRail::item:selected { background: #2b4d6b; color: white; }
QWidget#canvasBar { background: white; border: 1px solid #dae2eb; border-radius: 4px; }
QPushButton#unsavedBadge { background: #fff4e0; color: #8a5200; border: 1px solid #f0c987; border-radius: 5px; padding: 4px 10px; font-weight: 600; }
QPushButton#unsavedBadge:hover { background: #ffe9c2; }
QPushButton#draftBadge { background: #e8f1fb; color: #23507c; border: 1px solid #a9c8e6; border-radius: 5px; padding: 4px 10px; font-weight: 600; }
QPushButton#draftBadge[refused="true"] { background: #fdeaea; color: #9c2f2f; border-color: #e6a9a9; }
QLabel#filterNotice { background: #fff8e6; border: 1px solid #f0d9a0; border-radius: 4px; padding: 6px 10px; color: #6b4b00; }
QLineEdit#searchField { border-radius: 14px; padding: 4px 10px; background: #f6f8fb; }
QToolButton#linkButton { color: #506176; font-size: 12px; }
"""
