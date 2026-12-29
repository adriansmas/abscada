"""The variable list of Studio: a model over the project and its view.

The model holds one light node per variable and folder; the fields of a structure get theirs
when the structure is opened, and the text of a row is worked out when it is painted. After a
change ``VariableModel.sync`` compares the wanted rows with the existing ones and only inserts
and removes the difference, so what the user has open, selected or half typed stays in place.
"""
from PySide6.QtCore import QAbstractItemModel, QModelIndex, QObject, QPersistentModelIndex, QPoint, QSize, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QHeaderView, QTreeView, QVBoxLayout, QWidget

from . import recording
from .connectors import binding_summary
from .flexible_bar import SharedWidth
from .i18n import tr
from .numbered_rows import NUMBER_ROLE, NumberedDelegate
from .screen_tree import folders as folder_paths, parent_folder
from .structures import PRIMITIVES, indices, join, segments, split_kind, root as root_of

KEY_ROLE = Qt.ItemDataRole.UserRole      # path of the variable or field, or one of the two below
NEW_ROW = "\0new-variable"               # the row where the next variable is typed
FOLDER_ROW = "\0folder:"                 # a folder: this prefix and its path
NAME, KIND, INITIAL, ACCESS, CONNECTION, LOCATION, LINK, RECORDING = range(8)
COLUMNS = 8
ROW_HEIGHT = 38


class Node:
    __slots__ = ("id", "key", "label", "kind", "parent", "row", "number", "children", "signature")

    def __init__(self, key, label, kind=None, signature=None):
        self.id = 0
        self.key, self.label = key, label
        self.kind = kind            # data type; None in folders and in the new row
        self.signature = signature  # a node is kept while this stays the same
        self.parent, self.row, self.number = None, 0, None
        self.children = []          # None: fields not loaded yet

    @property
    def is_folder(self):
        return self.key.startswith(FOLDER_ROW)


class VariableModel(QAbstractItemModel):
    def __init__(self, host):
        super().__init__(host)
        self.host = host            # its ``project`` and ``index`` are read at every call
        self.root = Node("", "")
        self.nodes = {0: self.root}
        self.top = {}               # key -> node of every shown variable and folder
        self.entry = None           # the new row
        self.matches = None         # with a filter: {path shown: True}, ancestors included
        self.query, self.types_version = "", 0
        self._next = 1
        self.titles = [tr("Variable"), tr("Tipo"), tr("Valor inicial"), tr("Acceso"), tr("PLC / conexión"),
                       tr("Ubicación"), tr("Enlace"), tr("Registro")]
        self.bold = QFont(); self.bold.setBold(True)

    # --- structure for Qt -------------------------------------------------------------------------
    # Each time a row appears or goes away the view asks ``index`` and ``hasChildren`` for every
    # row, so they are short (the root is node 0, the identifier of an invalid index); ``flags`` is that of Qt, which is what the rows need, for the same reason.

    def node(self, index):
        return self.nodes.get(index.internalId(), self.root) if index.isValid() else self.root

    def index_of(self, node, column=0):
        return QModelIndex() if node is self.root else self.createIndex(node.row, column, node.id)

    def index(self, row, column, parent=QModelIndex()):
        children = self.nodes.get(parent.internalId(), self.root).children or ()
        if 0 <= row < len(children) and 0 <= column < COLUMNS and parent.column() <= 0:
            return self.createIndex(row, column, children[row].id)
        return QModelIndex()

    def parent(self, index=None):
        if index is None:
            return QObject.parent(self)
        node = self.nodes.get(index.internalId()) if index.isValid() else None
        return self.index_of(node.parent) if node is not None and node.parent is not None else QModelIndex()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.column() > 0 else len(self.node(parent).children or ())

    def columnCount(self, parent=QModelIndex()):
        return COLUMNS

    def hasChildren(self, parent=QModelIndex()):
        return self.nodes.get(parent.internalId(), self.root).children != [] and parent.column() <= 0

    def canFetchMore(self, parent):
        return self.node(parent).children is None

    def fetchMore(self, parent):
        node = self.node(parent)
        if node.children is None:
            children = self.fields_of(node)
            node.children = []
            self._insert(node, 0, children)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.titles[section]
        return None

    # --- content --------------------------------------------------------------------------------------

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        node, column = self.node(index), index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            return self.text(node, column)
        if role == Qt.ItemDataRole.SizeHintRole:
            return QSize(0, ROW_HEIGHT) if column == 0 else None
        if role == KEY_ROLE:
            return node.key
        if role == NUMBER_ROLE:
            return node.number if column == 0 else None
        if role == Qt.ItemDataRole.ToolTipRole:
            if column == NAME and node is not self.entry:
                return node.key.removeprefix(FOLDER_ROW)
            if column == LOCATION and node.kind in PRIMITIVES:
                return tr("El DB y el desplazamiento se indican en esta dirección")
        if role == Qt.ItemDataRole.FontRole and column == NAME and node.is_folder:
            return self.bold
        return None

    def text(self, node, column):
        if column == NAME:
            return node.label
        if node is self.entry:
            return ""
        if node.is_folder:
            return tr("Carpeta") if column == KIND else ""
        if column == KIND:
            return node.kind
        if node.kind not in PRIMITIVES:
            if column == INITIAL:
                if node.parent is self.root or node.parent.is_folder:
                    return tr("{len} campos", len=self.shown_leaves(node))
                return tr("Array") if split_kind(node.kind)[1] is not None else tr("Estructura")
            return tr("Por campo") if column == ACCESS else ""
        project, index = self.host.project, self.host.index
        tag = index.tag(node.key)
        if tag is None:
            return ""
        binding = tag.get("binding", {})
        if column == INITIAL:
            return str(tag["initial"])
        if column == ACCESS:
            return tr("Lectura / escritura") if tag.get("writable") else tr("Solo lectura")
        if column == CONNECTION:
            return binding.get("connection", tr("Local"))
        if column == LOCATION:
            return binding_summary(binding, project.connections, tag["type"])
        if column == LINK:
            return tr("Enlace…")
        identifier = index.recordings().get(node.key)
        return next((file["name"] for file in recording.files(project) if file["id"] == identifier), tr("Ninguno"))

    def shown_leaves(self, node):
        return self.host.index.leaf_count(node.kind) if self.matches is None else self.matches[node.key]

    def fields_of(self, node):
        """New nodes for the fields or elements of a structure or array."""
        base, length = split_kind(node.kind)
        children = ([(f"[{i}]", base) for i in indices(node.kind)] if length is not None
                    else list(self.host.project.types[node.kind].items()))
        result = []
        for label, kind in children:
            path = join(node.key, label)
            if self.matches is None or path in self.matches:
                child = Node(path, label, kind)
                child.number = len(result) + 1
                if kind not in PRIMITIVES:
                    child.children = None
                result.append(child)
        return result

    # --- changing the rows ------------------------------------------------------------------------------

    def _adopt(self, parent, nodes):
        for node in nodes:
            node.parent = parent
            if node.id == 0:
                node.id = self._next; self._next += 1
                self.nodes[node.id] = node
            if node.children:
                self._adopt(node, node.children)

    def _abandon(self, nodes):
        for node in nodes:
            self.nodes.pop(node.id, None)
            if node.children:
                self._abandon(node.children)

    @staticmethod
    def _renumber(parent, start=0):
        for row in range(start, len(parent.children)):
            parent.children[row].row = row

    def _insert(self, parent, row, nodes):
        if not nodes:
            return
        self.beginInsertRows(self.index_of(parent), row, row + len(nodes) - 1)
        self._adopt(parent, nodes)
        parent.children[row:row] = nodes
        self._renumber(parent, row)
        self.endInsertRows()

    def _remove(self, parent, row, count):
        if not count:
            return
        self.beginRemoveRows(self.index_of(parent), row, row + count - 1)
        removed = parent.children[row:row + count]
        del parent.children[row:row + count]
        self._renumber(parent, row)
        self.endRemoveRows()
        self._abandon(removed)

    @staticmethod
    def _shared(current, wanted):
        """How many rows two lists share at the start and at the end."""
        start = end = 0
        shortest = min(len(current), len(wanted))
        while start < shortest and current[start] is wanted[start]:
            start += 1
        while end < shortest - start and current[-1 - end] is wanted[-1 - end]:
            end += 1
        return start, end

    def _sync(self, parent, wanted, added):
        """Rows of ``parent`` become ``wanted``: what they share at both ends is not touched.
        Returns whether there was something to change."""
        current = parent.children
        start, end = self._shared(current, wanted)
        # A kept node in the middle is taken out and put back: it needs a new identity for Qt.
        middle = wanted[start:len(wanted) - end]
        if not middle and start + end == len(current):
            return False
        self._remove(parent, start, len(current) - end - start)
        for node in middle:
            node.id = 0
            self._forget_ids(node)
        self._insert(parent, start, middle)
        added.extend(middle)
        return True

    def _forget_ids(self, node):
        for child in node.children or ():
            child.id = 0
            self._forget_ids(child)

    def filtered(self, query):
        """The leaves that pass a filter (not empty)."""
        return [path for paths in self.host.index.matching(query).values() for path in paths]

    def plan(self, query, types_changed=False):
        """The rows of each folder for the project and the filter as they are now, and how many
        variables they show. Nothing moves yet."""
        project = self.host.project
        self.types_version += bool(types_changed)
        self.query = query
        if query:
            self.matches = {}
            for path in self.filtered(query):
                for _, level in segments(path):
                    self.matches[level] = self.matches.get(level, 0) + 1
        else:
            self.matches = None
        shape = (query, self.types_version)
        known, self.top = self.top, {}

        def node(key, label, kind, signature):
            kept = known.get(key)
            if kept is None or kept.signature != signature:
                kept = Node(key, label, kind, signature)
                if kind is not None and kind not in PRIMITIVES:
                    kept.children = None
            self.top[key] = kept
            return kept

        content = {"": []}       # folder -> its nodes: folders first, then variables
        shown = [(number, variable) for number, variable in enumerate(project.variables, 1)
                 if self.matches is None or variable["name"] in self.matches]
        paths = folder_paths(project, "variables")
        if query:
            used = {variable.get("folder", "") for _, variable in shown}
            paths = [path for path in paths if any(folder == path or folder.startswith(path + "/") for folder in used)]
        for path in paths:
            folder = node(FOLDER_ROW + path, path.rpartition("/")[2], None, path)
            content[path] = []
            content[parent_folder(path)].append(folder)
        for number, variable in shown:
            name, kind, folder = variable["name"], variable["type"], variable.get("folder", "")
            row = known.get(name)
            if row is not None and kind in PRIMITIVES and row.signature == folder:
                self.top[name] = row             # most of them, so it goes first
            else:
                row = node(name, name, kind, folder if kind in PRIMITIVES else (kind, folder, shape))
            row.number, row.kind = number, kind
            content[folder].append(row)
        return content, len(shown)

    def position(self, content, above, folder):
        """Where the new row goes: ``(folder, row)``, above that variable or at the end of ``folder``."""
        node = self.top.get(above) if above else None
        if node is not None:
            for path, nodes in content.items():
                if node in nodes:
                    return path, nodes.index(node)
        path = folder if folder in content else ""
        return path, len(content[path])

    def with_entry(self, content, place):
        """Put the new row in ``content`` if it can stay where it is while the others change. If
        not, it has to be taken out first: the view destroys the field of a row that goes away."""
        path, row = place
        parent = self.top.get(FOLDER_ROW + path) if path else self.root
        if self.entry is None or self.entry.parent is not parent:
            return False
        wanted = content[path][:row] + [self.entry] + content[path][row:]
        start, end = self._shared(parent.children, wanted)
        if start <= self.entry.row < len(parent.children) - end:
            return False
        content[path] = wanted
        return True

    def sync(self, query, types_changed=False):
        """Bring the rows up to date with the project and the filter. The new row must be out.
        Returns the nodes that are new for the view and how many variables are shown."""
        content, shown = self.plan(query, types_changed)
        added, _ = self.arrange(content)
        if self.root.children:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.root.children) - 1, COLUMNS - 1))
        return added, shown

    def arrange(self, content):
        """The rows become those of ``content`` (see ``plan``). Returns the nodes that are new for
        the view and whether any row came or went. The texts of the others are read when painted."""
        added, moved = [], False
        for path, wanted in content.items():      # parents come before their subfolders
            parent = self.top[FOLDER_ROW + path] if path else self.root
            moved = self._sync(parent, wanted, added) or moved
        return added, moved

    def find(self, key):
        """Index of a variable, field, folder or the new row; invalid if it is not shown.
        Loads the fields on the way."""
        if key == NEW_ROW:
            return self.index_of(self.entry) if self.entry is not None else QModelIndex()
        if not key:
            return QModelIndex()
        node = self.top.get(key if key.startswith(FOLDER_ROW) else root_of(key))
        if node is None:
            return QModelIndex()
        if not node.is_folder:
            for _, path in segments(key)[1:]:
                index = self.index_of(node)
                if self.canFetchMore(index):
                    self.fetchMore(index)
                node = next((child for child in node.children if child.key == path), None)
                if node is None:
                    return QModelIndex()
        return self.index_of(node)

    def lift_entry(self):
        if self.entry is not None:
            entry, self.entry = self.entry, None
            self._remove(entry.parent, entry.row, 1)

    def place_entry(self, parent, row):
        self.entry = Node(NEW_ROW, "")
        self._insert(self.node(parent), row, [self.entry])
        return self.index_of(self.entry)


class VariableTree(QTreeView):
    def __init__(self, host, entry):
        super().__init__()
        self.host = host
        self.source = VariableModel(host)
        self.setModel(self.source)
        self.entry = entry            # the only field where new variables are typed: it moves, it is never remade
        self.opened = set()           # keys the user has open, without the filter
        self.seen_folders = set()
        self.widgets_at = QPersistentModelIndex()
        self.refreshing = False
        self.setAlternatingRowColors(True)
        self.setIndentation(18)
        self.setUniformRowHeights(True)
        self.setSelectionMode(QTreeView.SelectionMode.SingleSelection)
        header = self.header()
        # Measured from the visible rows only: a long list stays fast to fill.
        header.setResizeContentsPrecision(30)
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(False)
        for column, width in ((LINK, 96), (RECORDING, 150)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            self.setColumnWidth(column, width)
        SharedWidth(self, header, [NAME], 190)
        self.setItemDelegateForColumn(0, NumberedDelegate(self))
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.expanded.connect(self._opened)
        self.collapsed.connect(self._closed)

    # --- rows by key --------------------------------------------------------------------------------

    def key(self, index):
        return index.data(KEY_ROLE) if index.isValid() else None

    def current_key(self):
        return self.key(self.currentIndex())

    def find(self, key):
        return self.source.find(key)

    def select(self, key):
        self.setCurrentIndex(self.find(key))

    def rows(self, parent=QModelIndex()):
        """Keys of the rows under ``parent``, without the new row."""
        if self.source.canFetchMore(parent):
            self.source.fetchMore(parent)
        keys = [self.key(self.source.index(row, 0, parent)) for row in range(self.source.rowCount(parent))]
        return [key for key in keys if key != NEW_ROW]

    def forget(self):
        """Another project: nothing is open or known."""
        self.opened.clear(); self.seen_folders.clear()

    def updateEditorGeometries(self):
        # Qt asks for it after every row that comes or goes, which lays out the whole list each
        # time; once all are in place the layout does it.
        if not self.refreshing:
            super().updateEditorGeometries()

    # --- open branches --------------------------------------------------------------------------------

    def _opened(self, index):
        if not self.source.query:
            self.opened.add(self.key(index))
        if self.source.canFetchMore(index):
            self.source.fetchMore(index)
        for row in range(self.source.rowCount(index)):
            self._reopen(self.source.index(row, 0, index))

    def _closed(self, index):
        if not self.source.query:
            self.opened.discard(self.key(index))

    def _reopen(self, index):
        if self.source.query or self.key(index) in self.opened:
            self.expand(index)

    # --- refresh ---------------------------------------------------------------------------------------

    def refresh(self, query="", above=None, folder="", types_changed=False):
        """Show the project as it is now. The new row goes above the variable ``above``, or at the
        end of ``folder``. Returns how many variables are shown."""
        content, shown = self.source.plan(query, types_changed)
        place = self.source.position(content, above, folder)
        current, scroll = self.current_key(), self.verticalScrollBar().value()
        self.refreshing = True
        focused = None if self.source.with_entry(content, place) else self._lift_entry()
        added, moved = self.source.arrange(content)
        for path in filter(None, content):
            if path not in self.seen_folders:       # a folder seen for the first time starts open
                self.seen_folders.add(path); self.opened.add(FOLDER_ROW + path)
        if focused is not None:
            self._place_entry(place, focused)
        self._open(self.source.index_of(self.source.entry.parent))
        if query:
            self.expandAll()
        else:
            for node in [n for n in self.source.top.values() if n.is_folder]:
                self.setExpanded(self.source.index_of(node), node.key in self.opened)
            for node in added:
                if not node.is_folder and node.kind not in PRIMITIVES and node.key in self.opened:
                    self.expand(self.source.index_of(node))
        self.refreshing = False
        self.viewport().update()
        first = QModelIndex() if moved else self.indexAt(QPoint(0, 0))
        if first.isValid():
            # All the visible texts are read again when painting; one row is enough for the view to
            # measure the columns, and telling it about thousands costs more than the rest.
            self.source.dataChanged.emit(first, first.siblingAtColumn(COLUMNS - 1))
        if current and self.current_key() != current:
            index = self.find(current)
            if index.isValid():
                self.setCurrentIndex(index)
        self.verticalScrollBar().setValue(scroll)
        return shown

    def _lift_entry(self):
        """Take the typing field out of its row before the rows change; it keeps its text."""
        focused = self.entry.hasFocus()
        self.entry.moving = True
        self.entry.blockSignals(True)
        self.entry.setParent(self)
        self.entry.hide()
        self.source.lift_entry()
        self.entry.blockSignals(False)
        self.entry.moving = False
        return focused

    def _open(self, parent):
        """The branch where the new row is."""
        if parent.isValid():
            self.opened.add(self.key(parent))
            self.expand(parent)

    def _place_entry(self, place, focused):
        folder, row = place
        index = self.source.place_entry(self.find(FOLDER_ROW + folder) if folder else QModelIndex(), row)
        cell = QWidget(); layout = QVBoxLayout(cell); layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.entry)
        self.setIndexWidget(index, cell)
        cell.setFocusProxy(self.entry)
        self.entry.show()
        if focused:
            self.entry.setFocus()

    # --- widgets of the current row -----------------------------------------------------------------------

    def set_row_widgets(self, index, widgets):
        """Buttons and lists exist only on one row: {column: widget}."""
        self.clear_row_widgets()
        self.widgets_at = QPersistentModelIndex(index)
        for column, widget in widgets.items():
            self.setIndexWidget(index.siblingAtColumn(column), widget)

    def clear_row_widgets(self):
        if self.widgets_at.isValid():
            index = QModelIndex(self.widgets_at)
            for column in (KIND, LINK, RECORDING):
                self.setIndexWidget(index.siblingAtColumn(column), None)
        self.widgets_at = QPersistentModelIndex()

    def row_widget(self, column):
        return self.indexWidget(QModelIndex(self.widgets_at).siblingAtColumn(column)) if self.widgets_at.isValid() else None
