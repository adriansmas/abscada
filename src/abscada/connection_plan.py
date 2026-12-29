"""«Conexiones»: how many requests each connection will send every cycle, and why not fewer.

It is worked out from the project, without connecting (``connectors.read_plan``), so a memory
layout that needs many requests is seen before deploying it.
"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHeaderView, QLabel, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget

from .connectors import read_plan
from .i18n import tr


class ConnectionPlan(QWidget):
    """Fills ``column`` of the table of connections and tells the plan of the one selected."""
    def __init__(self, host, table, column):
        super().__init__()
        self.host, self.table, self.column = host, table, column
        self.stale = True
        self.plans = {}            # connection -> ReadPlan, or the text of why there is none
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([tr("Petición"), tr("Variables"), tr("Por qué no va con la anterior")])
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.header().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.tree)
        table.itemSelectionChanged.connect(self.show_selected)

    def refresh(self):
        """The project changed: it is worked out again when the page is next shown."""
        self.stale = True
        if self.isVisible():
            self.rebuild()

    def showEvent(self, event):
        super().showEvent(event)
        if self.stale:
            self.rebuild()

    def rebuild(self):
        self.stale = False
        tags = self.host.index.tags()
        self.plans = {}
        for row, connection in enumerate(self.host.project.connections):
            try:
                plan = read_plan(connection, tags)
                text = str(plan.requests)
            except ValueError as exc:
                plan, text = str(exc), "—"
            self.plans[connection["id"]] = plan
            item = self.table.item(row, self.column)
            item.setText(text)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item.setToolTip(self.describe(connection))
        self.show_selected()

    def describe(self, connection):
        plan = self.plans[connection["id"]]
        if isinstance(plan, str):
            return plan
        if not plan.variables:
            return tr("Ninguna variable usa esta conexión")
        cycle = connection.get("poll_ms", 250)
        text = tr("Peticiones previstas en cada ciclo de {cycle} ms: {requests} ({rate} por segundo). Variables leídas: {variables}",
                  requests=plan.requests, cycle=cycle, rate=f"{plan.requests * 1000 / cycle:.3g}", variables=len(plan.variables))
        return "\n".join((text, *plan.notes))

    def show_selected(self):
        row = self.table.currentRow()
        connection = self.host.project.connections[row] if 0 <= row < len(self.host.project.connections) else None
        self.tree.clear()
        if connection is None or connection["id"] not in self.plans:
            self.summary.setText(tr("Selecciona una conexión para ver las peticiones que enviará en cada ciclo"))
            self.tree.hide()
            return
        self.summary.setText(self.describe(connection))
        plan = self.plans[connection["id"]]
        self.tree.setVisible(not isinstance(plan, str) and bool(plan.reads))
        if isinstance(plan, str):
            return
        for read in plan.reads:
            item = QTreeWidgetItem([read.description, str(len(read.indices)), read.reason])
            item.setToolTip(2, read.reason)
            item.addChildren([QTreeWidgetItem([plan.variables[index]]) for index in read.indices])
            self.tree.addTopLevelItem(item)
