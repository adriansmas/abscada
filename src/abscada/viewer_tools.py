"""What the alarm and trend viewers share: queries, dates, exports, texts and their look."""
import csv
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from PySide6.QtCore import Qt, QDateTime, QTimer
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QDateTimeEdit, QFileDialog, QLabel, QMessageBox, QSizePolicy, QWidget
from .i18n import tr
from .local_time import local_time
from .project_languages import default_language
from .table_text import protect
from .theme import CONTROLS, prepare_application

READERS = ThreadPoolExecutor(max_workers=3, thread_name_prefix="abscada-query")
COMMANDS = ThreadPoolExecutor(max_workers=1, thread_name_prefix="abscada-operator")

# A viewer looks the same wherever it is: on a screen in operation and in its picture in Studio.
# It is compact because it shares the screen with the process.
VIEWER_STYLE = CONTROLS + """
QWidget { color: #263449; font-size: 12px; }
QWidget#viewer { background: #f3f5f8; border: 1px solid #d3dce7; }
QPushButton, QToolButton { background: white; border: 1px solid #c4d0dd; border-radius: 4px; padding: 3px 8px; margin: 0; font-weight: 400; }
QToolButton::menu-indicator { image: none; }
QPushButton:hover, QToolButton:hover { background: #edf3fa; }
QPushButton:focus, QToolButton:focus { border: 1px solid #147d75; }
QToolButton:checked { background: #dcebf0; border-color: #7fa9b8; }
QPushButton:disabled { color: #8a96a5; background: #f1f4f7; border-color: #dfe5ec; }
QLineEdit, QComboBox, QAbstractSpinBox { background: white; border: 1px solid #c4d0dd; border-radius: 4px; padding: 3px 5px; }
QComboBox, QAbstractSpinBox { padding-right: 20px; }
QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus { border-color: #147d75; }
QTableView { background: white; alternate-background-color: #f8fafc; border: 1px solid #d3dce7; gridline-color: #edf1f6;
  selection-background-color: #cfe3f3; selection-color: #17273d; }
QHeaderView::section { background: #eef2f6; color: #44546a; border: none; border-right: 1px solid #dfe5ec; border-bottom: 1px solid #d3dce7;
  padding: 4px 6px; font-weight: 600; }
QScrollArea, QScrollArea > QWidget > QWidget { border: none; background: transparent; }
QLabel#warning { color: #8a3d00; font-weight: 600; }
"""


def stamp(value):
    return local_time(value).strftime("%d/%m/%Y %H:%M:%S.%f")[:-3] if value is not None else "—"


def utc(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value is not None else ""


def quality_text(quality):
    return {"good": tr("Buena"), "bad": tr("Mala"), "uncertain": tr("Incierta")}.get(quality, quality)


def date_edit(seconds):
    widget = QDateTimeEdit(QDateTime.fromMSecsSinceEpoch(int(seconds * 1000)))
    widget.setDisplayFormat("dd/MM/yyyy HH:mm:ss")
    widget.setCalendarPopup(True)
    return widget


def seconds_of(widget):
    return widget.dateTime().toMSecsSinceEpoch() / 1000


def write_csv(path, rows, columns):
    with open(path, "w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(columns)
        for row in rows:       # a message or a comment is a text, never a formula of the spreadsheet
            cells = (row.get(key, "") for key in columns)
            writer.writerow([protect(cell) if isinstance(cell, str) else cell for cell in cells])


def ask_csv_path(parent, filename):
    path, _ = QFileDialog.getSaveFileName(parent, tr("Exportar CSV"), filename, tr("CSV (*.csv)"))
    return path


def csv_export(parent, rows, columns, filename):
    path = ask_csv_path(parent, filename)
    if not path:
        return
    try:
        write_csv(path, rows, columns)
    except OSError as exc:
        QMessageBox.warning(parent, tr("Exportación"), str(exc))


class ElidedLabel(QLabel):
    """One line that never asks for more width than there is; the whole text is in its tooltip."""
    def __init__(self, text=""):
        super().__init__(text)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def setText(self, text):
        if text != self.text():
            super().setText(text)
            self.setToolTip(text)

    def paintEvent(self, event):
        painter = QPainter(self)
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        painter.end()


class Viewer(QWidget):
    """A viewer on a screen of operation (``runtime``), over an archive alone, or an ``example``:
    the same controls filled with sample data for Studio to draw, in the language ``example``
    names. An example asks nobody.

    Closing it is final: its clock stops and ``release`` gives back what it was using. The same
    happens if Qt destroys it without closing it first, as when its screen changes."""
    POLL_MS = 200

    def __init__(self, project, runtime=None, example=None):
        super().__init__()
        self.setObjectName("viewer")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFont(prepare_application())
        self.setStyleSheet(VIEWER_STYLE)
        self.project, self.runtime, self.example = project, runtime, example
        self.closed = False
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)

    def language(self):
        return self.runtime.language if self.runtime else self.example or default_language(self.project)

    def begin(self):
        if not self.example:
            self.timer.start(self.POLL_MS)

    def poll(self):
        raise NotImplementedError

    def release(self):
        pass

    def closeEvent(self, event):
        if not self.closed:
            self.closed = True
            self.timer.stop()
            self.release()
        super().closeEvent(event)
