"""Diagnosis of the communications in operation: which signals have no valid value and why, and
how each connection is doing, in words a maintenance technician can act on."""
import time
from PySide6.QtCore import QAbstractTableModel, QItemSelection, QItemSelectionModel, QModelIndex, Qt, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPushButton, QScrollArea, QTableView, QTabWidget, QVBoxLayout, QWidget)
from .i18n import tr
from .paint_objects import color
from .connectors import definition
from .runtime_language_ui import runtime_ui
from .viewer_tools import csv_export, stamp, utc

# A connection that is up and has gone this long without any valid value is not working.
MUTE_SECONDS = 5
REFRESH_SECONDS = 2
# Real period from which it is worth saying: this much more than the configured one, and never
# for what any computer may take now and then.
LATE, JITTER_MS = 1.5, 100


def cause_text(cause):
    return {"disconnected": tr("Sin conexión con el equipo"), "address": tr("El equipo rechaza la dirección"),
            "no_answer": tr("Falló su última lectura"), "unread": tr("Todavía sin leer"), "value": tr("Valor no válido"),
            "uncertain": tr("El equipo lo da por incierto"), "stale": tr("Dato antiguo")}.get(cause, cause)


CAUSES = ("disconnected", "address", "no_answer", "unread", "value", "uncertain", "stale")


def duration(seconds):
    """«0,4 s», «12 s», «3 min», «5 h 20 min», «2 días 3 h»."""
    if seconds < 1:
        return tr("{count} ms", count=round(seconds * 1000))
    if seconds < 120:
        return tr("{count} s", count=round(seconds))
    minutes = int(seconds // 60)
    if minutes < 120:
        return tr("{count} min", count=minutes)
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return tr("{hours} h {minutes} min", hours=hours, minutes=minutes)
    return tr("{days} días {hours} h", days=hours // 24, hours=hours % 24)


def signals_by_connection(runtime):
    """How many variables each connection has."""
    totals = {cid: 0 for cid in runtime.diagnostics()}
    for tag in runtime.tags.values():
        if tag.get("binding"):
            totals[tag["binding"]["connection"]] += 1
    return totals


def is_mute(values, invalid, total):
    """Whether a connection is up and gives nothing of use: whatever its link says, it is not
    working. Just connected, it has MUTE_SECONDS to finish its first reading."""
    if not values["connected"] or not total or invalid < total:
        return False
    return values["silent"] or min(values["without_data_ms"], values["connected_ms"]) >= MUTE_SECONDS * 1000


def assessment(values, invalid, total):
    """``(attention, text)``: how a connection is doing and what to look at first."""
    if not values["connected"]:
        return True, tr("No hay conexión con el equipo. Comprueba que está encendido, el cable o la red, y la dirección y el puerto de la conexión.")
    if not total:
        return False, tr("Conectada. Ninguna variable usa esta conexión.")
    if invalid == total:
        if not is_mute(values, invalid, total):
            return False, tr("Acaba de conectar y todavía no ha terminado la primera lectura.")
        if values["silent"]:
            return True, tr("El equipo ha dejado de contestar sin cerrar la conexión: los valores son los últimos que dio.")
        return True, tr("El equipo acepta la conexión, pero no da ningún dato válido. Mira la causa de sus señales: suelen ser las direcciones, el número de esclavo o los permisos de acceso del equipo.")
    said = []
    if invalid:
        said.append(tr("Funciona, pero algunas de sus señales no tienen dato válido. Mira la causa de cada una en la otra pestaña."))
    period, work, poll = values["period_p95_ms"] or 0, values["cycle_p95_ms"] or 0, values["poll_ms"]
    late = period > max(LATE * poll, poll + JITTER_MS)
    if late and work > poll:
        said.append(tr("Leer todas sus variables cuesta más que el periodo configurado, así que los datos llegan más despacio. Sube el periodo o lee menos variables, mejor si sus direcciones son seguidas."))
    elif late:
        said.append(tr("El equipo responde a tiempo, pero las lecturas empiezan tarde: el ordenador está demasiado cargado."))
    return bool(said), "\n".join(said) or tr("Funciona con normalidad.")


class SignalTable(QAbstractTableModel):
    KEYS = ("name", "connection", "address", "cause", "reason", "last_good", "age")

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.rows = []
        self.now = time.time()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.KEYS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation != Qt.Orientation.Horizontal or role != Qt.ItemDataRole.DisplayRole:
            return None
        with self.window.speaking():
            return (tr("Variable"), tr("Equipo"), tr("Dirección"), tr("Causa"), tr("Detalle"), tr("Último dato bueno"), tr("Antigüedad"))[section]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            with self.window.speaking():
                return self.text(self.rows[index.row()], self.KEYS[index.column()])
        return None

    def text(self, row, key):
        if key == "cause":
            return cause_text(row["cause"])
        if key == "connection":
            return row["connection"] or tr("Interna")
        if key == "last_good":
            return stamp(row["last_good"])[:-4] if row["last_good"] is not None else tr("Nunca") if row["connection"] else "—"
        if key == "age":
            return "—" if row["last_good"] is None else duration(max(0, self.now - row["last_good"]))
        return row[key]


@runtime_ui
class CommunicationsWindow(QWidget):
    def __init__(self, runtime, owner):
        super().__init__(owner, Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.runtime, self.project = runtime, runtime.project
        self.total = signals_by_connection(runtime)
        self.readings, self.invalid = [], {}
        self.order = ("connection", False)
        self.next_refresh = 0.0
        self.build()
        self.displayed_language = runtime.language
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.resize(1120, 560)

    def speaking(self):
        from .i18n import using_language
        return using_language(self.runtime.language)

    # -- controls ----------------------------------------------------------
    def build(self):
        self.setWindowTitle(tr("Diagnóstico de comunicaciones"))
        layout = QVBoxLayout(self)
        self.pages = QTabWidget(); layout.addWidget(self.pages)
        self.pages.addTab(self.build_signals(), tr("Señales sin dato válido"))
        self.pages.addTab(self.build_connections(), tr("Conexiones"))
        self.pages.currentChanged.connect(self.refresh)

    @staticmethod
    def table(model, widths, stretched):
        """``widths`` of the columns; the ``stretched`` one takes what they leave."""
        table = QTableView(); table.setModel(model)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setAlternatingRowColors(True); table.setWordWrap(False); table.setTabKeyNavigation(False)
        table.verticalHeader().hide()
        table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        table.horizontalHeader().setHighlightSections(False)
        for column, width in enumerate(widths):
            table.setColumnWidth(column, width)
        table.horizontalHeader().setSectionResizeMode(stretched, QHeaderView.ResizeMode.Stretch)
        return table

    def build_signals(self):
        page = QWidget(); layout = QVBoxLayout(page)
        bar = QHBoxLayout(); layout.addLayout(bar)
        self.search = QLineEdit(); self.search.setPlaceholderText(tr("Variable, equipo, dirección o detalle…")); self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.show_signals)
        self.cause = QComboBox(); self.cause.addItem(tr("Todas las causas"), "")
        for cause in CAUSES:
            self.cause.addItem(cause_text(cause), cause)
        self.cause.currentIndexChanged.connect(self.show_signals)
        self.export = QPushButton(tr("Exportar CSV")); self.export.clicked.connect(self.export_csv)
        bar.addWidget(self.search, 1); bar.addWidget(self.cause); bar.addWidget(self.export)
        self.signals = SignalTable(self)
        self.signals_table = self.table(self.signals, (180, 100, 140, 200, 0, 170, 115), 4)
        header = self.signals_table.horizontalHeader()
        header.setSectionsClickable(True); header.setSortIndicatorShown(True)
        header.setSortIndicator(self.signals.KEYS.index("connection"), Qt.SortOrder.AscendingOrder)
        header.sortIndicatorChanged.connect(self.sort)
        layout.addWidget(self.signals_table, 1)
        self.count = QLabel(); layout.addWidget(self.count)
        return page

    def build_connections(self):
        page = QWidget(); layout = QHBoxLayout(page)
        self.connections = ConnectionTable(self)
        self.connections_table = self.table(self.connections, (100, 115, 130, 0), 3)
        self.connections_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.connections_table.selectionModel().selectionChanged.connect(self.show_detail)
        left = QVBoxLayout(); layout.addLayout(left, 5)
        left.addWidget(self.connections_table, 1)
        # What this station serves to others, which is not a connection to an equipment.
        self.server = QLabel(); self.server.setWordWrap(True); self.server.hide()
        self.server.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        left.addWidget(self.server)
        detail = QWidget(); form = QFormLayout(detail)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.advice = QLabel(); self.advice.setWordWrap(True); form.addRow(self.advice)
        self.facts = {}
        for key, title in (("status", tr("Estado")), ("signals", tr("Señales")), ("without", tr("Sin ningún dato válido")),
                           ("age", tr("Lectura más antigua")), ("period", tr("Cada cuánto lee")), ("work", tr("Lo que tarda en leer")),
                           ("requests", tr("Peticiones al equipo")), ("orders", tr("Órdenes")), ("reconnects", tr("Reconexiones"))):
            label = QLabel(); label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(QLabel(title), label)
            self.facts[key] = label
        scroll = QScrollArea(); scroll.setWidget(detail); scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        layout.addWidget(scroll, 5)
        return page

    def open(self, page=None):
        if page is not None:
            self.pages.setCurrentIndex(0 if page == "signals" else 1)
        if self.isMinimized():
            self.showNormal()
        self.show(); self.raise_(); self.activateWindow()
        self.refresh()
        self.timer.start(250)

    def closeEvent(self, event):
        self.timer.stop()
        super().closeEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

    # -- data --------------------------------------------------------------
    def poll(self):
        if self.runtime.language != self.displayed_language:
            self.displayed_language = self.runtime.language
            self.next_refresh = 0.0
        if self.isMinimized() or time.monotonic() < self.next_refresh:
            return
        self.refresh()

    def refresh(self, *args):
        began = time.monotonic()
        self.invalid = self.runtime.invalid_names()
        if self.pages.currentIndex() == 0:
            read = [self.runtime.reading(name) for names in self.invalid.values() for name in names]
            # One that has just recovered is no longer of this list.
            self.readings = [row for row in read if row["cause"]]
            self.show_signals()
        else:
            self.connections.show(self.runtime.diagnostics(), self.runtime.status(), self.invalid)
            if not self.connections_table.selectionModel().hasSelection() and self.connections.rows:
                self.connections_table.selectRow(0)
            self.show_detail()
            self.show_server()
        # With ten thousand signals it takes longer: never more than a twentieth of the interface.
        self.next_refresh = began + max(REFRESH_SECONDS, 20 * (time.monotonic() - began))

    # -- signals -----------------------------------------------------------
    def sort(self, column, order):
        self.order = (self.signals.KEYS[column], order == Qt.SortOrder.DescendingOrder)
        self.show_signals()

    def sort_value(self, row):
        key, _ = self.order
        if key == "last_good":
            return row["last_good"] or 0
        if key == "age":
            return -(row["last_good"] or 0)
        return self.signals.text(row, key).casefold()

    def show_signals(self, *args):
        needle, cause = self.search.text().casefold(), self.cause.currentData()
        rows = [row for row in self.readings if (not cause or row["cause"] == cause) and (
            not needle or needle in f"{row['name']} {self.signals.text(row, 'connection')} {row['address']} {row['reason']}".casefold())]
        rows.sort(key=lambda row: row["name"].casefold())
        rows.sort(key=self.sort_value, reverse=self.order[1])
        model, view = self.signals, self.signals_table
        model.now = time.time()
        if [row["name"] for row in rows] == [row["name"] for row in model.rows]:
            model.rows = rows
            if rows:
                model.dataChanged.emit(model.index(0, 0), model.index(len(rows) - 1, len(model.KEYS) - 1))
        else:
            chosen = {model.rows[index.row()]["name"] for index in view.selectionModel().selectedRows()}
            scroll = view.verticalScrollBar().value()
            model.beginResetModel(); model.rows = rows; model.endResetModel()
            selection = QItemSelection()
            for number, row in enumerate(rows):
                if row["name"] in chosen:
                    selection.select(model.index(number, 0), model.index(number, len(model.KEYS) - 1))
            view.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)
            view.verticalScrollBar().setValue(scroll)
        total = len(self.readings)
        self.count.setText(tr("Todas las señales tienen dato válido") if not total else
                           tr("{shown} de {total} señales sin dato válido", shown=len(rows), total=total))
        self.export.setEnabled(bool(rows))

    def export_csv(self):
        """The rows of the table, in its order; times in UTC and age in seconds."""
        rows = [dict(variable=row["name"], connection=row["connection"], address=row["address"], cause=cause_text(row["cause"]),
                     detail=row["reason"], last_good=utc(row["last_good"]),
                     age_s="" if row["last_good"] is None else round(max(0, self.signals.now - row["last_good"]), 1))
                for row in self.signals.rows]
        csv_export(self, rows, ["variable", "connection", "address", "cause", "detail", "last_good", "age_s"], "senales.csv")

    # -- connections -------------------------------------------------------
    def show_server(self):
        """The OPC UA server of abSCADA, if the project has one."""
        server = self.runtime.opcua
        self.server.setVisible(server is not None)
        if server is None:
            return
        text, restarts = server.error, server.restarts
        if not text:
            text = tr("Servidor OPC UA de abSCADA: funciona en el puerto {port}.", port=server.config.get("port", 4840))
        if restarts:
            text += " " + (tr("Ha vuelto a arrancar 1 vez tras un fallo.") if restarts == 1 else
                           tr("Ha vuelto a arrancar {count} veces tras un fallo.", count=restarts))
        self.server.setText(text)
        self.server.setStyleSheet("font-weight: 600; color: #c0392b;" if server.error else "")

    def show_detail(self, *args):
        chosen = self.connections_table.selectionModel().selectedRows()
        if not chosen:
            return
        row = self.connections.rows[chosen[0].row()]
        values, cid = row["values"], row["id"]
        attention, text = assessment(values, row["invalid"], self.total[cid])
        self.advice.setText(text)
        self.advice.setStyleSheet("font-weight: 600; color: " + ("#c0392b;" if attention else "#147d75;"))
        def milliseconds(value):
            return "—" if value is None else duration(value / 1000)
        facts = dict(
            status=row["status"],
            signals=tr("{invalid} de {total} sin dato válido", invalid=row["invalid"], total=self.total[cid]),
            without=tr("desde hace {time}", time=milliseconds(values["without_data_ms"])) if values["without_data_ms"] else tr("No: está dando datos") if self.total[cid] else "—",
            age=tr("hace {time}", time=milliseconds(values["age_ms"])) if values["age_ms"] is not None else "—",
            period=tr("Configurado cada {poll}; lo normal es cada {usual}, casi siempre menos de {most} y como mucho {worst}", poll=milliseconds(values["poll_ms"]),
                      usual=milliseconds(values["period_p50_ms"]), most=milliseconds(values["period_p95_ms"]), worst=milliseconds(values["period_max_ms"]))
                if values["period_p50_ms"] is not None else tr("Configurado cada {poll}", poll=milliseconds(values["poll_ms"])),
            work=tr("{last} la última vez, casi siempre menos de {most} y como mucho {worst}", last=milliseconds(values["cycle_ms"]),
                    most=milliseconds(values["cycle_p95_ms"]), worst=milliseconds(values["cycle_max_ms"])) if values["cycle_ms"] is not None else "—",
            requests=tr("{count} en cada lectura completa; {total} desde el arranque", count=values["requests"], total=values["requests_total"]),
            orders=tr("Enviadas casi siempre en menos de {most}; la más lenta, {worst}", most=milliseconds(values["order_p95_ms"]), worst=milliseconds(values["order_max_ms"]))
                if values["order_max_ms"] is not None else tr("Ninguna todavía"),
            reconnects=str(values["reconnects"]) if values["connect_ms"] is None else
                tr("{count}; la última conexión tardó {time}", count=values["reconnects"], time=milliseconds(values["connect_ms"])))
        for key, text in facts.items():
            if self.facts[key].text() != text:
                self.facts[key].setText(text)


class ConnectionTable(QAbstractTableModel):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.rows = []

    def show(self, diagnostics, statuses, invalid):
        rows = []
        for connection in self.window.project.connections:
            cid = connection["id"]
            rows.append(dict(id=cid, protocol=definition(connection["protocol"]).label, status=statuses.get(cid, tr("Conectando…")),
                             invalid=len(invalid[cid]), values=diagnostics[cid]))
        if len(rows) != len(self.rows):
            self.beginResetModel(); self.rows = rows; self.endResetModel()
        else:
            self.rows = rows     # the connections of a Runtime do not change while it runs
            if rows:
                self.dataChanged.emit(self.index(0, 0), self.index(len(rows) - 1, 3))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 4

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation != Qt.Orientation.Horizontal or role != Qt.ItemDataRole.DisplayRole:
            return None
        with self.window.speaking():
            return (tr("Conexión"), tr("Protocolo"), tr("Sin dato válido"), tr("Estado"))[section]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        total = self.window.total[row["id"]]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            with self.window.speaking():
                return (row["id"], row["protocol"], tr("{invalid} de {total}", invalid=row["invalid"], total=total), row["status"])[index.column()]
        if role == Qt.ItemDataRole.ForegroundRole and (not row["values"]["connected"] or row["invalid"]):
            return color("#c0392b")
        return None
