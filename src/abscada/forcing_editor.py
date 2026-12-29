"""«Forzado»: write a value to any writable variable of the running project, from Studio.

Meant for commissioning and for building an example from scratch: no screen or script is needed.
The value is typed in the cell and written with Enter and only with Enter: leaving the cell, saving
or changing section never write to a running process. Text not sent stays in its cell, marked. It goes through the same runtime write as
an operator command (local variables change at once, PLC variables are sent to the PLC).
"""
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtWidgets import (QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QStyledItemDelegate, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from .drafts import OPERATION, Draft
from .i18n import tr
from .value_editor import engineering_value

NUMBER, NAME, KIND, CURRENT, FORCE, STATE = range(6)
TRUE_WORDS = {"1", "true", "verdadero", "si", "sí", "on", "yes"}
FALSE_WORDS = {"0", "false", "falso", "no", "off"}


def parse_value(text, kind):
    """Text typed by the engineer -> value of the variable's type."""
    word = text.strip().casefold()
    if kind == "bool":
        if word in TRUE_WORDS:
            return True
        if word in FALSE_WORDS:
            return False
        raise ValueError(tr("Escribe verdadero o falso (1 / 0)"))
    return engineering_value(text, kind)


class ForcingDraft(Draft):
    """Values typed and not sent, by variable. They are orders, not part of the project."""
    def __init__(self, page):
        super().__init__(page.host.drafts, tr("Forzado de variables"), lambda: None, scope=OPERATION)
        self.page = page

    def typed(self):
        return dict(self.page.unsent)

    def discard(self):
        self.page.unsent.clear()
        self.page.rebuild()
        self.settle()

    def focus(self):
        page = self.page
        page.host.navigate("variables")
        page.host.variables_tabs.setCurrentWidget(page)
        page.search.clear()
        row = page.rows.get(next(iter(page.unsent)))
        if row is not None:
            page.table.setCurrentCell(row, FORCE)
            page.table.setFocus()


class ForceDelegate(QStyledItemDelegate):
    """Enter in the cell sends the value; any other way out leaves it typed."""
    def __init__(self, page):
        super().__init__(page.table)
        self.page = page

    def createEditor(self, parent, option, index):
        editor = QLineEdit(parent)
        editor.setFrame(False)
        name = index.siblingAtColumn(NAME).data()
        editor.textEdited.connect(lambda text: self.page.typed(name, text))
        editor.returnPressed.connect(lambda: self.page.force(name, editor.text()))
        return editor

    def eventFilter(self, editor, event):
        if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            index = self.page.table.currentIndex()
            self.page.typed(index.siblingAtColumn(NAME).data(), "")
            editor.clear()
        return super().eventFilter(editor, event)


class ForcingPage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.stale = True
        self.live = None
        self.unsent = {}           # variable -> text typed and not sent yet
        self.rows = {}             # variable -> row shown
        self.pending = []          # (row name, Future) of PLC writes waiting for the answer
        self.outcomes = {}         # row name -> how its last order ended, or that it takes none
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setObjectName("muted")
        top.addWidget(self.notice, 1)
        self.open_runtime = QPushButton(tr("▶  Abrir runtime"))
        self.open_runtime.clicked.connect(lambda: host.start_runtime())
        top.addWidget(self.open_runtime)
        self.search = QLineEdit()
        self.search.setObjectName("searchField")
        self.search.setPlaceholderText(tr("🔍 Filtrar la lista…"))
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(260)
        self.search.textChanged.connect(self.rebuild)
        top.addWidget(self.search)
        layout.addLayout(top)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([tr("N.º"), tr("Variable"), tr("Tipo"), tr("Valor actual"), tr("Forzar a"), tr("Estado")])
        self.table.verticalHeader().hide()
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(NAME, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(STATE, QHeaderView.ResizeMode.Stretch)
        self.draft = ForcingDraft(self)
        self.table.setItemDelegateForColumn(FORCE, ForceDelegate(self))
        layout.addWidget(self.table, 1)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(500)

    # --- content -----------------------------------------------------------------------------

    def refresh(self):
        """The project changed: the list is rebuilt when it is next shown."""
        self.stale = True
        if self.isVisible():
            self.rebuild()

    def showEvent(self, event):
        super().showEvent(event)
        if self.stale:
            self.rebuild()

    def runtime(self):
        return self.host.runtime

    def rebuild(self, *args):
        self.stale = False
        runtime = self.runtime()
        self.live = runtime is not None
        self.open_runtime.setVisible(not self.live)
        self.notice.setText(tr("Escribe el valor en «Forzar a» y pulsa Intro. Solo las variables con «Permitir escritura» se pueden forzar.")
                            if self.live else
                            tr("Abre el runtime para poder forzar valores: las variables se escriben mientras está en marcha."))
        query = self.search.text().casefold()
        tags = self.host.index.tags()
        for name in [name for name in self.unsent if name not in tags]:
            del self.unsent[name]
        rows = [(name, tag) for name, tag in tags.items() if query in name.casefold()]
        self.rows = {name: row for row, (name, tag) in enumerate(rows)}
        self.outcomes = {name: tr("Solo lectura") for name, tag in rows if not tag.get("writable", False)}
        self.table.setRowCount(len(rows))
        order = self.host.index.variables()
        for row, (name, tag) in enumerate(rows):
            writable = bool(tag.get("writable", False))
            cells = [str(order[name] + 1) if name in order else "", name, tag["type"], "", self.unsent.get(name, ""), ""]
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                if column == FORCE and writable and self.live:
                    flags |= Qt.ItemFlag.ItemIsEditable
                if column == NUMBER:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                item.setFlags(flags)
                self.table.setItem(row, column, item)
            self.show_state(row, name)
        self.draft.drafts.refresh()
        self.update_values()

    def update_values(self):
        runtime = self.runtime()
        if runtime is None or not self.table.rowCount():
            return
        samples = runtime.snapshot()
        first = max(0, self.table.rowAt(0))
        last = self.table.rowAt(self.table.viewport().height() - 1)
        last = self.table.rowCount() - 1 if last < 0 else last
        for row in range(first, last + 1):
            name = self.table.item(row, NAME).text()
            sample = samples.get(name)
            text = "—" if sample is None or sample.quality != "good" else str(sample.value)
            item = self.table.item(row, CURRENT)
            if item.text() != text:
                item.setText(text)
            self.show_state(row, name)

    def tick(self):
        if not self.isVisible():
            return
        if (self.runtime() is not None) != self.live:
            self.rebuild()
            return
        self.update_values()
        still = []
        for name, future in self.pending:
            if not future.done():
                still.append((name, future))
                continue
            try:
                future.result()
                text = tr("Escrito")
            except Exception as exc:
                text = str(exc)
            self.set_state(name, text)
        self.pending = still

    # --- writing -------------------------------------------------------------------------------

    def show_state(self, row, name):
        """How the last order ended, or that one is typed and not sent, and, while it lasts, why the present value is not valid: that
        does not prevent forcing another one, which is how it is put right."""
        runtime, item = self.runtime(), self.table.item(row, STATE)
        texts = [self.outcomes.get(name) or (tr("Sin enviar: pulsa Intro") if name in self.unsent else "")]
        if runtime is not None and name in runtime.tags:
            texts.append(runtime.value_problem(name))
        text = " · ".join(filter(None, texts))
        if item.text() != text:
            item.setText(text)
            item.setToolTip(text)

    def set_state(self, name, text):
        self.outcomes[name] = text
        row = self.rows.get(name)
        if row is not None:
            self.show_state(row, name)

    def typed(self, name, text):
        """The text of a cell while it is being written."""
        if text.strip():
            self.unsent[name] = text
        else:
            self.unsent.pop(name, None)
        self.set_state(name, "")
        self.draft.drafts.refresh()

    def force(self, name, text):
        """Write a value to the running project. Text that is not valid stays unsent."""
        if not text.strip():
            return
        runtime = self.runtime()
        if runtime is None:
            self.set_state(name, tr("El runtime no está en marcha"))
            return
        try:
            tag = runtime.tags[name]
            future = runtime.write(name, parse_value(text, tag["type"]), actor="studio", origin="forzado")
        except Exception as exc:
            self.set_state(name, str(exc))
            return
        self.unsent.pop(name, None)
        self.draft.drafts.refresh()
        if tag.get("binding"):
            self.set_state(name, tr("Enviado al PLC…"))
            self.pending.append((name, future))
        else:
            self.set_state(name, tr("Escrito"))
        self.update_values()
