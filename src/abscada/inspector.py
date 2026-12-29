"""The properties panel at the right of the canvas: of the screen, of one element or of several.

Which properties an element has, how each one is edited and what an edit writes is in
``element_properties``; here they are laid out, loaded and applied.
"""
import copy
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QGridLayout, QGroupBox, QLabel, QMenu, QScrollArea, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from . import element_commands
from .drafts import Draft
from .element_properties import Action, Property, definition
from .graphic_properties import PathPoints, ScreenProperties, panel_form
from .i18n import tr


class ElementPanel(QWidget):
    """The properties of the selected element."""
    several = False

    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        self.draft = Draft(studio.drafts, tr("Propiedades del elemento"), self.apply)
        self.sections = definition()
        self.parts = [part for section in self.sections for part in section.parts]
        self.properties = {part.name: part for part in self.parts if isinstance(part, Property)}
        self.named = {part.name: part for part in self.parts if part.name}
        self.points = PathPoints(studio)
        body = QVBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        body.setAlignment(Qt.AlignmentFlag.AlignTop)
        for section in self.sections:
            for part in section.parts:
                part.build(self)
            section.widget = self.lay_out(section)
            body.addWidget(section.widget)
            if "stroke_color" in {part.name for part in section.parts}:
                body.addWidget(self.points)
        advanced = QToolButton()
        advanced.setText(tr("Avanzado")); advanced.setObjectName("linkButton")
        advanced.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(advanced)
        menu.addAction(tr("Editar el elemento como JSON…"), studio.guarded(lambda: element_commands.edit_json(self)))
        advanced.setMenu(menu)
        body.addWidget(advanced, 0, Qt.AlignmentFlag.AlignRight)

    @staticmethod
    def lay_out(section):
        box = QGroupBox(section.title) if section.title else QWidget()
        if section.grid:
            grid = QGridLayout(box)
            grid.setContentsMargins(8, 8, 8, 8); grid.setHorizontalSpacing(5)
            for index, part in enumerate(section.parts):
                part.widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
                grid.addWidget(QLabel(part.title), index // 2, index % 2 * 2)
                grid.addWidget(part.widget, index // 2, index % 2 * 2 + 1)
            grid.setColumnStretch(1, 1); grid.setColumnStretch(3, 1)
            return box
        form = panel_form(box)
        if not section.title:
            form.setContentsMargins(0, 0, 0, 0)
        for part in section.parts:
            part.row = part.widget
            if part.whole_row:
                form.addRow(part.widget)
            elif part.above:
                part.row = QWidget()
                column = QVBoxLayout(part.row); column.setContentsMargins(0, 0, 0, 0); column.setSpacing(2)
                column.addWidget(QLabel(part.title)); column.addWidget(part.widget)
                form.addRow(part.row)
            else:
                form.addRow(part.title, part.widget)
        return box

    def __getitem__(self, name):
        """The widget of a property, or of another part that has a name."""
        return self.named[name].widget

    def element(self):
        """The one selected; None if there is not exactly one."""
        items = self.studio.scene.selectedItems()
        return items[0].element if len(items) == 1 else None

    # -- showing --

    def show_element(self, element):
        studio = self.studio
        self.draft.reload((studio.document_kind, studio.document_name, element["id"], studio.editing_language), lambda: self.load(element))
        self.points.refresh(element)

    def load(self, element):
        for section in self.sections:
            form = section.widget.layout()
            shown = False
            for part in section.parts:
                applies = part.applies(element)
                shown |= applies
                if not section.grid:
                    form.setRowVisible(part.row, applies)
                if applies:
                    part.load(element, self)
            section.widget.setVisible(shown)

    def close_element(self):
        self.draft.close()
        self.points.close()

    def focus_main(self, element):
        """Double click on the element: its text, or its stroke if it is a drawing."""
        for name in ("text", "stroke_width"):
            if self.properties[name].applies(element):
                self[name].setFocus(); self[name].selectAll()
                return

    # -- applying --

    def apply_now(self, *args):
        """Apply what the panel has. If it is refused, lists and boxes go back to the element and
        the typed text stays to be corrected."""
        if self.draft.loading:
            return
        if not self.studio.drafts.finish(self.draft, explain=True, force=True):
            self.studio.show_properties()

    def apply(self):
        """What the user has changed, in the element; raises if something is not valid."""
        previous = self.element()
        if previous is None:
            return
        element = copy.deepcopy(previous)
        # What a button does comes first: it decides which of the others still make sense.
        own = sorted((part for part in self.properties.values() if part.applies(previous)), key=lambda part: not isinstance(part, Action))
        for part in own:
            if part.changed() and part.applies(element):
                part.put(element, part.value(element, self))
        for part in own + [part for part in self.properties.values() if part not in own]:
            if part.applies(element):
                part.settle(element, previous, self)
        if element != previous:
            elements = self.studio.document()["elements"]
            index = elements.index(previous)
            self.studio.change(lambda: self.studio.document()["elements"].__setitem__(index, element), selected_ids=[element["id"]])


class Inspector(QScrollArea):
    def __init__(self, studio):
        super().__init__()
        from .selection_editor import CommonProperties
        self.studio = studio
        self.setWidgetResizable(True)
        self.setMinimumWidth(292)
        self.setMaximumWidth(360)
        content = QWidget()
        content.setObjectName("inspector")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(5)
        self.title = QLabel(tr("PROPIEDADES"))
        self.title.setObjectName("sectionTitle")
        self.screen, self.common, self.element = ScreenProperties(studio), CommonProperties(studio), ElementPanel(studio)
        for widget in (self.title, self.screen, self.common, self.element):
            layout.addWidget(widget)
        layout.addStretch()
        self.common.hide(); self.element.hide()
        self.setWidget(content)

    def refresh(self):
        """Show the properties of what is selected."""
        from .graphics import TOOL_NAMES
        items = self.studio.scene.selectedItems()
        self.screen.setVisible(not items)
        self.common.setVisible(len(items) > 1)
        self.element.setVisible(len(items) == 1)
        self.screen.refresh() if not items else self.screen.draft.close()
        self.common.refresh() if len(items) > 1 else self.common.draft.close()
        if len(items) == 1:
            element = items[0].element
            self.title.setText(TOOL_NAMES[element["kind"]].upper())
            self.element.show_element(element)
            return
        self.element.close_element()
        self.title.setText(tr("{count} ELEMENTOS", count=len(items)) if items else tr("PROPIEDADES DE PANTALLA")
                           if self.studio.document_kind == "screens" else tr("PROPIEDADES DEL OBJETO DE LIBRERÍA"))
