"""«Importar variables»: paste a table or open a CSV, correct it in the preview and create it.

``TableModel`` shows a ``variable_table.Table`` and what importing it would do. Every change makes
a new plan (only the rows that changed are read again) and one step of the dialog's own undo.
The table outlives the dialog: closing it without importing keeps what was pasted for next time.
"""
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QItemSelection, QItemSelectionModel, QModelIndex, QPoint, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QComboBox, QCompleter, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu,
                               QPushButton, QStyledItemDelegate, QTableView, QVBoxLayout)

from . import table_text, variable_table
from .dialogs import EditorDialog
from .i18n import tr
from .variable_table import ERROR, NEW, SAME, SKIPPED, UPDATE, Importer, Table, table_of

MAX_STEPS = 50
COLORS = {"error": QColor("#fbdfdd"), "warning": QColor("#fdf0cf"), "change": QColor("#dcebfb")}
UNUSED, ASSUMED = QColor("#a0abb9"), QColor("#8492a5")
ALL, PROBLEMS, ADDED, CHANGED = range(4)


class TableModel(QAbstractTableModel):
    """Column 0 says what each row does; the others are those of the table."""
    changed = Signal()

    def __init__(self, project, parent=None):
        super().__init__(parent)
        self.project = project
        self.importer = Importer(project)
        self.table, self.update, self.decimal = Table(), True, None
        self.plan = self.importer.plan(self.table)
        self.visible, self.wanted = [], ALL
        self.past, self.future = [], []

    # --- changing the table ---------------------------------------------------------------------------

    def edit(self, change):
        """``change(table)`` as one step. Columns or rows may be others afterwards."""
        before = self.table.copy()
        change(self.table)
        self.past.append(before)
        del self.past[:-MAX_STEPS]
        self.future.clear()
        self.replan(before)

    def travel(self, source, target):
        if source:
            before = self.table
            target.append(before)
            self.table = source.pop()
            self.replan(before)

    def undo(self):
        self.travel(self.past, self.future)

    def redo(self):
        self.travel(self.future, self.past)

    def options(self, update, decimal):
        self.update, self.decimal = update, decimal
        self.replan(self.table)

    def refresh_project(self):
        """The project has been restored after a refused import: its documents are others."""
        self.importer = Importer(self.project)
        self.replan(self.table)

    def replan(self, before):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            plan = self.importer.plan(self.table, self.update, self.decimal)
        finally:
            QApplication.restoreOverrideCursor()
        same_shape = before.columns == self.table.columns and len(before.rows) == len(self.table.rows)
        if same_shape:       # the selection, the current cell and the rows shown stay
            self.plan = plan
            if self.visible:
                self.dataChanged.emit(self.index(0, 0), self.index(len(self.visible) - 1, self.columnCount() - 1))
        else:
            self.beginResetModel()
            self.plan = plan
            self.visible = self._matching()
            self.endResetModel()
        self.changed.emit()

    def show_only(self, wanted):
        """Rows are chosen now: one that is corrected later stays in sight."""
        self.beginResetModel()
        self.wanted = wanted
        self.visible = self._matching()
        self.endResetModel()

    def _matching(self):
        test = {ALL: lambda row: True, PROBLEMS: lambda row: bool(row.issues), ADDED: lambda row: row.status == NEW,
                CHANGED: lambda row: row.status == UPDATE}[self.wanted]
        return [number for number, row in enumerate(self.plan.rows) if test(row)]

    # --- for the view -----------------------------------------------------------------------------------

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.visible)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.table.columns) + 1

    def flags(self, index):
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        return flags | Qt.ItemFlag.ItemIsEditable if index.column() else flags

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Vertical:
            return self.visible[section] + 1 if role == Qt.ItemDataRole.DisplayRole else None
        if role == Qt.ItemDataRole.ToolTipRole and section:
            return tr("Pulsa para decir qué contiene esta columna")
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if section == 0:
            return tr("Qué hará")
        column, source = self.table.columns[section - 1], self.table.titles[section - 1]
        if not column:
            return tr("(no se usa)") + "\n" + source
        name = variable_table.title(column)
        return name + " ▾" + ("\n" + source if variable_table.fold(source) != variable_table.fold(name) else "")

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        number = self.visible[index.row()]
        row = self.plan.rows[number]
        if index.column() == 0:
            if role == Qt.ItemDataRole.DisplayRole:
                return self.summary(row)
            if role == Qt.ItemDataRole.ToolTipRole:
                return self.details(number)
            if role == Qt.ItemDataRole.BackgroundRole:
                return COLORS["error" if row.failed else "warning"] if row.issues else None
            return None
        position = index.column() - 1
        column, text = self.table.columns[position], self.table.rows[number][position]
        if role == Qt.ItemDataRole.EditRole:
            return text
        if role == Qt.ItemDataRole.DisplayRole:
            return text or row.shown.get(column, "")
        if role == Qt.ItemDataRole.ForegroundRole:
            return UNUSED if not column else ASSUMED if not text else None
        found = [issue for issue in row.issues if issue.column == column] if column else []
        change = row.changes.get(column) if row.status == UPDATE else None
        if role == Qt.ItemDataRole.BackgroundRole:
            if found:
                return COLORS["error" if any(issue.level == ERROR for issue in found) else "warning"]
            return COLORS["change"] if change else None
        if role == Qt.ItemDataRole.ToolTipRole:
            lines = [issue.text for issue in found]
            if change:
                lines.append(tr("Antes: {value}", value=change[0] or tr("(vacío)")))
            return "\n".join(lines) or None
        return None

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.EditRole or not index.column():
            return False
        number, position = self.visible[index.row()], index.column() - 1
        if self.table.rows[number][position] != value:
            self.edit(lambda table: table.set({(number, position): value}))
        return True

    @staticmethod
    def difference(row):
        return "; ".join(tr("{column}: {before} → {after}", column=variable_table.title(column), before=old or tr("(vacío)"), after=new or tr("(vacío)"))
                         for column, (old, new) in row.changes.items())

    def summary(self, row):
        if row.issues:
            issue = next((issue for issue in row.issues if issue.level == ERROR), row.issues[0])
            more = f" (+{len(row.issues) - 1})" if len(row.issues) > 1 else ""
            return ("✕ " if issue.level == ERROR else "⚠ ") + issue.text + more
        if row.status == UPDATE:
            return tr("Cambia · {what}", what=self.difference(row))
        return {NEW: tr("Nueva"), SAME: tr("Sin cambios"), SKIPPED: tr("Ya existe: se deja como está")}.get(row.status, "")

    def details(self, number):
        """Everything there is to say about a row, in lines."""
        row = self.plan.rows[number]
        lines = [f"{'✕' if issue.level == ERROR else '⚠'} {variable_table.title(issue.column)}: {issue.text}" for issue in row.issues]
        if row.status == UPDATE and not row.failed:
            lines.append(tr("Cambia · {what}", what=self.difference(row)))
        if row.extent is not None:
            lines.append(tr("Ocupa: {place}", place=row.extent.text))
        return "\n".join(lines)


class CellDelegate(QStyledItemDelegate):
    """A text cell that completes with the usual values of its column."""
    def __init__(self, view, project):
        super().__init__(view)
        self.project = project

    def createEditor(self, parent, option, index):
        editor = QLineEdit(parent)
        editor.setFrame(False)
        column = index.model().table.columns[index.column() - 1]
        words = variable_table.choices(column, self.project) if column else []
        if words:
            completer = QCompleter(words, editor)
            completer.setCompletionMode(QCompleter.CompletionMode.InlineCompletion)
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            editor.setCompleter(completer)
        return editor


class TableView(QTableView):
    """The keys of a spreadsheet: copy, paste, clear, and Enter to write."""
    def __init__(self, model, project):
        super().__init__()
        self.setModel(model)
        self.setItemDelegate(CellDelegate(self, project))
        self.setEditTriggers(QTableView.EditTrigger.DoubleClicked | QTableView.EditTrigger.AnyKeyPressed | QTableView.EditTrigger.EditKeyPressed)
        self.setHorizontalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self.setWordWrap(False)
        self.verticalHeader().setDefaultSectionSize(26)
        self.verticalHeader().setMinimumWidth(44)
        self.verticalHeader().setStyleSheet("QHeaderView::section { padding: 0 6px; }")     # the theme leaves no room in low rows
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.horizontalHeader().setSectionsClickable(True)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

    def go(self, index):
        """Only this cell is chosen, whatever keys are down (setCurrentIndex heeds them)."""
        self.selectionModel().setCurrentIndex(index, QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def blocks(self):
        """The selection as (first row, last row, first column, last column): never cell by cell."""
        return [(r.top(), r.bottom(), r.left(), r.right()) for r in self.selectionModel().selection()]

    def chosen(self):
        """Rows of the table with something selected, in order."""
        rows = {row for top, bottom, _, _ in self.blocks() for row in range(top, bottom + 1)}
        return [self.model().visible[row] for row in sorted(rows)]

    def copy(self):
        blocks = self.blocks()
        if not blocks:
            return
        model = self.model()
        rows = sorted({row for top, bottom, _, _ in blocks for row in range(top, bottom + 1)})
        columns = [c for c in sorted({column for _, _, left, right in blocks for column in range(left, right + 1)}) if c]
        QApplication.clipboard().setText(table_text.write([[model.table.rows[model.visible[row]][c - 1] for c in columns] for row in rows]))

    def clear_cells(self):
        model = self.model()
        cells = {(model.visible[row], column - 1): "" for top, bottom, left, right in self.blocks()
                 for row in range(top, bottom + 1) for column in range(max(1, left), right + 1)}
        if cells:
            model.edit(lambda table: table.set(cells))

    def paste(self, text):
        """The clipboard over the cells: one value fills the selection; several go from its corner."""
        model, blocks = self.model(), self.blocks()
        rows, _ = table_text.read(text, "\t")
        if not rows or not blocks:
            return
        if len(rows) == 1 and len(rows[0]) == 1:
            value = rows[0][0]
            cells = {(model.visible[row], column - 1): value for top, bottom, left, right in blocks
                     for row in range(top, bottom + 1) for column in range(max(1, left), right + 1)}
            model.edit(lambda table: table.set(cells))
            return
        top, left = min(b[0] for b in blocks), max(1, min(b[2] for b in blocks)) - 1
        targets = model.visible[top:top + len(rows)]
        new = range(len(model.table.rows), len(model.table.rows) + len(rows) - len(targets))
        def change(table):
            width = left + max(map(len, rows))
            while len(table.columns) < width:       # nothing of the clipboard is left out
                table.columns.append(""); table.titles.append(tr("Columna {number}", number=len(table.columns)))
            table.rows = [row + ("",) * (len(table.columns) - len(row)) for row in table.rows]
            table.rows.extend(("",) * len(table.columns) for _ in new)
            table.set({(number, left + i): cell for number, row in zip([*targets, *new], rows) for i, cell in enumerate(row)})
        model.edit(change)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy()
        elif event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.clear_cells()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.state() != QTableView.State.EditingState and self.currentIndex().column() > 0:
                self.edit(self.currentIndex())
        else:
            super().keyPressEvent(event)
            return
        event.accept()        # Enter here never accepts the dialog


class VariableImportDialog(EditorDialog):
    def __init__(self, studio):
        super().__init__(studio)
        self.studio, self.source = studio, ""
        self.model = TableModel(studio.project, self)
        self.setWindowTitle(tr("Importar variables"))
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.resize(1180, 700)
        layout = QVBoxLayout(self)
        intro = QLabel(tr("Copia la tabla en Excel, LibreOffice o un editor de texto y pégala aquí con Ctrl+V. La primera fila puede llevar los "
                          "títulos: Nombre, Tipo, Valor inicial, Conexión, Dirección PLC, Codificación, Orden de bytes, Escritura, Registro histórico… "
                          "Las celdas se pueden corregir, copiar y pegar antes de importar."))
        intro.setWordWrap(True); intro.setObjectName("muted"); layout.addWidget(intro)

        def button(text, name, callback, row):
            widget = QPushButton(text); widget.setObjectName(name); widget.setAutoDefault(False)
            widget.clicked.connect(callback); row.addWidget(widget)
            return widget

        def combo(name, options, row, label, changed):
            row.addWidget(QLabel(label))
            widget = QComboBox(); widget.setObjectName(name)
            for text, data in options:
                widget.addItem(text, data)
            widget.currentIndexChanged.connect(changed); row.addWidget(widget)
            return widget

        top = QHBoxLayout()
        button(tr("Pegar tabla"), "pasteTable", lambda: self.load(QApplication.clipboard().text()), top)
        button(tr("Abrir CSV…"), "openTable", self.open_file, top)
        top.addStretch()
        self.separator = combo("tableSeparator", [(tr("Automático"), None), (tr("Tabulador"), "\t"), (";", ";"), (",", ","), ("|", "|")], top,
                               tr("Separador"), self.read_again)
        self.titled = combo("tableTitled", [(tr("Automático"), None), (tr("Títulos"), True), (tr("Datos"), False)], top, tr("Primera fila"), self.read_again)
        self.decimal = combo("tableDecimal", [(tr("Automático"), None), (tr("Coma"), ","), (tr("Punto"), ".")], top, tr("Decimal"), self.change_options)
        layout.addLayout(top)
        row = QHBoxLayout()
        self.existing = combo("tableExisting", [(tr("Actualizarlas"), True), (tr("Dejarlas como están"), False)], row, tr("Las que ya existen"), self.change_options)
        row.addStretch()
        self.undo_button = button(tr("Deshacer"), "tableUndo", self.model.undo, row)
        self.redo_button = button(tr("Rehacer"), "tableRedo", self.model.redo, row)
        layout.addLayout(row)

        self.recovered = QLabel(); self.recovered.setObjectName("filterNotice"); self.recovered.hide()
        self.recovered.linkActivated.connect(lambda _: self.start_again()); layout.addWidget(self.recovered)

        row = QHBoxLayout()
        self.show_field = combo("tableShow", [("", kind) for kind in (ALL, PROBLEMS, ADDED, CHANGED)], row, tr("Mostrar"),
                                lambda *_: self.model.show_only(self.show_field.currentData()))
        self.summary = QLabel(); self.summary.setObjectName("tableSummary"); row.addWidget(self.summary, 1)
        layout.addLayout(row)

        self.view = TableView(self.model, studio.project); self.view.setObjectName("importTable")
        self.view.horizontalHeader().sectionClicked.connect(self.ask_column)
        layout.addWidget(self.view, 1)
        self.details = QLabel(); self.details.setObjectName("tableDetails"); self.details.setWordWrap(True)
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setMinimumHeight(QFontMetrics(self.details.font()).lineSpacing() * 3)
        self.details.setAlignment(Qt.AlignmentFlag.AlignTop); layout.addWidget(self.details)

        batch = QHBoxLayout()
        self.batch_label = QLabel(); batch.addWidget(self.batch_label)
        self.batch_field = QComboBox(); self.batch_field.setObjectName("batchField")
        for column in self.batch_columns():
            self.batch_field.addItem(variable_table.title(column), column)
        self.batch_field.currentIndexChanged.connect(self.fill_batch_values); batch.addWidget(self.batch_field)
        self.batch_value = QComboBox(); self.batch_value.setObjectName("batchValue"); self.batch_value.setEditable(True)
        self.batch_value.setMinimumWidth(170); batch.addWidget(self.batch_value)
        self.batch_buttons = [button(tr("Poner en las elegidas"), "batchApply", self.apply_batch, batch),
                              button(tr("Numerar direcciones"), "batchNumber", self.number, batch),
                              button(tr("Quitar filas"), "batchRemove", self.remove_rows, batch)]
        self.batch_buttons[1].setToolTip(tr("Direcciones seguidas a partir de la primera fila elegida, según lo que ocupa cada dato"))
        batch.addStretch(); layout.addLayout(batch)
        self.fill_batch_values()

        self.validator = self.import_table
        studio.dialog_buttons(self, layout)
        # Any key pressed outside the table, too: the window opens ready to paste.
        for keys, callback in ((QKeySequence.StandardKey.Paste, self.paste), (QKeySequence.StandardKey.Undo, self.model.undo),
                               ("Ctrl+Shift+Z", self.model.redo), ("Ctrl+Y", self.model.redo)):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.activated.connect(callback)
        self.model.changed.connect(self.refresh)
        self.model.modelReset.connect(self.selection_changed)
        self.view.selectionModel().selectionChanged.connect(self.selection_changed)
        self.view.selectionModel().currentChanged.connect(lambda *_: self.show_details())
        self.refresh()
        draft = getattr(studio, "variable_import_draft", None)
        if draft and draft[0] == studio.project.root:
            self.source = draft[1]
            self.replace(draft[2].copy())
            self.model.past.clear()
            self.recovered.setText(tr("Esta es la tabla que no llegaste a importar · <a href='x'>Empezar de nuevo</a>"))
            self.recovered.show(); self.refresh()
        self.view.setFocus()

    # --- where the table comes from ---------------------------------------------------------------------

    def load(self, text):
        """A new table instead of the present one, which can be got back with undo."""
        if not text.strip():
            self.say(tr("El portapapeles no tiene texto"))
            return
        rows, _ = table_text.read(text, self.separator.currentData(), variable_table.recognised)
        self.source = text
        self.replace(table_of(rows, self.studio.project.connections, self.titled.currentData()))

    def replace(self, new):
        def change(table):
            table.columns, table.titles, table.rows = new.columns, new.titles, new.rows
        self.model.edit(change)
        self.fit_columns()
        if self.model.visible:
            self.view.go(self.model.index(0, 1))

    def read_again(self, *args):
        if self.source:
            self.load(self.source)

    def paste(self):
        text = QApplication.clipboard().text()
        focus = self.focusWidget()
        if isinstance(focus, QLineEdit):
            focus.paste()
            return
        first = table_text.split(text, "\t", 1)
        if not self.model.table.rows or first and any(variable_table.titles().get(variable_table.fold(cell)) == "name" for cell in first[0]) and len(first[0]) > 1:
            self.load(text)
        else:
            self.view.paste(text)

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("Importar variables"), "", tr("Tablas de texto (*.csv *.tsv *.txt);;Todos los archivos (*)"))
        if not path:
            return
        try:
            data = Path(path).read_bytes()
        except OSError as exc:
            self.say(str(exc))
            return
        if data.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0")):
            self.say(tr("Es un libro de hoja de cálculo, no un archivo de texto: guárdalo como CSV o copia las celdas y pégalas aquí"))
            return
        self.load(table_text.decode(data))

    def start_again(self):
        self.source = ""
        self.recovered.hide()
        self.replace(Table())

    def fit_columns(self):
        """Widths from the first rows: measuring thousands of cells would freeze the window."""
        metrics, model = QFontMetrics(self.view.font()), self.model
        self.view.setColumnWidth(0, 330)
        for column in range(1, model.columnCount()):
            texts = [*str(model.headerData(column, Qt.Orientation.Horizontal)).split("\n"),
                     *(str(model.data(model.index(row, column)) or "") for row in range(min(60, model.rowCount())))]
            self.view.setColumnWidth(column, min(320, max(map(metrics.horizontalAdvance, texts)) + 34))

    # --- options and columns ------------------------------------------------------------------------------

    def change_options(self, *args):
        self.model.options(self.existing.currentData(), self.decimal.currentData())

    def column_menu(self, section):
        position, menu = section - 1, QMenu(self)
        table = self.model.table
        def add(text, column):
            action = menu.addAction(text, lambda: self.assign(position, column))
            action.setCheckable(True); action.setChecked(table.columns[position] == column)
        add(tr("(no se usa)"), "")
        menu.addSeparator()
        offered = [column for column in variable_table.columns() if not column.startswith(variable_table.LINK) or column in self.batch_columns()]
        for column in dict.fromkeys([*offered, *filter(None, table.columns)]):
            add(variable_table.title(column), column)
        return menu

    def ask_column(self, section):
        if section > 0:
            header = self.view.horizontalHeader()
            self.column_menu(section).exec(header.mapToGlobal(QPoint(header.sectionViewportPosition(section), header.height())))

    def assign(self, position, column):
        self.model.edit(lambda table: table.assign(position, column))

    # --- the selected rows ----------------------------------------------------------------------------------

    def batch_columns(self):
        """What can be put in many rows at once: anything but the name, the value and the text."""
        from .connectors import definition
        links = {variable_table.LINK + f.key: None for c in self.studio.project.connections for f in definition(c["protocol"]).binding_fields
                 if f.choices or not definition(c["protocol"]).notation or f.key not in definition(c["protocol"]).notation.keys}
        return ["connection", *links, "writable", "recording", "type", "folder"]

    def fill_batch_values(self, *args):
        self.batch_value.clear()
        self.batch_value.addItems(["", *variable_table.choices(self.batch_field.currentData(), self.studio.project)])
        self.batch_value.setCurrentIndex(1 if self.batch_value.count() > 1 else 0)

    def selection_changed(self, *args):
        chosen = len(self.view.chosen())
        self.batch_label.setText(tr("Filas elegidas: {count}", count=chosen))
        for widget in (self.batch_field, self.batch_value, *self.batch_buttons):
            widget.setEnabled(bool(chosen))
        self.show_details()

    def apply_batch(self):
        column, text, chosen = self.batch_field.currentData(), self.batch_value.currentText(), self.view.chosen()
        def change(table):
            places = {table.place(column): text}
            places.update({table.columns.index(other): "" for other in variable_table.settled_by(column, text, self.studio.project)
                           if other in table.columns})
            table.set({(number, position): value for number in chosen for position, value in places.items()})
        self.edit_keeping_selection(change)

    def number(self):
        chosen = self.view.chosen()
        try:
            cells = variable_table.number_addresses(self.model.table, self.model.plan, chosen)
        except ValueError as exc:
            self.say(str(exc))
            return
        def change(table):
            places = {column: table.place(column) for column in dict.fromkeys(column for _, column in cells)}
            table.set({(row, places[column]): text for (row, column), text in cells.items()})
        self.edit_keeping_selection(change)

    def edit_keeping_selection(self, change):
        """A new column resets the view: the chosen rows are chosen again."""
        blocks, current = self.view.blocks(), self.view.currentIndex()
        row, column, columns = current.row(), current.column(), self.model.columnCount()
        self.model.edit(change)
        if self.model.columnCount() != columns:
            selection = QItemSelection()
            for top, bottom, left, right in blocks:
                selection.select(self.model.index(top, left), self.model.index(bottom, right))
            model = self.view.selectionModel()
            model.setCurrentIndex(self.model.index(row, column), QItemSelectionModel.SelectionFlag.NoUpdate)
            model.select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)
            self.fit_columns()

    def remove_rows(self):
        chosen = set(self.view.chosen())
        def change(table):
            table.rows = [row for number, row in enumerate(table.rows) if number not in chosen]
        self.model.edit(change)

    # --- what is said -------------------------------------------------------------------------------------------

    def refresh(self):
        plan = self.model.plan
        counts = {ALL: len(plan.rows), PROBLEMS: sum(bool(row.issues) for row in plan.rows), ADDED: plan.count(NEW), CHANGED: plan.count(UPDATE)}
        with QSignalBlocker(self.show_field):
            for position, (kind, text) in enumerate(((ALL, tr("Todas ({count})", count=counts[ALL])), (PROBLEMS, tr("Solo con problemas ({count})", count=counts[PROBLEMS])),
                                                     (ADDED, tr("Nuevas ({count})", count=counts[ADDED])), (CHANGED, tr("Que cambian ({count})", count=counts[CHANGED])))):
                self.show_field.setItemText(position, text)
        lines = []
        if plan.rows:
            lines.append(tr("{new} nuevas · {update} cambian · {same} sin cambios · {errors} con errores · {warnings} con avisos", new=counts[ADDED],
                            update=counts[CHANGED], same=plan.count(SAME) + plan.count(SKIPPED), errors=plan.errors, warnings=plan.warnings))
            unused = [title for column, title in zip(self.model.table.columns, self.model.table.titles) if not column]
            if unused:
                lines.append(tr("Columnas sin usar: {names}", names=", ".join(unused)))
            lines.extend(plan.notices)
        self.summary.setText("\n".join(lines) or tr("Todavía no hay ninguna tabla"))
        self.undo_button.setEnabled(bool(self.model.past)); self.redo_button.setEnabled(bool(self.model.future))
        self.selection_changed()

    def show_details(self):
        index = self.view.currentIndex()
        self.details.setText(self.model.details(self.model.visible[index.row()]) if index.isValid() and index.row() < len(self.model.visible) else "")

    def say(self, text):
        self.details.setText(text)

    # --- the end ----------------------------------------------------------------------------------------------------

    def import_table(self):
        """All of it, as one change of the project, or nothing and the table is still here."""
        plan = self.model.plan
        if plan.errors:
            self.show_field.setCurrentIndex(PROBLEMS)
            first = next(i for i, number in enumerate(self.model.visible) if plan.rows[number].failed)
            column = next(issue.column for issue in plan.rows[self.model.visible[first]].issues if issue.level == ERROR)
            columns = self.model.table.columns
            self.view.go(self.model.index(first, columns.index(column) + 1 if column in columns else 0))
            error = ValueError(tr("Hay {count} filas con errores: corrígelas o quítalas", count=plan.errors))
            error.field = self.view
            raise error
        if not plan.effective:
            raise ValueError(tr("Esta tabla no cambia nada en el proyecto"))
        try:
            self.studio.change(lambda: plan.apply(self.studio.project))
        except Exception:
            self.model.refresh_project()
            raise

    def done(self, result):
        """However the dialog ends, a table that was not imported is kept in Studio."""
        rows = self.model.table.rows
        imported = result == EditorDialog.DialogCode.Accepted
        self.studio.variable_import_draft = None if imported or not rows else (self.studio.project.root, self.source, self.model.table.copy())
        super().done(result)


def import_variables(studio):
    dialog = VariableImportDialog(studio)
    if dialog.exec() == EditorDialog.DialogCode.Accepted:
        plan = dialog.model.plan
        studio.statusBar().showMessage(tr("Importadas {new} filas nuevas y {update} cambios. Se deshace de una vez con Ctrl+Z.",
                                          new=plan.count(NEW), update=plan.count(UPDATE)), 8000)


# --- exporting ------------------------------------------------------------------------------------------------------

def exported(project, separator, decimal):
    table = variable_table.export(project, decimal)
    return table_text.write([table.titles, *table.rows], separator)


def local_decimal():
    from PySide6.QtCore import QLocale
    return "," if QLocale.system().decimalPoint() == "," else "."


def copy_variables(studio):
    """The whole table in the clipboard, ready to paste in a spreadsheet."""
    QApplication.clipboard().setText(exported(studio.project, "\t", local_decimal()))
    studio.statusBar().showMessage(tr("Tabla de variables copiada: pégala en la hoja de cálculo"), 6000)


def export_variables(studio):
    formats = {tr("CSV con ; y coma decimal, para Excel en español (*.csv)"): (";", ","), tr("CSV con , y punto decimal (*.csv)"): (",", ".")}
    preferred = next(name for name, (_, decimal) in formats.items() if decimal == local_decimal())
    path, chosen = QFileDialog.getSaveFileName(studio, tr("Exportar variables"), studio.project.manifest["name"] + ".csv", ";;".join(formats), preferred)
    if not path:
        return
    target = Path(path) if Path(path).suffix else Path(path + ".csv")
    try:
        # With BOM: without it Excel takes the accents for those of another encoding.
        target.write_bytes(exported(studio.project, *formats.get(chosen, formats[preferred])).encode("utf-8-sig"))
    except OSError as exc:
        studio.error(exc)
        return
    studio.statusBar().showMessage(tr("Variables exportadas a {path}", path=target), 6000)
