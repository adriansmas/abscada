"""Operational configuration UI. All edits use Studio's validation and undo history."""
import copy
import json
import uuid
from PySide6.QtCore import QEvent, QObject, QSettings, Qt, QTimer, Signal
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QDialogButtonBox, QLineEdit, QComboBox, QCheckBox, QSpinBox, QDoubleSpinBox,
    QPushButton, QTableWidget, QTableWidgetItem, QHeaderView, QTabWidget, QLabel,
    QListWidget, QListWidgetItem, QColorDialog, QFileDialog, QInputDialog)
from PySide6.QtGui import QColor
from .operational_config import OPERATORS, ALARM_COLUMNS, DEFAULT_ALARM_COLUMNS, validate_axes, validate_categories, validate_curves
from . import recording
from .dialogs import EditorDialog
from .i18n import tr
from .project_languages import default_language, localized, resolve
from .tag_picker import TagField, TagPicker, TagPickerDialog, of_kinds
from .validation import RuleError

NUMERIC = {"int", "float", "bool"}      # what a curve can draw
# Colours for curves added together, told apart on a white background.
CURVE_COLORS = ("#147d75", "#c0392b", "#2f6fb5", "#d98200", "#7a4fa3", "#5b8c2a", "#b03a78", "#4d5d6c")


def control(kind, value, options=()):
    """The widget of a field. «custom»: ``options(value)`` makes one with ``record_value()``."""
    if kind == "custom":
        return options(value)
    if kind == "multi":
        widget = QListWidget(); widget.setMaximumHeight(120)
        for data, title in options:
            item = QListWidgetItem(title); item.setData(Qt.ItemDataRole.UserRole, data)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if data in value else Qt.CheckState.Unchecked)
            widget.addItem(item)
    elif kind == "color":
        widget = ColorControl(value)
    elif kind == "choice":
        widget = QComboBox()
        for data, text in options:
            widget.addItem(text, data)
        widget.setCurrentIndex(max(0, widget.findData(value)))
    elif kind == "bool":
        widget = QCheckBox(); widget.setChecked(value)
    elif kind in {"int", "number"}:
        widget = QSpinBox() if kind == "int" else QDoubleSpinBox()
        widget.setRange(-1000000000, 1000000000)
        if kind == "number":
            widget.setDecimals(4)
        widget.setValue(value)
    else:
        widget = QLineEdit(str(value))
    return widget


def value(widget):
    if hasattr(widget, "record_value"):
        return widget.record_value()
    if isinstance(widget, QListWidget):
        return [widget.item(i).data(Qt.ItemDataRole.UserRole) for i in range(widget.count()) if widget.item(i).checkState()==Qt.CheckState.Checked]
    if isinstance(widget, QComboBox):
        return widget.currentData()
    if isinstance(widget, QCheckBox):
        return widget.isChecked()
    if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
        return widget.value()
    return widget.text().strip()


class ColorControl(QWidget):
    def __init__(self, initial):
        super().__init__()
        layout = QHBoxLayout(self); layout.setContentsMargins(0,0,0,0)
        self.input = QLineEdit(initial); layout.addWidget(self.input)
        button = QPushButton("…"); button.setFixedWidth(36); button.clicked.connect(self.choose); layout.addWidget(button)

    def choose(self):
        selected = QColorDialog.getColor(QColor(self.input.text()), self, tr("Color"))
        if selected.isValid():
            self.input.setText(selected.name())

    def text(self):
        return self.input.text()


def edited(widget):
    """The signal of a control that says its content is another."""
    return next((getattr(widget, name) for name in ("changed", "currentIndexChanged", "textChanged") if hasattr(widget, name)), None)


def marked(widget, wrong):
    """The frame of the field an error is about."""
    getattr(widget, "input", widget).setStyleSheet("border: 2px solid #ad3030;" if wrong else "")


class RecordDialog(EditorDialog):
    """A form made from a list of fields. ``required``: keys that cannot stay empty; what is missing
    is said while the form is filled in. A ``RuleError`` marks the field it is about."""
    def __init__(self, parent, title, fields, data=None, required=()):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(520, 300)
        self.fields, self.required = {}, {}
        self.studio, self.go = parent if hasattr(parent, "open_document") else None, None
        layout = QVBoxLayout(self)
        form = QFormLayout()
        data = data or {}
        from .project_languages import TEXT_KEYS
        from .project_text_editor import ProjectTextField
        for key, label, kind, default, options in fields:
            translatable = key in TEXT_KEYS or (key == 'name' and 'color' in {f[0] for f in fields})
            widget = ProjectTextField(parent, data.get(key, default)) if kind == 'text' and translatable else control(kind, data.get(key, default), options)
            getattr(widget, "input", widget).setObjectName("field_"+key)
            self.fields[key] = widget
            if key in required:
                self.required[key] = label
            if isinstance(widget, TagPicker):      # it needs the whole width
                form.addRow(QLabel(label)); form.addRow(widget)
                self.resize(760, 640)
            else:
                form.addRow(label, widget)
        layout.addLayout(form)
        self.missing = QLabel(); self.missing.setObjectName("missingFields"); self.missing.setWordWrap(True)
        self.missing.setStyleSheet("color: #8a5a00;"); layout.addWidget(self.missing)
        for key in self.required:
            edited(self.fields[key]).connect(self.show_missing)
        self.show_missing()
        self.place = QPushButton(); self.place.setObjectName("goToProblem"); self.place.setAutoDefault(False); self.place.hide()
        self.place.clicked.connect(self.leave); layout.addWidget(self.place)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr("Aceptar"))
        buttons.accepted.connect(self.accept); buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def show_missing(self, *args):
        missing = [label for key, label in self.required.items() if not value(self.fields[key])]
        self.missing.setText(tr("Falta por rellenar: {fields}", fields=", ".join(missing)))
        self.missing.setVisible(bool(missing))

    def accept(self):
        for widget in self.fields.values():
            marked(widget, False)
        self.place.hide()
        super().accept()

    def refuse(self, exc):
        """Raise the error again with its field marked, for ``validator``."""
        widget = self.fields.get(getattr(exc, "key", None))
        if widget is not None:
            marked(widget, True)
            exc.field = widget
        self.show_place(exc)
        raise exc

    def show_place(self, exc):
        """The reason is in a screen: a button to go there, without what is written here."""
        from .problem_places import place_of
        self.place.setVisible(False)
        place = place_of(self.studio, exc) if self.studio and "/" in getattr(exc, "document", "") else None
        if place:
            title, self.go = place
            self.place.setText(tr("Ir a {place} (sin guardar estos cambios)", place=title)); self.place.setVisible(True)

    def leave(self):
        go = self.go
        self.reject()
        QTimer.singleShot(0, self.studio, go)       # once whoever opened the dialog has finished

    def data(self):
        return {key: widget.translated_value() if hasattr(widget, 'translated_value') else value(widget) for key, widget in self.fields.items()}


class ColumnWidths(QObject):
    """Columns of a list that the user sizes and that keep their size from one day to the next.
    What is left over goes to the ``main`` one, which always keeps a readable minimum."""
    MINIMUM, USUAL = 240, 220

    def __init__(self, table, name, keys, main):
        super().__init__(table)
        self.table, self.setting, self.keys, self.main = table, "columns/" + name, keys, main
        try:
            stored = json.loads(QSettings("abSCADA", "Studio").value(self.setting, "{}"))
            self.widths = {key: int(width) for key, width in stored.items() if key in keys and 20 <= int(width) <= 4000}
        except (ValueError, TypeError, AttributeError):
            self.widths = {}
        self.busy = self.measured = False
        header = table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setResizeContentsPrecision(50)
        header.sectionResized.connect(self.resized)
        table.viewport().installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize:
            self.fit()
        return False

    def measure(self):
        """Usual widths from the content, once there is some."""
        if self.measured or not self.table.rowCount():
            return
        self.measured = self.busy = True
        for column, key in enumerate(self.keys):
            if key != self.main:
                self.table.resizeColumnToContents(column)
                self.table.setColumnWidth(column, self.widths.get(key) or min(self.USUAL, self.table.columnWidth(column) + 12))
        self.busy = False
        self.fit()

    def fit(self):
        if self.busy:
            return
        self.busy = True
        main = self.keys.index(self.main)
        rest = sum(self.table.columnWidth(column) for column in range(len(self.keys)) if column != main)
        self.table.setColumnWidth(main, max(self.widths.get(self.main, self.MINIMUM), self.table.viewport().width() - rest))
        self.busy = False

    def resized(self, column, before, width):
        if self.busy:
            return
        self.widths[self.keys[column]] = width
        QSettings("abSCADA", "Studio").setValue(self.setting, json.dumps(self.widths))
        if self.keys[column] != self.main:
            self.fit()


class RecordsPage(QWidget):
    """The list of the records of a collection, with its form.

    ``host`` has the project, ``change`` and ``refused``, as Studio. ``columns``: (key, title) or
    (key, title, function of the record). ``name`` identifies the list in the preferences and
    ``main`` is the column with most room, the second one if it is not said. ``add`` replaces the
    empty form of «+ Añadir»; ``store_more(dialog, data)`` writes something else with the record."""
    def __init__(self, host, getter, setter, columns, fields, title, identity="id", name="", main=None, required=(), add=None,
                 prepare_dialog=None, store_more=None):
        super().__init__()
        self.host, self.getter, self.setter = host, getter, setter
        self.columns, self.fields, self.title, self.identity, self.required = columns, fields, title, identity, required
        self.prepare_dialog, self.store_more = prepare_dialog, store_more
        layout = QVBoxLayout(self); layout.setContentsMargins(0, 6, 0, 0)
        toolbar = QHBoxLayout()
        for text, callback in ((tr("+ Añadir"), add or (lambda: self.edit(None))), (tr("Editar…"), self.edit_selected), (tr("Eliminar"), self.delete)):
            button = QPushButton(text); button.setAutoDefault(False); toolbar.addWidget(button)
            button.clicked.connect(lambda _=False, callback=callback: callback())
            if text == tr("+ Añadir"):
                button.setObjectName("primary")
        toolbar.addStretch()
        # Search box apart from the buttons: it only filters the list.
        self.search = QLineEdit(); self.search.setPlaceholderText(tr("🔍 Filtrar la lista…")); self.search.setObjectName("searchField")
        self.search.setClearButtonEnabled(True); self.search.setFixedWidth(280)
        self.search.textChanged.connect(self.refresh)
        toolbar.addWidget(self.search)
        layout.addLayout(toolbar)
        self.notice = QLabel(); self.notice.setObjectName("filterNotice"); self.notice.hide()
        self.notice.linkActivated.connect(lambda link: self.search.clear())
        layout.addWidget(self.notice)
        self.table = QTableWidget(0, len(columns))
        self.table.setHorizontalHeaderLabels([column[1] for column in columns])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)   # as they are in the project
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().hide()
        self.table.cellDoubleClicked.connect(lambda r, c: self.edit_selected())
        keys = [column[0] for column in columns]
        self.widths = ColumnWidths(self.table, name or ".".join(keys), keys, main or keys[min(1, len(keys) - 1)])
        layout.addWidget(self.table)
        self.refresh()

    def cell(self, row, column):
        """What a column shows of a record."""
        if len(column) > 2:
            return column[2](row)
        key = column[0]
        val = row.get(key, '')
        if isinstance(val, dict):
            val = resolve(val, getattr(self.host, 'editing_language', default_language(self.host.project)), default_language(self.host.project))
        translated = {"cyclic":tr("Cíclico"),"change":tr("Por cambio"),"left":tr("Izquierda"),"right":tr("Derecha"),
            "pending":tr("Pendientes"),"active":tr("Activas"),"history":tr("Histórico"),"events":tr("Eventos")}
        if key=="condition":
            val=OPERATORS.get(val,val)
        elif key in {"mode","side"}:
            val=translated.get(val,val)
        if isinstance(val, list):
            val = ", ".join(str(v) for v in val)
        return val

    def refresh(self, *args):
        needle = self.search.text().casefold()
        everything = self.getter()
        self.rows = [row for row in everything if needle in str(row).casefold()]
        self.notice.setVisible(bool(needle))
        if needle:
            self.notice.setText(tr("Filtro «{text}»: se muestran {len} de {len2} · <a href='clear'>Quitar el filtro</a>", text=self.search.text(), len=len(self.rows), len2=len(everything)))
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(self.rows))
        for index, row in enumerate(self.rows):
            for column, spec in enumerate(self.columns):
                val = self.cell(row, spec)
                text = tr("Sí") if val is True else tr("No") if val is False else str(val)
                item = QTableWidgetItem(text)
                item.setToolTip(text if len(text) < 2000 else text[:2000] + " …")
                item.setData(Qt.ItemDataRole.UserRole,row[self.identity])
                if isinstance(val,(int,float)) and not isinstance(val,bool):
                    item.setData(Qt.ItemDataRole.DisplayRole,val)
                self.table.setItem(index,column,item)
        self.table.setSortingEnabled(True)
        self.widths.measure()

    def selected(self):
        row = self.table.currentRow()
        if row<0 or self.table.item(row,0) is None:
            return None
        key=self.table.item(row,0).data(Qt.ItemDataRole.UserRole)
        return next((record for record in self.rows if record[self.identity]==key),None)

    def edit_selected(self):
        data = self.selected()
        if data:
            self.edit(data)

    def edit(self, previous):
        dialog = RecordDialog(self.host if isinstance(self.host, QWidget) else self, self.title, self.fields(), previous, self.required)
        if self.prepare_dialog:
            self.prepare_dialog(dialog)
        if previous and self.identity in dialog.fields and isinstance(dialog.fields[self.identity], QLineEdit):
            dialog.fields[self.identity].setReadOnly(True)

        def store():
            """Into the project; if it is refused the dialog goes on with what was typed."""
            data = dialog.data()
            rows = copy.deepcopy(self.getter())
            if previous:
                position = next(i for i, row in enumerate(rows) if row[self.identity] == previous[self.identity])
                rows[position].update(data)      # what the form does not show stays
            else:
                rows.append(data)
            def change():
                self.setter(rows)
                if self.store_more:
                    self.store_more(dialog, data)
            try:
                self.host.change(change)
            except ValueError as exc:
                dialog.refuse(exc)
        dialog.validator = store
        if dialog.exec() == EditorDialog.DialogCode.Accepted and not previous:
            self.search.clear()
        self.refresh()

    def delete(self):
        selected = self.selected()
        if selected:
            try:
                self.host.change(lambda: self.setter([r for r in self.getter() if r[self.identity] != selected[self.identity]]))
            except ValueError as exc:
                self.host.refused(exc)


def free_name(base, used):
    """``base_1``, ``base_2``…: the first that is not taken."""
    number = 1
    while f"{base}_{number}" in used:
        number += 1
    return f"{base}_{number}"


def category_fields(used):
    return [text("id", "ID", free_name(tr("categoria"), used)), text("name", tr("Nombre")), color_field("#d74c4c")]


class CategoryField(QWidget):
    """The category of an alarm. A new one is made here and goes into the project with the alarm."""
    changed = Signal()

    def __init__(self, studio, current):
        super().__init__()
        self.studio, self.created = studio, []
        row = QHBoxLayout(self); row.setContentsMargins(0, 0, 0, 0)
        self.input = QComboBox(); row.addWidget(self.input, 1)
        self.button = QPushButton(tr("Nueva…")); self.button.setObjectName("newCategory"); self.button.setAutoDefault(False)
        self.button.clicked.connect(self.create); row.addWidget(self.button)
        self.fill(current)
        self.input.currentIndexChanged.connect(lambda *_: self.changed.emit())

    def categories(self):
        return self.studio.project.alarms["categories"] + self.created

    def fill(self, current):
        self.input.clear()
        default = default_language(self.studio.project)
        for category in self.categories():
            self.input.addItem(resolve(category["name"], self.studio.editing_language, default), category["id"])
        self.input.setPlaceholderText(tr("Elige una categoría") if self.input.count() else tr("No hay ninguna: créala con «Nueva…»"))
        self.input.setCurrentIndex(self.input.findData(current) if current else 0 if self.input.count() else -1)

    def create(self):
        used = {category["id"] for category in self.categories()}
        dialog = RecordDialog(self, tr("Categoría de alarmas"), category_fields(used), required=("id", "name"))
        def check():
            try:
                validate_categories([dict(category, name=category["id"]) for category in self.categories()]
                                    + [dict(dialog.data(), name=dialog.fields["name"].text())])
            except ValueError as exc:
                dialog.refuse(exc)
        dialog.validator = check
        if dialog.exec() == EditorDialog.DialogCode.Accepted:
            self.created.append(dialog.data())
            self.fill(self.created[-1]["id"])

    def record_value(self):
        return self.input.currentData() or ""


def text(key, label, default=""):
    return key, label, "text", default, ()


def numeric(key, label, default=0, integer=False):
    return key, label, "int" if integer else "number", default, ()


def boolean(key, label, default=True):
    return key, label, "bool", default, ()


def choice(key, label, choices, default=None):
    return key, label, "choice", default, choices


def color_field(default="#147d75"):
    return "color", tr("Color"), "color", default, ()


def custom(key, label, factory, default=None):
    return key, label, "custom", default, factory


class OperationalEngineering:
    def __init__(self, host):
        self.host, self.pages = host, []
        self.alarms = QTabWidget()
        self.alarm_definitions = self.records(lambda: host.project.alarms["items"], lambda rows: host.project.alarms.__setitem__("items", rows),
            [("id", "ID"), ("message", tr("Mensaje")), ("tag", tr("Variable")), ("category", tr("Categoría")), ("condition", tr("Condición")), ("threshold", tr("Umbral")), ("priority", tr("Prioridad")), ("enabled", tr("Habilitada"))],
            self.alarm_fields, tr("Alarma"), name="alarms", main="message", required=("id", "message", "tag", "category"),
            prepare_dialog=self.configure_alarm_dialog,
            store_more=lambda dialog, data: host.project.alarms["categories"].extend(copy.deepcopy(dialog.fields["category"].created)))
        self.categories = self.records(lambda: host.project.alarms["categories"], lambda rows: host.project.alarms.__setitem__("categories", rows),
            [("id", "ID"), ("name", tr("Nombre")), ("color", tr("Color"))],
            lambda: category_fields({category["id"] for category in host.project.alarms["categories"]}), tr("Categoría de alarmas"),
            name="categories", required=("id", "name"))
        self.alarms.addTab(self.alarm_definitions, tr("Alarmas"))
        self.alarms.addTab(self.categories, tr("Categorías"))
        # Retention lives in «Ajustes del proyecto → Registros»; the SQLite copy in «Herramientas».
        self.historian = QWidget(); layout = QVBoxLayout(self.historian); layout.setContentsMargins(0, 0, 0, 0)
        hint = QLabel(tr("Cada fichero de registro guarda un grupo de variables con su frecuencia. Las gráficas los consultan "
                      "para mostrar el histórico."))
        hint.setWordWrap(True); hint.setObjectName("muted"); layout.addWidget(hint)
        # A variable is in one file: the ones chosen in a form leave the file they were in.
        self.logs = self.records(lambda: self.host.project.historian["files"],
            lambda rows: self.host.project.historian.__setitem__("files", rows),
            [("id", tr("Fichero")), ("name", tr("Nombre")), ("interval_ms", tr("Frecuencia (ms)")),
             ("count", tr("Cantidad"), lambda row: len(row["variables"])), ("variables", tr("Variables"))],
            self.log_fields, tr("Fichero de registro"), name="recordings", main="variables", required=("id", "name"),
            store_more=lambda dialog, data: recording.assign_all(self.host.project, {tag: data["id"] for tag in data["variables"]}))
        layout.addWidget(self.logs)
        # Trends and alarm viewers are configured from their control on the screen (configure_viewer).
        self.refresh()

    def records(self, *args, **options):
        page = RecordsPage(self.host, *args, **options); self.pages.append(page); return page

    def configure_alarm_dialog(self, dialog):
        tag, op = dialog.fields["tag"], dialog.fields["condition"]
        def kind():
            return (self.host.index.tag(tag.record_value()) or {}).get("type")
        def state(*args):
            current = op.currentData()
            # Until there is a variable every condition is offered: writing its path loses none.
            keys = {"bool": ("true", "false"), "string": (), None: ("true", "false", "high", "low", "equal", "not_equal")}.get(
                kind(), ("high", "low", "equal", "not_equal"))
            op.blockSignals(True); op.clear()
            for key in keys + ("bad_quality",):
                op.addItem(OPERATORS[key],key)
            op.setCurrentIndex(max(0,op.findData(current))); op.blockSignals(False)
            limits()
        def limits(*args):
            dialog.fields["threshold"].setEnabled(op.currentData() in {"high","low","equal","not_equal"})
            dialog.fields["hysteresis"].setEnabled(op.currentData() in {"high","low"})
        tag.changed.connect(state)
        op.currentIndexChanged.connect(limits)
        state()

    def alarm_fields(self):
        used = {alarm["id"] for alarm in self.host.project.alarms["items"]}
        return [text("id", "ID", free_name(tr("alarma"), used)), text("message", tr("Mensaje")),
            custom("tag", tr("Variable"), lambda value: TagField(self.host, value)),
            custom("category", tr("Categoría"), lambda value: CategoryField(self.host, value)),
            choice("condition", tr("Condición"), list(OPERATORS.items()), "high"),
            numeric("threshold", tr("Umbral")), numeric("hysteresis", tr("Histéresis")), numeric("on_delay_ms", tr("Retardo entrada (ms)"), integer=True),
            numeric("off_delay_ms", tr("Retardo salida (ms)"), integer=True), numeric("priority", tr("Prioridad (1–1000)"), 500, True),
            boolean("ack_required", tr("Requiere ACK")), boolean("enabled", tr("Habilitada"))]

    def alarm_view_fields(self):
        return [text("title", tr("Título"), tr("Alarmas")),
            choice("mode", tr("Vista inicial"), [("pending", tr("Pendientes")), ("active", tr("Activas")), ("history", tr("Histórico")), ("events", tr("Eventos"))], "pending"),
            numeric("min_priority", tr("Prioridad mínima"), 1, True),
            ("categories", tr("Categorías"), "multi", [], [(c["id"],c["name"]) for c in self.host.project.alarms["categories"]]),
            ("columns", tr("Columnas"), "multi", DEFAULT_ALARM_COLUMNS, ALARM_COLUMNS), boolean("allow_ack", tr("Permitir ACK"))]

    def edit_alarm_view(self, name):
        """Configuration of one alarm viewer control (each control owns its configuration)."""
        dialog = RecordDialog(self.host, tr("Configurar visor de alarmas"), self.alarm_view_fields(), self.host.project.alarm_views[name])
        dialog.validator = lambda: self.host.change(lambda: self.host.project.alarm_views[name].update(dialog.data()))
        dialog.exec()

    def log_fields(self):
        return [text("id", tr("Fichero"), "registro_"+uuid.uuid4().hex[:6]), text("name", tr("Nombre"), tr("Registro")),
            numeric("interval_ms", tr("Frecuencia (ms)"), 1000, True),
            custom("variables", tr("Variables"), lambda chosen: TagPicker(self.host, chosen, note=self.moved(chosen)), [])]

    def moved(self, before):
        """Says how many of the variables chosen for a file are now in another one."""
        before = set(before)
        def note(chosen):
            recordings = self.host.index.recordings()
            others = [tag for tag in chosen if tag not in before and tag in recordings]
            return tr("En otro registro, pasarán a este ({count}): {names}", count=len(others),
                      names=", ".join(others[:5]) + (" …" if len(others) > 5 else "")) if others else ""
        return note

    def backup(self):
        from .storage import ArchiveReader, database_path
        from .viewers import READERS
        sources = [database_path(self.host.project)] + sorted((self.host.project.root / "runtime" / "records").rglob("*.sqlite3"))
        sources = [p for p in sources if p.exists()]
        if not sources:
            self.host.error(tr("No hay archivos SQLite para copiar"))
            return
        labels = [str(p.relative_to(self.host.project.root / "runtime")) for p in sources]
        selected, ok = QInputDialog.getItem(self.host, tr("Copia SQLite"), tr("Archivo"), labels, 0, False)
        if not ok:
            return
        source = sources[labels.index(selected)]
        filename, _ = QFileDialog.getSaveFileName(self.host, tr("Copia SQLite"), source.name, tr("SQLite (*.sqlite3)"))
        if not filename:
            return
        future = READERS.submit(ArchiveReader(source).backup, filename)
        timer = QTimer(self.historian)
        def completed():
            if not future.done():
                return
            timer.stop(); timer.deleteLater()
            try:
                future.result(); self.host.statusBar().showMessage(tr("Copia SQLite guardada"), 5000)
            except Exception as exc:
                self.host.error(exc)
        timer.timeout.connect(completed); timer.start(100)

    def refresh(self):
        for page in self.pages:
            page.refresh()

    def edit_trend(self, name):
        """Configuration of one trend control (each control owns its configuration)."""
        draft = copy.deepcopy(self.host.project.trends[name])
        dialog = EditorDialog(self.host); dialog.setWindowTitle(tr("Configurar gráfica")); dialog.resize(880, 570)
        layout = QVBoxLayout(dialog); form = QFormLayout()
        from .project_text_editor import ProjectTextField
        title = ProjectTextField(self.host, draft['title'])
        title.setObjectName("trendTitle")
        seconds = QSpinBox(); seconds.setRange(10, 31536000); seconds.setValue(draft.get("window_seconds", 600))
        for label, widget in ((tr("Título"), title), (tr("Ventana (s)"), seconds)):
            form.addRow(label, widget)
        layout.addLayout(form); tabs = QTabWidget(); layout.addWidget(tabs)
        studio, tags, default = self.host, self.host.index.tags(), default_language(self.host.project)
        class DraftHost:
            """What the lists edit: the draft of this dialog. The project gets it when it is accepted."""
            project = studio.project
            editing_language = studio.editing_language
            def change(inner, callback):
                before = copy.deepcopy(draft)
                try:
                    callback()
                    named = localized(draft, default, default)
                    validate_axes(named["axes"]); validate_curves(named, tags)
                except ValueError:
                    draft.clear(); draft.update(before)
                    raise
                axes.refresh(); curves.refresh()
            refused = staticmethod(studio.error)
        holder = DraftHost()
        def axis_choices():
            return [(a["id"], resolve(a.get('title', a['id']), studio.editing_language, default_language(studio.project))) for a in draft["axes"]]
        def recorded(curve):
            return recording.describe(studio.project, studio.index.recordings().get(curve["tag"]))
        def live_only(chosen):
            live = [tag for tag in chosen if tag not in studio.index.recordings()]
            return tr("Solo tiempo real, sin histórico: {names}", names=", ".join(live[:5]) + (" …" if len(live) > 5 else "")) if live else ""
        def add_curves():
            """Several at once, each one with the colour least used."""
            row = QWidget(); line = QHBoxLayout(row); line.setContentsMargins(0, 0, 0, 0)
            axis = QComboBox(); axis.setObjectName("curveAxis")
            for identifier, axis_title in axis_choices():
                axis.addItem(axis_title, identifier)
            line.addWidget(QLabel(tr("Eje de las curvas nuevas"))); line.addWidget(axis); line.addStretch()
            chooser = TagPickerDialog(studio, tr("Añadir curvas"), dialog, row, note=live_only,
                                      options=of_kinds(studio, NUMERIC, {curve["tag"] for curve in draft["curves"]}))
            if chooser.exec() != EditorDialog.DialogCode.Accepted:
                return
            chosen, target = chooser.picker.chosen(), axis.currentData()
            def add():
                for tag in chosen:
                    colors = [curve.get("color") for curve in draft["curves"]]
                    draft["curves"].append(dict(id=free_name("curve", {curve["id"] for curve in draft["curves"]}), tag=tag, axis=target, color=min(CURVE_COLORS, key=colors.count),
                                                width=2, visible=True))
            holder.change(add)       # with those offered it is always valid
        axes = RecordsPage(holder, lambda: draft["axes"], lambda rows: draft.__setitem__("axes", rows),
            [("id", "ID"), ("title", tr("Título")), ("side", tr("Lado")), ("auto", tr("Auto")), ("min", tr("Mínimo")), ("max", tr("Máximo")), ("visible", tr("Visible"))],
            lambda: [text("id", "ID"), text("title", tr("Título")), choice("side", tr("Lado"), [("left", tr("Izquierda")), ("right", tr("Derecha"))], "left"),
                boolean("auto", tr("Escala automática")), numeric("min", tr("Mínimo")), numeric("max", tr("Máximo"), 100), boolean("visible", tr("Visible"))], tr("Eje"), name="axes", required=("id", "title"))
        curves = RecordsPage(holder, lambda: draft["curves"], lambda rows: draft.__setitem__("curves", rows),
            [("id", "ID"), ("tag", tr("Variable")), ("recorded", tr("Histórico"), recorded), ("axis", tr("Eje")), ("color", tr("Color")), ("width", tr("Grosor")), ("visible", tr("Visible"))],
            lambda: [text("id", "ID"), custom("tag", tr("Variable"), lambda value: TagField(studio, value, lambda: of_kinds(studio, NUMERIC))),
                choice("axis", tr("Eje"), axis_choices()), color_field(),
                numeric("width", tr("Grosor"), 2), boolean("visible", tr("Visible"))], tr("Curva"), name="curves", required=("tag",), add=add_curves)
        tabs.addTab(axes, tr("Ejes")); tabs.addTab(curves, tr("Curvas"))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr("Aceptar"))
        def save():
            draft.update(title=title.translated_value(), window_seconds=seconds.value())
            self.host.change(lambda: self.host.project.trends.__setitem__(name, copy.deepcopy(draft)))
        dialog.validator = save
        buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject); layout.addWidget(buttons)
        dialog.exec()
