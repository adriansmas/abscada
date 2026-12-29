"""Alarm control of the operation screens: pending, active, history and events."""
import json
import time
from PySide6.QtCore import QAbstractTableModel, QDateTime, QItemSelection, QItemSelectionModel, QModelIndex, Qt
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHeaderView, QLabel, QLineEdit, QMenu, QPushButton,
    QSpinBox, QTableView, QToolButton, QVBoxLayout, QWidget)
from .alarms import state
from .flow_layout import FlowLayout
from .i18n import tr, tr_existing
from .operational_config import ALARM_COLUMNS, DEFAULT_ALARM_COLUMNS
from .paint_objects import color
from .project_languages import default_language, resolve
from .runtime_language_ui import runtime_ui
from .storage import ArchiveReader, database_path
from .viewer_tools import COMMANDS, READERS, ElidedLabel, Viewer, csv_export, date_edit, quality_text, seconds_of, stamp, utc

LIMIT = 2000
# Windows that end now and move with the time, in seconds; "dates" is the one the operator sets.
RANGES = ((3600, tr("Última hora")), (8 * 3600, tr("Últimas 8 horas")), (86400, tr("Últimas 24 horas")),
          (7 * 86400, tr("Últimos 7 días")), (30 * 86400, tr("Últimos 30 días")), ("dates", tr("Entre fechas…")))
# Of an event, whatever columns were chosen for the viewer: without them it says nothing.
EVENT_COLUMNS = ("event_at", "state", "actor", "comment", "entered_at")
# What happened, who did it and why come before the details of the alarm.
EVENT_ORDER = ("event_at", "state", "priority", "category", "message", "tag", "actor", "comment", "entered_at", "returned_at", "ack_at", "quality")
TIMES = ("event_at", "entered_at", "returned_at", "ack_at")
MESSAGE_WIDTH = 180


def pending(row):
    return bool(row["ack_required"]) and row["ack_at"] is None


class AlarmTable(QAbstractTableModel):
    """Rows of the archive as the operator reads them. Texts are made when they are shown."""
    COLUMNS = [("event_at", tr("Hora del evento")), *ALARM_COLUMNS, ("comment", tr("Comentario"))]
    KEYS = [key for key, _ in COLUMNS]

    def __init__(self, viewer):
        super().__init__(viewer)
        self.viewer = viewer
        self.rows = []
        self.events = False
        self.order = None            # (key, descending) chosen by the operator; None: the natural one

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.KEYS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation != Qt.Orientation.Horizontal or role != Qt.ItemDataRole.DisplayRole:
            return None
        key, title = self.COLUMNS[section]
        with self.viewer.speaking():
            if key == "state":
                return tr("Evento") if self.events else tr("Estado")
            if key == "entered_at" and self.events:
                return tr("Entrada de la alarma")
            return tr_existing(title)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row, key = self.rows[index.row()], self.KEYS[index.column()]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return self.viewer.cell(row, key)
        if role == Qt.ItemDataRole.UserRole:
            return row["id"]
        if role == Qt.ItemDataRole.ForegroundRole and pending(row):
            return color(self.viewer.category_colors.get(row["category"], "#d74c4c"))
        if role == Qt.ItemDataRole.FontRole and pending(row):
            return self.viewer.pending_font
        return None

    @staticmethod
    def identity(row):
        return row["id"], row.get("event_id")

    def natural_order(self):
        if self.events:
            return "event_at", True
        return ("entered_at", True) if self.viewer.historical() else ("priority", True)

    def show(self, rows, events):
        """Replace the rows; the selected ones that remain stay selected."""
        self.events = events
        view = self.viewer.table
        chosen = {self.identity(self.rows[index.row()]) for index in view.selectionModel().selectedRows()}
        scroll = view.verticalScrollBar().value()
        self.beginResetModel()
        self.rows = rows
        self._arrange()
        self.endResetModel()
        self._select(chosen)
        view.verticalScrollBar().setValue(scroll)

    def _select(self, identities):
        selection = QItemSelection()
        for number, row in enumerate(self.rows):
            if self.identity(row) in identities:
                selection.select(self.index(number, 0), self.index(number, len(self.KEYS) - 1))
        flags = QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows
        self.viewer.table.selectionModel().select(selection, flags)

    def _arrange(self):
        # The archive already gives them by time (or by priority and time): equal ones keep that.
        if self.order is not None:
            key, descending = self.order
            self.rows.sort(key=lambda row: self.viewer.sort_value(row, key), reverse=descending)
        key, descending = self.order or self.natural_order()
        header = self.viewer.table.horizontalHeader()
        header.blockSignals(True)
        header.setSortIndicator(self.KEYS.index(key), Qt.SortOrder.DescendingOrder if descending else Qt.SortOrder.AscendingOrder)
        header.blockSignals(False)

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):
        if column < 0:
            return
        self.order = (self.KEYS[column], order == Qt.SortOrder.DescendingOrder)
        self.show(self.rows, self.events)

    def qualities_changed(self):
        if self.rows:
            column = self.KEYS.index("quality")
            self.dataChanged.emit(self.index(0, column), self.index(len(self.rows) - 1, column))


@runtime_ui
class AlarmViewer(Viewer):
    def __init__(self, project, runtime=None, config=None, example=None):
        super().__init__(project, runtime, example)
        self.config = config or dict(title=tr("Alarmas"), mode="pending", categories=[], min_priority=1, allow_ack=True)
        self.reader = ArchiveReader(database_path(project))
        self.rows, self.more = [], False      # as they came from the archive, and whether it had more
        self.future = self.ack_future = None
        self.old, self.next_old = {}, 0.0     # variables not read again for too long (Runtime.stale)
        self.next_query = 0.0
        self.queried = None                   # (settings, alarm revision) of what is shown
        self.notice_until = 0.0
        self.shown_mode = None
        self.period = None                    # seconds until now, or the two dates that were asked for
        self.definitions = {alarm["id"]: alarm for alarm in project.alarms["items"]}
        self.category_colors = {c["id"]: c.get("color", "#d74c4c") for c in project.alarms["categories"]}
        self.displayed_language = self.language()
        self.build()
        self.reload()
        if example:
            self.show_example()
        self.begin()

    # -- controls ----------------------------------------------------------
    def build(self):
        layout = QVBoxLayout(self); layout.setContentsMargins(6, 5, 6, 5); layout.setSpacing(4)
        toolbar = FlowLayout(spacing=4)
        self.mode = QComboBox()
        for key, label in (("pending", tr("Pendientes")), ("active", tr("Activas")), ("history", tr("Histórico")), ("events", tr("Eventos"))):
            self.mode.addItem(label, key)
        self.mode.setCurrentIndex(max(0, self.mode.findData(self.config.get("mode", "pending"))))
        self.range = QComboBox()
        for key, label in RANGES:
            self.range.addItem(tr_existing(label), key)
        self.range.setCurrentIndex(self.range.findData(86400))
        self.range.setToolTip(tr("Hasta ahora: avanza sola con lo que va ocurriendo. Entre fechas: se queda en las que elijas"))
        self.search = QLineEdit(); self.search.setPlaceholderText(tr("Mensaje, variable o ID…")); self.search.setMinimumWidth(130)
        self.filters_button = QToolButton(); self.filters_button.setText(tr("Filtros")); self.filters_button.setCheckable(True)
        self.filters_button.setToolTip(tr("Categoría y prioridad mínima"))
        self.filters_wanted = None    # chosen by the operator; None: as it fits
        self.filters_button.clicked.connect(self.toggle_filters)
        self.columns_button = QToolButton(); self.columns_button.setText(tr("Columnas ▾"))
        self.columns_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.columns_button.setMenu(QMenu(self.columns_button))
        self.export = QPushButton(tr("CSV")); self.export.clicked.connect(self.export_csv)
        for widget in (self.mode, self.range, self.search, self.filters_button, self.columns_button, self.export):
            toolbar.addWidget(widget)
        layout.addLayout(toolbar)

        self.category = QComboBox(); self.category.addItem(tr("Todas las categorías"), "")
        allowed = self.config.get("categories", [])
        for category in self.project.alarms["categories"]:
            if not allowed or category["id"] in allowed:
                self.category.addItem(self.project_text(category["name"]), category["id"])
        self.priority = QSpinBox(); self.priority.setRange(1, 1000); self.priority.setPrefix(tr("Prioridad ≥ "))
        self.priority.setValue(self.config.get("min_priority", 1))
        self.filters = QWidget(); row = FlowLayout(spacing=4); self.filters.setLayout(row)
        for widget in (self.category, self.priority):
            row.addWidget(widget)
        layout.addWidget(self.filters)

        now = time.time()
        self.start, self.end = date_edit(now - 86400), date_edit(now)
        self.apply = QPushButton(tr("Consultar")); self.apply.clicked.connect(self.reload)
        self.dates = QWidget(); row = FlowLayout(spacing=4); self.dates.setLayout(row)
        for widget in (QLabel(tr("Desde")), self.start, QLabel(tr("Hasta")), self.end, self.apply):
            row.addWidget(widget)
        layout.addWidget(self.dates)
        self.warning = QLabel(); self.warning.setObjectName("warning"); self.warning.setWordWrap(True); self.warning.hide()
        layout.addWidget(self.warning)

        self.table = QTableView()
        self.model = AlarmTable(self)
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True); self.table.setWordWrap(False)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setTabKeyNavigation(False)     # Tab goes on to the acknowledgement
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header = self.table.horizontalHeader()
        header.setResizeContentsPrecision(0)      # the rows in sight, not two thousand
        header.setHighlightSections(False)
        self.table.setSortingEnabled(True)
        self.widths, self.fitting = {}, False     # columns the operator has resized
        header.sectionResized.connect(self.keep_width)
        self.table.selectionModel().selectionChanged.connect(self.update_buttons)
        layout.addWidget(self.table, 1)

        chosen = set(self.config.get("columns", DEFAULT_ALARM_COLUMNS))
        self.columns = {False: set(chosen), True: chosen | set(EVENT_COLUMNS)}   # by whether they are events

        footer = FlowLayout(spacing=4)
        self.count = QLabel(); footer.addWidget(self.count)
        self.actor = QLineEdit(tr("Operador")); self.actor.setFixedWidth(120)
        self.actor.setPlaceholderText(tr("Operador")); self.actor.setToolTip(tr("Quién reconoce"))
        self.comment = QLineEdit(); self.comment.setPlaceholderText(tr("Comentario de ACK")); self.comment.setMinimumWidth(140)
        self.ack = QPushButton(); self.ack.clicked.connect(self.ack_selected)
        self.ack_visible = QPushButton(); self.ack_visible.clicked.connect(self.ack_all_visible)
        for widget in (self.actor, self.comment, self.ack, self.ack_visible):
            footer.addWidget(widget)
            widget.setVisible(bool(self.runtime or self.example) and self.config.get("allow_ack", True))
        layout.addLayout(footer)
        self.result = ElidedLabel(); self.result.hide(); layout.addWidget(self.result)

        self.mode.currentIndexChanged.connect(self.reload); self.category.currentIndexChanged.connect(self.reload)
        self.priority.valueChanged.connect(self.reload); self.range.currentIndexChanged.connect(self.reload)
        self.search.textChanged.connect(self.populate)
        self.start.dateTimeChanged.connect(self.dates_set); self.end.dateTimeChanged.connect(self.dates_set)

    def speaking(self):
        """Language of the operator, for what Qt asks the model outside of the viewer's own methods."""
        from .i18n import using_language
        return using_language(self.language())

    def project_text(self, value):
        return resolve(value, self.language(), default_language(self.project))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def showEvent(self, event):
        super().showEvent(event)
        self.fit()

    def fit(self):
        shown = (self.width() >= 700 and self.height() >= 380) if self.filters_wanted is None else self.filters_wanted
        self.filters.setVisible(shown); self.filters_button.setChecked(shown)
        self.fit_columns()

    def toggle_filters(self, shown):
        self.filters_wanted = shown
        self.fit()

    def keep_width(self, column, old, new):
        if not self.fitting and new:
            self.widths[column] = new

    def fit_columns(self):
        """Every column as wide as what it shows; the message takes what is left, never less than
        what can be read: then the table scrolls sideways."""
        self.fitting = True
        used, message = 0, self.model.KEYS.index("message")
        for column in range(self.model.columnCount()):
            if self.table.isColumnHidden(column) or column == message:
                continue
            width = self.widths.get(column) or max(self.table.sizeHintForColumn(column), self.table.horizontalHeader().sectionSizeHint(column)) + 4
            self.table.setColumnWidth(column, min(width, 320) if column not in self.widths else width)
            used += self.table.columnWidth(column)
        least = max(MESSAGE_WIDTH, min(self.table.sizeHintForColumn(message) + 4, 2 * MESSAGE_WIDTH))
        self.table.setColumnWidth(message, self.widths.get(message) or max(least, self.table.viewport().width() - used))
        self.fitting = False

    def show_columns(self):
        """The columns and their menu for the present view."""
        events = self.mode.currentData() == "events"
        shown = self.columns[events]
        self.fitting = True
        menu = self.columns_button.menu()
        menu.clear()
        for number, (key, _) in enumerate(self.model.COLUMNS):
            if not events and key in ("event_at", "comment"):
                self.table.setColumnHidden(number, True)
                continue
            action = menu.addAction(self.model.headerData(number, Qt.Orientation.Horizontal))
            action.setCheckable(True); action.setChecked(key in shown)
            action.toggled.connect(lambda checked, key=key: self.set_column(key, checked))
            self.table.setColumnHidden(number, key not in shown)
        header = self.table.horizontalHeader()
        for place, key in enumerate(EVENT_ORDER if events else self.model.KEYS):
            header.moveSection(header.visualIndex(self.model.KEYS.index(key)), place)
        self.fitting = False

    def set_column(self, key, shown):
        columns = self.columns[self.mode.currentData() == "events"]
        columns.add(key) if shown else columns.discard(key)
        self.fitting = True
        self.table.setColumnHidden(self.model.KEYS.index(key), not shown)
        self.fit_columns()

    # -- query -------------------------------------------------------------
    def historical(self):
        return self.mode.currentData() in {"history", "events"}

    def dates_set(self, *args):
        """A date changed: from here on the period is the chosen one, not one that ends now."""
        self.range.setCurrentIndex(self.range.findData("dates"))

    def reload(self, *args):
        historical = self.historical()
        self.period = None
        if historical:
            fixed = self.range.currentData() == "dates"
            self.period = (seconds_of(self.start), seconds_of(self.end)) if fixed else self.range.currentData()
        self.range.setVisible(historical)
        self.dates.setVisible(isinstance(self.period, tuple))
        events = self.mode.currentData() == "events"
        if self.shown_mode != self.mode.currentData():
            # Another view: its columns, by its own time, and none of the rows of the previous one.
            self.shown_mode = self.mode.currentData()
            self.model.order = None
            self.rows, self.more = [], False
            self.model.show([], events)
            self.show_columns()
            self.populate()
        self.next_query = 0.0
        self.queried = None

    def settings(self):
        """What the query depends on, apart from the time that goes by."""
        selected = self.category.currentData()
        categories = (selected,) if selected else tuple(self.config.get("categories", []))
        return self.mode.currentData(), categories, max(self.priority.value(), self.config.get("min_priority", 1)), self.period

    def poll(self):
        if self.closed:
            return
        self.translate()
        self.finish_ack()
        self.finish_query()
        if self.runtime and time.monotonic() >= self.next_old:
            self.old, self.next_old = self.runtime.stale(), time.monotonic() + 1
        if self.qualities() != self.shown_qualities:
            self.shown_qualities = self.qualities()
            self.model.qualities_changed()
        if self.result.isVisibleTo(self) and time.monotonic() >= self.notice_until:
            self.result.hide()
        self.show_session()
        if self.future is None and time.monotonic() >= self.next_query and self.isVisible():
            self.ask()

    def ask(self):
        settings, now = self.settings(), time.time()
        mode, categories, priority, period = settings
        if period is None:
            start, end = 0, 1e20
        elif isinstance(period, tuple):
            start, end = period
            if start >= end:
                self.rows, self.more = [], False
                self.populate()
                self.say(tr("El inicio debe ser anterior al final"))
                self.next_query = float("inf")
                return
        else:
            start, end = now - period, now
            # They are not on screen: they start from here if the operator asks for dates.
            for widget, value in ((self.start, start), (self.end, end)):
                widget.blockSignals(True)
                widget.setDateTime(QDateTime.fromMSecsSinceEpoch(int(value * 1000)))
                widget.blockSignals(False)
        revision = getattr(getattr(self.runtime, "operations", None), "alarm_revision", None)
        # What is shown changes only when an alarm enters, returns or is acknowledged; a period
        # that already ended does not even then.
        if self.queried is not None and self.queried[0] == settings and (
                (revision is not None and self.queried[1] == revision) or (isinstance(period, tuple) and end < now)):
            self.next_query = time.monotonic() + 0.5
            return
        self.queried = (settings, revision)
        reader = self.reader
        self.future = READERS.submit(lambda: (settings, reader.alarms(mode, categories, priority, start, end, LIMIT + 1)))
        self.next_query = time.monotonic() + (0.5 if revision is not None else 1)

    def finish_query(self):
        if self.future is None or not self.future.done():
            return
        future, self.future = self.future, None
        try:
            settings, rows = future.result()
        except Exception as exc:
            self.queried = None
            self.next_query = time.monotonic() + 1
            self.say(str(exc))
            return
        if settings != self.settings():
            return
        more = len(rows) > LIMIT
        rows = rows[:LIMIT]
        # The same rows: the table stays as it is.
        if rows != self.rows or more != self.more:
            self.rows, self.more = rows, more
            self.populate()

    def translate(self):
        code = self.language()
        if self.displayed_language != code:
            names = {c["id"]: self.project_text(c["name"]) for c in self.project.alarms["categories"]}
            for index in range(1, self.category.count()):
                self.category.setItemText(index, names.get(self.category.itemData(index), ""))
            self.show_columns()
            self.populate()
        self.displayed_language = code

    # -- rows --------------------------------------------------------------
    def message(self, row):
        text = self.definitions.get(row["alarm_id"], {}).get("message", row["message"])
        if isinstance(text, str) and text.startswith("{"):
            try:
                text = json.loads(text)
            except ValueError:
                pass
        return self.project_text(text)

    def quality(self, row):
        if self.example:
            return "good"
        try:
            return ("stale" if row["tag"] in self.old else self.runtime.sample(row["tag"]).quality) if self.runtime else None
        except KeyError:
            return None

    def qualities(self):
        """Present quality of the variable of each row, if that column is shown."""
        if "quality" not in self.columns[self.model.events]:
            return ()
        return tuple(self.quality(row) for row in self.model.rows)

    def cell(self, row, key):
        if key == "category":
            return self.category_names.get(row["category"], row["category"])
        if key == "message":
            return self.message(row)
        if key == "state":
            event = row.get("event")
            if event:
                return {"incoming": tr("Entrada"), "outgoing": tr("Salida"), "ack": tr("Reconocimiento"), "disabled": tr("Deshabilitada")}.get(event, event)
            return ("● " if pending(row) else "✓ " if row["ack_at"] is not None else "") + state(row)
        if key in TIMES:
            return stamp(row.get("timestamp") if key == "event_at" else row[key])
        if key == "actor":
            # Of an event, who did it. The ACK of the occurrence is another event.
            return (row["actor"] if "event" in row else row["ack_by"]) or "—"
        if key == "quality":
            quality = self.quality(row)
            return quality_text(quality) if quality else "—"
        return str(row.get(key, ""))

    def sort_value(self, row, key):
        if key == "priority":
            return row["priority"]
        if key in TIMES:
            return (row.get("timestamp") if key == "event_at" else row[key]) or 0
        return self.cell(row, key).casefold()

    def populate(self, *args):
        self.pending_font = self.table.font(); self.pending_font.setBold(True)
        self.category_names = {c["id"]: self.project_text(c["name"]) for c in self.project.alarms["categories"]}
        needle = self.search.text().casefold()
        rows = [row for row in self.rows if not needle or needle in f"{self.message(row)} {row['tag']} {row['alarm_id']}".casefold()]
        self.model.show(rows, self.mode.currentData() == "events")
        self.shown_qualities = self.qualities()
        self.fit_columns()
        self.count.setText(tr("{count} registros", count=len(rows)))
        self.warning.setText(tr("Hay más de {limit} registros y solo se ven los {limit} primeros: acota las fechas, la categoría o la prioridad", limit=LIMIT))
        self.warning.setVisible(self.more)
        self.show_session()
        self.update_buttons()

    # -- acknowledgement ---------------------------------------------------
    def security(self):
        security = getattr(self.runtime, "security", None)
        return security if security is not None and security.enabled else None

    def show_session(self):
        if self.security():
            # The ACK is signed by the logged-in operator, not by a free text field.
            session = self.runtime.session
            self.actor.setReadOnly(True)
            self.actor.setText(session.user if session else tr("Sin sesión"))

    def recipients(self, selected):
        """The occurrences still to be acknowledged among the selected rows, or all the shown ones."""
        rows = self.model.rows
        if selected:
            rows = [rows[index.row()] for index in self.table.selectionModel().selectedRows()]
        return {row["id"] for row in rows if pending(row)}

    def update_buttons(self, *args):
        able = bool(self.example) or (self.runtime is not None and self.runtime.operations is not None and self.config.get("allow_ack", True))
        able = able and self.ack_future is None
        selected, shown = self.recipients(True), self.recipients(False)
        self.ack.setText(tr("Reconocer selección ({count})", count=len(selected)))
        self.ack_visible.setText(tr("Reconocer todas ({count})", count=len(shown)))
        self.ack.setEnabled(bool(able and selected)); self.ack_visible.setEnabled(bool(able and shown))

    def acknowledge(self, ids):
        if self.ack_future is not None or not self.runtime or not self.runtime.operations or not ids:
            return
        actor, security = self.actor.text().strip(), self.security()
        if security:
            session = self.runtime.session
            if not security.permits(session, "acknowledge"):
                self.say(tr("Inicia sesión con un usuario que pueda reconocer alarmas"))
                return
            security.touch(session)
            actor = session.user
        if not actor:
            self.say(tr("Escribe el nombre del operador que reconoce"))
            return
        self.ack_comment = self.comment.text()
        self.ack_future = COMMANDS.submit(self.runtime.operations.acknowledge, set(ids), actor, self.ack_comment.strip())
        self.update_buttons()

    def finish_ack(self):
        if self.ack_future is None or not self.ack_future.done():
            return
        future, self.ack_future = self.ack_future, None
        # Whatever the answer (even a timeout), the table shows what the archive really holds.
        self.next_query, self.queried = 0.0, None
        try:
            count = future.result()
        except Exception as exc:
            self.say(str(exc))
        else:
            # The next one starts without the comment of this one, unless it is already being typed.
            if self.comment.text() == self.ack_comment:
                self.comment.clear()
            self.table.clearSelection()
            self.say(tr("Alarmas reconocidas: {count}", count=count))
        self.update_buttons()

    def ack_selected(self):
        self.acknowledge(self.recipients(True))

    def ack_all_visible(self):
        self.acknowledge(self.recipients(False))

    def say(self, text):
        """What came of the last thing asked for, for a while."""
        self.result.setText(text)
        self.result.show()
        self.notice_until = time.monotonic() + 8

    # -- export ------------------------------------------------------------
    def export_csv(self):
        """The rows of the table, in its order and with its texts; times in UTC."""
        columns = ["alarm_id", "message", "category", "priority", "tag", "state", "entered_at", "returned_at", "ack_at", "ack_by", "value"]
        events = self.model.events
        if events:
            columns = ["timestamp", "event", "actor", "comment"] + [key for key in columns if key != "state"]
        rows = []
        for row in self.model.rows:
            line = dict(row, message=self.cell(row, "message"), category=self.cell(row, "category"))
            if not events:
                line["state"] = state(row)
            for key in ("entered_at", "returned_at", "ack_at", "timestamp"):
                if key in line:
                    line[key] = utc(line[key])
            rows.append(line)
        csv_export(self, rows, columns, "eventos.csv" if events else "alarmas.csv")

    def show_example(self):
        """The first alarms of the project as if they had happened, for the picture in Studio."""
        from datetime import datetime
        noon = datetime(2026, 1, 1, 12).timestamp()
        allowed, least = self.config.get("categories", []), self.config.get("min_priority", 1)
        alarms = [a for a in self.project.alarms["items"] if (not allowed or a["category"] in allowed) and a.get("priority", 500) >= least]
        mode, rows = self.mode.currentData(), []
        for number, alarm in enumerate(alarms[:12]):
            at = noon - 97 * number
            row = dict(id=number, alarm_id=alarm["id"], message=alarm["message"], category=alarm["category"], priority=alarm.get("priority", 500),
                       tag=alarm["tag"], entered_at=at, returned_at=at + 60 if mode in ("history", "events") else None,
                       ack_at=None if number % 2 == 0 else at + 30, ack_by=None if number % 2 == 0 else tr("Operador"), ack_required=1, value="1")
            if mode == "events":
                row.update(event_id=number, event=("incoming", "ack", "outgoing")[number % 3], timestamp=at, comment="",
                           actor=tr("Operador") if number % 3 == 1 else "")
            rows.append(row)
        if mode in ("pending", "active"):
            rows.sort(key=lambda row: -row["priority"])
        self.rows = rows
        self.populate()
