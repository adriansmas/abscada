"""Widths of the columns of a list: one takes the room the others leave, and never disappears."""
import json
from PySide6.QtCore import QEvent, QObject, QSettings
from PySide6.QtWidgets import QHeaderView
from shiboken6 import isValid


class SpareWidth(QObject):
    """What is left over goes to the ``main`` column, which always keeps a readable minimum: without
    room the list scrolls sideways."""
    by_hand = False       # whether the user may size it

    def __init__(self, view, header, main, minimum=240):
        super().__init__(view)
        self.view, self.header, self.main, self.minimum = view, header, main, minimum
        self.busy = False
        header.setStretchLastSection(False)
        header.setSectionResizeMode(main, QHeaderView.ResizeMode.Interactive)
        header.sectionResized.connect(self.resized)
        view.viewport().installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize:
            self.fit()
        return False

    def fit(self):
        if self.busy or not isValid(self.header):       # a list that closes loses its header first
            return
        self.busy = True
        rest = sum(self.header.sectionSize(column) for column in range(self.header.count()) if column != self.main)
        room = self.view.viewport().width() - rest
        # Qt gives it the room in the same pass that measures the others: resizing it from here
        # makes it measure them again, which shows in a long list.
        mode = QHeaderView.ResizeMode.Stretch if room >= self.minimum and not self.by_hand else QHeaderView.ResizeMode.Interactive
        if self.header.sectionResizeMode(self.main) != mode:
            self.header.setSectionResizeMode(self.main, mode)
        if mode != QHeaderView.ResizeMode.Stretch:
            self.header.resizeSection(self.main, max(self.minimum, room))
        self.busy = False

    def resized(self, column, before, width):
        self.fit()


class ColumnWidths(SpareWidth):
    """Columns that the user sizes and that keep their size from one day to the next. ``name``
    identifies the list in the preferences and ``keys`` its columns."""
    USUAL, by_hand = 220, True

    def __init__(self, table, name, keys, main):
        super().__init__(table, table.horizontalHeader(), keys.index(main))
        self.table, self.setting, self.keys = table, "columns/" + name, keys
        try:
            stored = json.loads(QSettings("abSCADA", "Studio").value(self.setting, "{}"))
            self.widths = {key: int(width) for key, width in stored.items() if key in keys and 20 <= int(width) <= 4000}
        except (ValueError, TypeError, AttributeError):
            self.widths = {}
        self.minimum = self.widths.get(main, self.minimum)
        self.measured = False
        self.header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.header.setResizeContentsPrecision(50)

    def measure(self):
        """Usual widths from the content, once there is some."""
        if self.measured or not self.table.rowCount():
            return
        self.measured = self.busy = True
        for column, key in enumerate(self.keys):
            if column != self.main:
                self.table.resizeColumnToContents(column)
                self.table.setColumnWidth(column, self.widths.get(key) or min(self.USUAL, self.table.columnWidth(column) + 12))
        self.busy = False
        self.fit()

    def resized(self, column, before, width):
        if self.busy:
            return
        self.widths[self.keys[column]] = width
        QSettings("abSCADA", "Studio").setValue(self.setting, json.dumps(self.widths))
        if column == self.main:
            self.minimum = width
        else:
            self.fit()
