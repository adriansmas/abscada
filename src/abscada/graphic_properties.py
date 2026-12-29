"""Contextual inspectors for documents and editable vector drawings."""
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QFormLayout, QHBoxLayout,
    QGroupBox, QLineEdit, QSpinBox, QCheckBox, QPushButton,
    QColorDialog, QTableWidget, QTableWidgetItem, QHeaderView, QLabel, QMessageBox)
from .drawing import PATH_KINDS, world_points, set_points
from .drafts import CellDraft, Draft
from .geometry import MAX_COORDINATE
from .i18n import tr
from .value_editor import engineering_value


def panel_form(parent):
    """The rows of a section of the panel, which is narrow."""
    form = QFormLayout(parent)
    form.setContentsMargins(8, 8, 8, 8)
    return form


class ColorField(QWidget):
    """A colour typed or picked. ``callback`` applies it; with ``draft`` (see drafts.py) the typed
    text is confirmed through it under ``key``."""
    def __init__(self, callback, draft=None, key=None):
        super().__init__()
        row = QHBoxLayout(self); row.setContentsMargins(0,0,0,0)
        self.input = QLineEdit()
        draft.watch(key, self.input) if draft else self.input.editingFinished.connect(callback)
        self.input.textChanged.connect(self.update_swatch)
        self.input.setPlaceholderText('#RRGGBB')
        self.input.setToolTip(tr('Color #RRGGBB, o #AARRGGBB con transparencia'))
        self.swatch = QPushButton(); self.swatch.setFixedWidth(28)
        row.addWidget(self.input); row.addWidget(self.swatch)
        def choose():
            current=self.input.text() or '#ffffff'
            color = QColorDialog.getColor(QColor(current), self, tr('Color exacto · HEX / RGB'), QColorDialog.ColorDialogOption.ShowAlphaChannel)
            if color.isValid():
                value=color.name(QColor.NameFormat.HexArgb) if color.alpha()<255 else color.name()
                self.setText(value);callback()
        self.swatch.clicked.connect(choose)

    def setText(self, value):
        self.input.setText(value)
        self.update_swatch()

    def update_swatch(self):
        color=QColor(self.input.text())
        self.swatch.setStyleSheet(f'background: {color.name()};' if color.isValid() else '')
        self.input.setToolTip(f'{self.input.text()} · RGB {color.red()}, {color.green()}, {color.blue()}' if color.isValid() else tr('Sin color'))

    def showEvent(self,event):
        self.update_swatch();super().showEvent(event)

    def text(self):
        return self.input.text().strip()


class ScreenProperties(QWidget):
    def __init__(self, host):
        super().__init__(); self.host = host
        self.draft = Draft(host.drafts, tr("Propiedades de la pantalla"), self.apply_fields)
        layout = QVBoxLayout(self); layout.setContentsMargins(0,0,0,0)
        general = QGroupBox(tr("Pantalla")); form = panel_form(general)
        self.name = QLineEdit(); self.name.setReadOnly(True)
        from .project_text_editor import ProjectTextField
        self.title = ProjectTextField(host); self.draft.watch("title", self.title)
        form.addRow(tr("Documento"), self.name); form.addRow(tr("Título"), self.title)
        # The start screen is chosen in the project tree (right click) or in «Ajustes del proyecto».
        self.startup = QLabel(tr("▶ Pantalla de inicio del runtime")); self.startup.setObjectName("muted"); form.addRow(self.startup)
        layout.addWidget(general)
        size = QGroupBox(tr("Lienzo")); form = panel_form(size)
        self.width, self.height = QSpinBox(), QSpinBox()
        for key, label, field in (("width", tr("Ancho (px)"), self.width), ("height", tr("Alto (px)"), self.height)):
            field.setRange(1,MAX_COORDINATE); field.setCorrectionMode(QSpinBox.CorrectionMode.CorrectToNearestValue)
            self.draft.watch(key, field); form.addRow(label,field)
        self.background = ColorField(self.apply, self.draft, "background"); form.addRow(tr("Fondo"), self.background)
        layout.addWidget(size)
        grid = QGroupBox(tr("Cuadrícula")); form = panel_form(grid)
        self.grid_size = QSpinBox(); self.grid_size.setRange(1,200)
        self.draft.watch("grid_size", self.grid_size)
        self.show_grid = QCheckBox(tr("Mostrar cuadrícula")); self.show_grid.clicked.connect(self.apply)
        # «Ajustar a cuadrícula» is in the bar above the canvas.
        form.addRow(tr("Paso (px)"), self.grid_size); form.addRow(self.show_grid)
        layout.addWidget(grid)
        advanced = QPushButton(tr("Ajustes avanzados…")); advanced.clicked.connect(host.edit_graphic_document)
        layout.addWidget(advanced)
        self.events_button = QPushButton(tr("Scripts al abrir la pantalla…"))
        self.events_button.clicked.connect(self.edit_events)
        layout.addWidget(self.events_button)

    def edit_events(self):
        """Scripts that run every time this screen is shown in the runtime."""
        from .engineering import RecordDialog
        from PySide6.QtWidgets import QDialog, QLabel
        project = self.host.project
        if not project.scripts:
            box = QMessageBox(self.host)
            box.setWindowTitle(tr('Scripts al abrir la pantalla'))
            box.setText(tr('Aquí eliges qué scripts se ejecutan cada vez que se abre esta pantalla en el runtime. '
                           'Todavía no hay ningún script en el proyecto: créalo primero en la sección «Scripts».'))
            go = box.addButton(tr('Ir a Scripts'), QMessageBox.ButtonRole.AcceptRole)
            box.addButton(QMessageBox.StandardButton.Close)
            box.exec()
            if box.clickedButton() is go:
                self.host.navigate('automation')
            return
        from .script_tree import choices as script_choices
        dialog = RecordDialog(self, tr('Scripts al abrir la pantalla'), [
            ('on_open', tr('Scripts'), 'multi', [], script_choices(project, self.host.document().get('on_open', [])))], self.host.document())
        note = QLabel(tr('Marca los scripts que deben ejecutarse al abrir esta pantalla (también cuando se muestra dentro de un '
                         'contenedor). Se ejecutan por el orden de esta lista.'))
        note.setWordWrap(True); note.setObjectName('muted')
        dialog.layout().insertWidget(0, note)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.host.mutate(lambda: self.host.document().update(dialog.data()))

    def refresh(self):
        self.draft.reload((self.host.document_kind, self.host.document_name, self.host.editing_language), self.load)

    def load(self):
        doc = self.host.document()
        self.name.setText(self.host.document_name); self.title.set_value(doc.get("title", ""))
        self.width.setValue(int(doc["width"])); self.height.setValue(int(doc["height"]))
        self.background.setText(doc.get("background", "#ffffff"))
        self.grid_size.setValue(doc.get("grid_size",10))
        self.show_grid.setChecked(doc.get("show_grid",True))
        is_screen = self.host.document_kind == "screens"
        self.events_button.setVisible(is_screen)
        count = len(doc.get("on_open", []))
        self.events_button.setText(tr("Scripts al abrir la pantalla ({count})…", count=count) if count else tr("Scripts al abrir la pantalla…"))
        self.startup.setVisible(is_screen and self.host.project.manifest["startup_screen"] == self.host.document_name)

    def apply(self):
        if not self.host.drafts.finish(self.draft, explain=True, force=True):
            self.refresh()

    def apply_fields(self):
        update = dict(title=self.title.translated_value(), width=self.width.value(), height=self.height.value(),
            background=self.background.text(), grid_size=self.grid_size.value(),
            show_grid=self.show_grid.isChecked())
        if any(self.host.document().get(k) != v for k,v in update.items()):
            self.host.change(lambda: self.host.document().update(update), selected_ids=[])


class PathPoints(QGroupBox):
    """The points of a line, a polyline or a pipe, one row each."""
    def __init__(self, host):
        super().__init__(tr("Puntos del trazado")); self.host = host
        self.draft = Draft(host.drafts, tr("Puntos del trazado"), self.apply_point)
        layout = QVBoxLayout(self)
        self.points = QTableWidget(0,2); self.points.setHorizontalHeaderLabels([tr("X"), tr("Y")])
        self.points.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.points.setMinimumHeight(110); self.points.setMaximumHeight(160)      # two rows at least
        self.cell_editor = CellDraft(self.points, self.draft)
        layout.addWidget(self.points)
        row = QHBoxLayout(); layout.addLayout(row)
        for text, callback in ((tr("+ Punto"),self.add_point),(tr("− Punto"),self.remove_point),(tr("Invertir"),self.reverse)):
            button = QPushButton(text); button.clicked.connect(callback); row.addWidget(button)

    def selected(self):
        items = self.host.scene.selectedItems()
        return items[0].element if len(items)==1 else None

    def close(self):
        self.draft.close()
        self.cell_editor.close()

    def refresh(self, element):
        self.setVisible(element["kind"] in PATH_KINDS)
        if element["kind"] not in PATH_KINDS:
            self.close()
            return
        identity = (self.host.document_kind, self.host.document_name, element["id"])
        if identity != self.draft.identity and not self.draft.pending:
            self.cell_editor.close()
        self.draft.reload(identity, lambda: self.load_points(element))

    def load_points(self, element):
        points = world_points(element)
        self.points.setRowCount(len(points))
        for row, point in enumerate(points):
            for col, val in enumerate(point):
                text = f"{val:.1f}"
                item = self.points.item(row, col)      # kept: a cell may be open on it
                if item is None:
                    self.points.setItem(row, col, QTableWidgetItem(text))
                elif item.text() != text:
                    item.setText(text)

    def apply_point(self):
        """The cell being typed, with the other coordinates as they are in the drawing."""
        element, cell = self.selected(), self.cell_editor.cell
        if not element or cell is None or element["kind"] not in PATH_KINDS:
            return
        try:
            value = engineering_value(self.cell_editor.text, "float")
        except ValueError:
            raise ValueError(tr("Coordenadas inválidas")) from None
        points = world_points(element); points[cell[0]][cell[1]] = value
        self.host.change(lambda: set_points(element, points))

    def add_point(self):
        element = self.selected()
        if not element or element["kind"] not in {"pipe","polyline"}:
            return
        points = world_points(element); index = max(0,min(self.points.currentRow(),len(points)-2))
        points.insert(index+1, [(a+b)/2 for a,b in zip(points[index],points[index+1])])
        self.host.mutate(lambda: set_points(element,points))

    def remove_point(self):
        element = self.selected()
        if element and element["kind"] in PATH_KINDS and len(element["points"])>2 and self.points.currentRow()>=0:
            points = world_points(element); points.pop(self.points.currentRow())
            self.host.mutate(lambda: set_points(element,points))

    def reverse(self):
        element = self.selected()
        if element and element["kind"] in PATH_KINDS:
            self.host.mutate(lambda: element["points"].reverse())
