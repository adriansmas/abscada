"""Choosing variables: the only picker for recordings, trend curves and alarms.

``TagPicker`` is the variable list of Studio (``variable_tree.VariableModel``) with filters and,
to choose several, a box in each row. Marking a folder, a structure or an array marks what is seen
of it. What is chosen does not depend on the filter: the summary says how much it hides.

``TagField`` is a line to write one path, with a button that opens the picker.
"""
from PySide6.QtCore import QStringListModel, Qt, QTimer, Signal
from PySide6.QtWidgets import (QComboBox, QCompleter, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QTreeView,
                               QVBoxLayout, QWidget)

from . import recording
from .dialogs import EditorDialog
from .i18n import tr
from .structures import PRIMITIVES, root as root_of, segments
from .variable_tree import ACCESS, FOLDER_ROW, INITIAL, LINK, NAME, RECORDING, VariableModel

LINKED, LOCAL, RECORDED, UNRECORDED = "\0linked", "\0local", "\0recorded", "\0unrecorded"
# Opening every branch of a longer result takes longer than looking for the branch.
OPEN_ALL = 400


class PickerModel(VariableModel):
    """The query is ``(text, connection, kind, recording)``; the last three may be None."""
    chosenChanged = Signal()

    def __init__(self, studio, kinds, several, excluded=()):
        super().__init__(studio)
        self.kinds, self.several, self.excluded = frozenset(kinds or PRIMITIVES), several, frozenset(excluded)
        self.chosen = {}          # path -> None, in the order they were chosen
        self.under = {}           # row -> the leaves seen in it
        self._states = {}

    def filtered(self, query):
        text, connection, kind, record = query
        index = self.host.index
        tags, recordings = index.tags(), index.recordings()
        paths = [path for found in index.matching(text).values() for path in found] if text else tags
        def passes(path):
            tag = tags[path]
            if tag["type"] not in self.kinds or path in self.excluded or kind is not None and tag["type"] != kind:
                return False
            if connection is not None:
                link = tag.get("binding", {}).get("connection")
                if (link is None) if connection == LINKED else (link is not None) if connection == LOCAL else link != connection:
                    return False
            if record is not None:
                file = recordings.get(path)
                return file is not None if record == RECORDED else file is None if record == UNRECORDED else file == record
            return True
        return [path for path in paths if passes(path)]

    def sync(self, query, types_changed=False):
        result = super().sync(query, types_changed)
        folders = {variable["name"]: variable.get("folder", "") for variable in self.host.project.variables}
        self.under, self._states = {}, {}
        tags = self.host.index.tags()
        for path in filter(tags.__contains__, self.matches):
            for _, level in segments(path):
                self.under.setdefault(level, []).append(path)
            folder = folders[root_of(path)]
            while folder:
                self.under.setdefault(FOLDER_ROW + folder, []).append(path)
                folder = folder.rpartition("/")[0]
        return result

    # --- boxes ------------------------------------------------------------------------------------------

    def state(self, key):
        if key not in self._states:
            leaves = self.under.get(key, ())
            count = sum(path in self.chosen for path in leaves)
            self._states[key] = (Qt.CheckState.Unchecked if not count else Qt.CheckState.Checked if count == len(leaves) else Qt.CheckState.PartiallyChecked)
        return self._states[key]

    def mark(self, keys, on):
        for key in keys:
            for path in self.under.get(key, ()):
                if on:
                    self.chosen[path] = None
                else:
                    self.chosen.pop(path, None)
        self.touched()

    def choose(self, paths):
        """Exactly these, seen or not."""
        self.chosen = dict.fromkeys(paths)
        self.touched()

    def touched(self):
        self._states = {}
        self.chosenChanged.emit()

    def flags(self, index):
        flags = super().flags(index)
        return flags | Qt.ItemFlag.ItemIsUserCheckable if self.several and index.isValid() and index.column() == NAME else flags

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.CheckStateRole and self.several and index.isValid() and index.column() == NAME:
            return self.state(self.node(index).key)
        return super().data(index, role)

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.CheckStateRole:
            return False
        key = self.node(index).key
        self.mark([key], self.state(key) != Qt.CheckState.Checked)
        return True

    def text(self, node, column):
        if column == RECORDING and node.kind in PRIMITIVES:
            return recording.describe(self.host.project, self.host.index.recordings().get(node.key))
        return super().text(node, column)


class PickerView(QTreeView):
    """Space marks every selected row at once."""
    def keyPressEvent(self, event):
        model = self.model()
        if event.key() == Qt.Key.Key_Space and model.several:
            keys = [model.node(index).key for index in self.selectionModel().selectedRows()]
            if keys:
                model.mark(keys, any(model.state(key) != Qt.CheckState.Checked for key in keys))
            return
        super().keyPressEvent(event)


class TagPicker(QWidget):
    """``chosen()`` gives the paths. ``note(paths)`` may add a line to the summary."""
    changed = Signal()
    accepted = Signal()       # double click or Enter on a variable, when choosing only one

    def __init__(self, studio, chosen=(), kinds=None, several=True, excluded=(), note=None):
        super().__init__()
        self.studio, self.note = studio, note
        self.model = PickerModel(studio, kinds, several, excluded)
        self.model.setParent(self)
        layout = QVBoxLayout(self); layout.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit(); self.search.setObjectName("pickerSearch"); self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText(tr("🔍 Buscar por ruta, tipo, conexión o dirección"))
        layout.addWidget(self.search)
        project, filters = studio.project, QHBoxLayout()
        def combo(name, options):
            widget = QComboBox(); widget.setObjectName(name)
            for text, data in options:
                widget.addItem(text, data)
            widget.currentIndexChanged.connect(self.refresh)
            filters.addWidget(widget, 1)
            return widget
        self.connection = combo("pickerConnection", [(tr("Cualquier conexión"), None), (tr("Enlazadas"), LINKED), (tr("Locales, sin enlace"), LOCAL),
                                                     *((c["id"], c["id"]) for c in project.connections)])
        self.kind = combo("pickerKind", [(tr("Cualquier tipo"), None), *((kind, kind) for kind in ("bool", "int", "float", "string") if kind in self.model.kinds)])
        self.recording = combo("pickerRecording", [(tr("Con o sin registro"), None), (tr("Con registro"), RECORDED), (tr("Solo tiempo real"), UNRECORDED),
                                                   *((file["name"], file["id"]) for file in recording.files(project))])
        layout.addLayout(filters)
        self.view = PickerView(); self.view.setObjectName("pickerView")
        self.view.setModel(self.model)
        self.view.setUniformRowHeights(True); self.view.setAlternatingRowColors(True); self.view.setIndentation(18)
        self.view.setSelectionMode(QTreeView.SelectionMode.ExtendedSelection if several else QTreeView.SelectionMode.SingleSelection)
        self.view.setMinimumHeight(180)
        header = self.view.header()
        header.setResizeContentsPrecision(30); header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(NAME, QHeaderView.ResizeMode.Stretch)
        for column in (INITIAL, ACCESS, LINK):
            self.view.setColumnHidden(column, True)
        layout.addWidget(self.view, 1)
        foot = QGridLayout(); foot.setColumnStretch(0, 1)
        self.summary = QLabel(); self.summary.setObjectName("pickerSummary"); self.summary.setWordWrap(True)
        foot.addWidget(self.summary, 0, 0)
        if several:
            for column, (text, callback) in enumerate(((tr("Marcar las que se ven"), lambda: self.model.mark(self.shown(), True)),
                                                       (tr("Quitar todas"), lambda: self.model.choose(()))), 1):
                widget = QPushButton(text); widget.setAutoDefault(False); widget.clicked.connect(callback)
                foot.addWidget(widget, 0, column, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(foot)
        self.timer = QTimer(self); self.timer.setSingleShot(True); self.timer.setInterval(200)
        self.timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda: self.timer.start() if len(project.variables) > 300 else self.refresh())
        self.model.choose(chosen)
        self.model.chosenChanged.connect(self.show_chosen)
        self.view.selectionModel().currentChanged.connect(self.show_chosen)
        self.view.activated.connect(lambda index: self.accepted.emit() if not several and self.chosen() else None)
        self.refresh()
        if not several and chosen:
            self.view.setCurrentIndex(self.model.find(chosen[0]))
        self.setFocusProxy(self.search)

    def shown(self):
        return [node.key for node in self.model.root.children]

    def refresh(self, *args):
        self.timer.stop()
        current = self.model.node(self.view.currentIndex()).key
        query = (self.search.text().strip(), self.connection.currentData(), self.kind.currentData(), self.recording.currentData())
        self.model.sync(query)
        for node in self.model.top.values():
            if node.is_folder:
                self.view.expand(self.model.index_of(node))
        if any(query) and len(self.model.matches) <= OPEN_ALL:
            self.view.expandAll()
        found = self.model.find(current) if current else None
        if found is not None and found.isValid():
            self.view.setCurrentIndex(found)
        self.show_chosen()

    def chosen(self):
        if self.model.several:
            tags = self.studio.index.tags()
            order = {path: position for position, path in enumerate(tags)}
            return sorted(self.model.chosen, key=lambda path: order.get(path, len(order)))
        index = self.view.currentIndex()
        node = self.model.node(index)
        return [node.key] if index.isValid() and node.kind in PRIMITIVES else []

    def show_chosen(self, *args):
        self.view.viewport().update()
        chosen, lines = self.chosen(), []
        if not self.model.several:
            lines.append(describe(self.studio, chosen[0]) if chosen else tr("Elige una variable de la lista"))
        elif not chosen:
            lines.append(tr("Ninguna elegida"))
        else:
            groups = {}
            for path in chosen:
                groups.setdefault(root_of(path), []).append(path)
            names = [name if group == [name] else f"{name} ({len(group)})" for name, group in groups.items()]
            lines.append(tr("{count} elegidas: {names}", count=len(chosen), names=", ".join(names[:8]) + (" …" if len(names) > 8 else "")))
            hidden = sum(path not in self.model.under for path in chosen)
            if hidden:
                lines.append(tr("El filtro oculta {count} de ellas", count=hidden))
        if self.note and chosen:
            extra = self.note(chosen)
            if extra:
                lines.append(extra)
        self.summary.setText("\n".join(lines))
        self.changed.emit()

    def record_value(self):
        return self.chosen()


def describe(studio, path):
    """One line about a variable: type, where it comes from and whether it is recorded."""
    tag = studio.index.tag(path)
    if tag is None:
        return tr("No existe la variable «{name}»", name=path)
    return " · ".join((path, tag["type"], tag.get("binding", {}).get("connection") or tr("Local"),
                       recording.describe(studio.project, studio.index.recordings().get(path))))


class TagPickerDialog(EditorDialog):
    def __init__(self, studio, title, parent=None, extra=None, **options):
        super().__init__(parent or studio)
        self.setWindowTitle(title); self.resize(760, 560)
        layout = QVBoxLayout(self)
        self.picker = TagPicker(studio, **options); layout.addWidget(self.picker, 1)
        if extra is not None:
            layout.addWidget(extra)
        self.validator = self.check
        self.picker.accepted.connect(self.accept)
        studio.dialog_buttons(self, layout)
        self.picker.search.setFocus()

    def check(self):
        if not self.picker.chosen():
            error = ValueError(tr("Elige al menos una variable"))
            error.field = self.picker.view
            raise error


class TagField(QWidget):
    """The path of one variable, written or picked, and what there is to know of it."""
    changed = Signal()

    def __init__(self, studio, value="", kinds=None):
        super().__init__()
        self.studio, self.kinds = studio, kinds
        layout = QVBoxLayout(self); layout.setContentsMargins(0, 0, 0, 0); layout.setSpacing(2)
        row = QHBoxLayout(); layout.addLayout(row)
        self.input = QLineEdit(value or ""); self.input.setPlaceholderText(tr("Escribe la ruta o elígela"))
        self.input.setClearButtonEnabled(True); row.addWidget(self.input, 1)
        button = QPushButton(tr("Elegir…")); button.setAutoDefault(False); button.clicked.connect(self.pick); row.addWidget(button)
        self.info = QLabel(); self.info.setObjectName("muted"); layout.addWidget(self.info)
        completer = QCompleter(self); completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive); completer.setMaxVisibleItems(12)
        completer.setModel(QStringListModel([path for path, tag in studio.index.tags().items() if not kinds or tag["type"] in kinds], completer))
        self.input.setCompleter(completer)
        self.input.textChanged.connect(self.show_info)
        self.setFocusProxy(self.input)
        self.show_info()

    def show_info(self, *args):
        self.info.setText(describe(self.studio, self.record_value()) if self.record_value() else "")
        self.changed.emit()

    def pick(self):
        value = self.record_value()
        dialog = TagPickerDialog(self.studio, tr("Elegir variable"), self, several=False, kinds=self.kinds, chosen=[value] if value else [])
        if dialog.exec() == EditorDialog.DialogCode.Accepted:
            self.input.setText(dialog.picker.chosen()[0])

    def record_value(self):
        return self.input.text().strip()
