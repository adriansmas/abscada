"""Engineering workspace. Live operation belongs to RuntimeWindow."""
from __future__ import annotations
import copy
import re
import uuid
import shutil
from pathlib import Path
from PySide6.QtCore import Qt, QModelIndex, QPersistentModelIndex, QSize, QMimeData, QPointF, QSettings, QTimer
from PySide6.QtGui import QAction, QDrag, QColor
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QSplitter,
    QListWidget, QListWidgetItem, QStackedWidget,
    QLineEdit, QTableWidget, QTableWidgetItem, QPushButton, QLabel, QComboBox,
    QPlainTextEdit, QFileDialog, QFormLayout, QDoubleSpinBox, QSpinBox,
    QScrollArea, QGroupBox, QDialogButtonBox, QCheckBox,
    QHeaderView, QMessageBox, QTabWidget, QMenu, QToolButton,QSizePolicy,
)
from .project import PRIMITIVES
from .drafts import Draft, Drafts, NameEntry
from .first_steps import FirstSteps
from .history import History
from .project_index import ProjectIndex
from .variable_tree import KIND, LINK, RECORDING, VariableTree
from .connection_plan import ConnectionPlan
from .connectors import REGISTRY, definition
from .protocol_editor import ProtocolForm
from .project_actions import ProjectActions
from .graphics import TOOL_NAMES, tool_icon, CanvasScene, CanvasView, ElementItem
from .theme import STYLE, STUDIO_STYLE, configure_fonts
from .runtime_window import RuntimeWindow
from .engineering import OperationalEngineering
from .drawing import PATH_KINDS, SHAPE_KINDS
from .graphic_properties import ScreenProperties, DrawingProperties, ColorField
from .drawing_actions import DrawingActions
from .text_list_editor import edit_text_list
from .dialogs import EditorDialog
from .i18n import tr
from .project_languages import resolve, default_language


def label(text, name="muted"):
    widget = QLabel(text)
    widget.setObjectName(name)
    return widget


def button(text, callback, primary=False):
    widget = QPushButton(text)
    if primary:
        widget.setObjectName("primary")
    widget.clicked.connect(callback)
    return widget


# Columns of the table of connections that are filled apart.
PLANNED, LIVE = 4, 6
ADD_LANGUAGE = tr("＋ Añadir idioma…")

TOOL_GROUPS = ((tr("Indicadores y mandos"), ("text", "lamp", "button", "input", "bar", "gauge", "text_list", "image")),
               (tr("Trazados y formas"), None),
               (tr("Visores y composición"), ("faceplate", "trend", "alarm_view", "screen_container")))


class Toolbox(QListWidget):
    """Every drawing tool, grouped under a title; the search box filters them."""
    def __init__(self):
        super().__init__()
        self.setObjectName("toolbox")
        self.setViewMode(QListWidget.ViewMode.ListMode)
        self.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.setMovement(QListWidget.Movement.Static)
        self.setWrapping(False)
        self.setSpacing(0)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setIconSize(QSize(24, 24))

        self.setDragEnabled(True)
        self.setMinimumHeight(204)
        listed = set()
        for title, kinds in TOOL_GROUPS:
            kinds = kinds or tuple(k for k in TOOL_NAMES if k in PATH_KINDS | SHAPE_KINDS)
            header = QListWidgetItem(title.upper())
            header.setFlags(Qt.ItemFlag.NoItemFlags)
            header.setSizeHint(QSize(190, 24))
            font = header.font(); font.setBold(True); font.setPointSizeF(font.pointSizeF() * 0.85); header.setFont(font)
            self.addItem(header)
            for kind in kinds:
                self.add_tool(kind); listed.add(kind)
        for kind in TOOL_NAMES:
            if kind not in listed:
                self.add_tool(kind)

    def add_tool(self, kind):
        title = TOOL_NAMES[kind]
        item = QListWidgetItem(tool_icon(kind), title)
        item.setSizeHint(QSize(190, 30))
        item.setData(Qt.ItemDataRole.UserRole, kind)
        item.setToolTip(title + (tr(" · clic para cada punto; Enter o doble clic para terminar; Esc para cancelar") if kind in PATH_KINDS else ""))
        self.addItem(item)

    def filter(self, text=""):
        query = text.casefold()
        for i in range(self.count()):
            item = self.item(i)
            is_header = item.data(Qt.ItemDataRole.UserRole) is None
            item.setHidden(bool(query) and (is_header or query not in item.text().casefold()))

    def startDrag(self, actions):
        item = self.currentItem()
        if item:
            mime = QMimeData()
            mime.setData("application/x-abscada-element", item.data(Qt.ItemDataRole.UserRole).encode())
            drag = QDrag(self)
            drag.setMimeData(mime)
            drag.setPixmap(item.icon().pixmap(40, 40))
            drag.exec(Qt.DropAction.CopyAction)


from . import recording
from .geometry import MAX_COORDINATE, minimum_size
from .variable_forms import VariableForms, NEW_ROW, FOLDER_ROW
from .project_tree import ProjectTree, ProjectTreeActions
from .clipboard_actions import ClipboardActions


class Window(VariableForms, DrawingActions, ProjectActions, ProjectTreeActions, ClipboardActions, QMainWindow):
    design_mode = True

    def __init__(self, project):
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.project = project
        from .project_languages import default_language
        self.editing_language = default_language(project)
        self.runtime_window = None
        self.samples = {}
        self.dirty = False
        self.drafts = Drafts(self, lambda exc: self.error(exc))   # typed text the project does not have yet
        self.index = ProjectIndex(project)
        self.document_kind = "screens"
        self.document_name = project.manifest["startup_screen"]
        self.interacting = False      # an element is being dragged or moved with the keys
        self._insertion_counter = 0
        self.setFont(configure_fonts())
        self.setStyleSheet(STYLE + STUDIO_STYLE)
        self.resize(1440, 860)
        self.setMinimumSize(980, 650)
        root = QWidget()
        row = QHBoxLayout(root)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.workspace_row = row
        self.active_section = "screens"
        self.project_label = label("", "projectName")
        self.project_label.setWordWrap(True)
        workspace = QWidget()
        main = QVBoxLayout(workspace)
        main.setContentsMargins(10, 8, 10, 6)
        main.setSpacing(6)
        top = QHBoxLayout()
        titles = QVBoxLayout()
        self.page_title = label(tr("Pantallas"), "pageTitle")
        titles.addWidget(self.page_title)
        top.addLayout(titles)
        top.addStretch()
        self.editing_language_field = QComboBox()
        self.editing_language_field.setObjectName('editingLanguage')
        self.editing_language_field.setToolTip(tr('Idioma de edición del proyecto. Elige «Añadir idioma…» para traducir el proyecto a otro idioma.'))
        self.fill_language_field()
        self.editing_language_field.currentTextChanged.connect(self.change_editing_language)
        top.addWidget(self.editing_language_field)
        self.unsaved_label = QPushButton(tr("● Cambios sin guardar · Guardar (Ctrl+S)"))
        self.unsaved_label.setObjectName("unsavedBadge")
        self.unsaved_label.setToolTip(tr("Los cambios se conservan al pasar de una sección a otra, pero solo se escriben en disco al guardar."))
        self.unsaved_label.clicked.connect(lambda: self.save_project())
        self.unsaved_label.hide()
        top.addWidget(self.unsaved_label)
        self.draft_label = QPushButton()
        self.draft_label.setObjectName("draftBadge")
        self.draft_label.clicked.connect(self.show_draft)
        self.draft_label.hide()
        top.insertWidget(top.indexOf(self.unsaved_label), self.draft_label)
        self.drafts.changed.connect(self.update_draft_label)
        self.drafts.lost.connect(lambda title: self.statusBar().showMessage(
            tr("Se ha descartado el texto sin confirmar de «{title}»", title=title), 8000))
        self.mode_label = label(tr("MODO DISEÑO"), "designBadge")
        self.mode_label.setFixedHeight(28)
        top.addWidget(self.mode_label)
        self.runtime_changed=label(tr('Cambios posteriores al arranque'),'muted');self.runtime_changed.hide();top.addWidget(self.runtime_changed)
        self.restart_button=button(tr('Reiniciar con cambios'),self.restart_runtime);self.restart_button.hide();top.addWidget(self.restart_button)
        self.stop_button = button(tr("Detener runtime"), self.stop_runtime)
        self.stop_button.hide()
        top.addWidget(self.stop_button)
        self.run_button = button(tr("▶  Abrir runtime"), self.start_runtime, True)
        top.addWidget(self.run_button)
        main.addLayout(top)
        self.pages = QStackedWidget()
        main.addWidget(self.pages, 1)
        row.addWidget(workspace, 1)
        self.setCentralWidget(root)
        self.build_graphics()
        self.build_variables()
        self.build_catalogs()
        self.operational_editor = OperationalEngineering(self)
        self.history = History(project)
        from .automation_editor import AutomationEditor
        self.automation_editor = AutomationEditor(self)
        # Variables and their structure types share one section.
        self.variables_tabs = QTabWidget()
        self.variables_tabs.addTab(self.variables_page, tr("Variables"))
        self.variables_tabs.addTab(self.types_page, tr("Tipos de datos (estructuras)"))
        from .forcing_editor import ForcingPage
        self.forcing_page = ForcingPage(self)
        self.variables_tabs.addTab(self.forcing_page, tr("Forzado"))
        self.variables_tab = 0
        self.variables_tabs.currentChanged.connect(self.change_variables_tab)
        self.section_pages = dict(screens=self.graphics_page, faceplates=self.graphics_page, variables=self.variables_tabs,
                                  types=self.variables_tabs, connections=self.connections_page, diagnostics=self.diagnostics_page,
                                  alarms=self.operational_editor.alarms, historian=self.operational_editor.historian,
                                  automation=self.automation_editor)
        for page in dict.fromkeys(self.section_pages.values()):
            self.pages.addWidget(page)
        from .studio_shell import SectionRail, build_menus
        self.section_rail = SectionRail(self)
        self.workspace_row.insertWidget(0, self.section_rail)
        self.section_rail.show_section("screens")
        build_menus(self)
        self.populate_navigation()
        self.refresh_variables()
        self.refresh_catalogs()
        self.render_scene()
        self.show_title()
        self.statusBar().setFixedHeight(22)
        settings=QSettings('abSCADA','Studio')
        if settings.contains('graphicsSplitter'):self.graphics_splitter.restoreState(settings.value('graphicsSplitter'))
        self.toolbox_title.setChecked(settings.value('toolsExpanded',True,type=bool))
        self.resources_panel.setFixedWidth(232)
        self.resources_action.setChecked(settings.value('resourcesPanel',True,type=bool))
        self.inspector_action.setChecked(settings.value('inspectorPanel',True,type=bool))
        self.show_side_panels()
        self.connection_status_timer=QTimer(self);self.connection_status_timer.timeout.connect(self.update_connection_status);self.connection_status_timer.start(1000)

    @property
    def runtime(self):
        return self.runtime_window.runtime if self.runtime_window else None

    def open_visual_preview(self):
        from .visual_preview import VisualPreview
        self.visual_preview=VisualPreview(self);self.visual_preview.show()

    def update_runtime_difference(self):
        changed=bool(self.runtime_window and self.project!=self.runtime_window.project)
        self.runtime_changed.setVisible(changed);self.restart_button.setVisible(changed)

    def restart_runtime(self):
        if not self.drafts.resolve():return
        if self.runtime_window and QMessageBox.question(self,tr('Reiniciar runtime'),tr('Se interrumpirá la sesión de operación. ¿Reiniciar con los cambios actuales?'),QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return
        if self.stop_runtime():self.start_runtime()

    def fill_language_field(self):
        """Languages of the project, then the entry that adds one."""
        from .project_languages import languages
        field = self.editing_language_field
        field.blockSignals(True)
        field.clear()
        field.addItems(languages(self.project))
        field.addItem(ADD_LANGUAGE)
        field.setCurrentText(self.editing_language)
        field.blockSignals(False)

    def add_language(self):
        from .project_languages import KNOWN, languages, language_name, set_languages
        current = languages(self.project)
        dialog = EditorDialog(self)
        dialog.setWindowTitle(tr("Añadir idioma"))
        dialog.resize(380, 460)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label(tr("Elige el idioma al que quieres traducir el proyecto. Hasta que traduzcas un texto se mostrará en el idioma por defecto; "
                                  "las traducciones se escriben con el idioma de edición seleccionado arriba, o en Proyecto → Textos del proyecto…")))
        layout.itemAt(0).widget().setWordWrap(True)
        choices = QListWidget()
        for code, name in KNOWN.items():
            if code not in current:
                row = QListWidgetItem(f"{name}  ({code})")
                row.setData(Qt.ItemDataRole.UserRole, code)
                choices.addItem(row)
        choices.setCurrentRow(0)
        layout.addWidget(choices, 1)
        other = QLineEdit()
        other.setPlaceholderText(tr("Otro idioma: código ISO, por ejemplo «sk»"))
        layout.addWidget(other)
        self.dialog_buttons(dialog, layout)
        if dialog.exec() != EditorDialog.DialogCode.Accepted:
            return None
        code = other.text().strip().lower() or (choices.currentItem().data(Qt.ItemDataRole.UserRole) if choices.currentItem() else "")
        if not code:
            return None
        if code in current:
            return code
        default = default_language(self.project)
        if self.mutate(lambda: set_languages(self.project, current + [code], default)):
            self.editing_language = code
            self.statusBar().showMessage(tr("Idioma «{name}» añadido: traduce los textos con él seleccionado arriba.", name=language_name(code)), 8000)
            return code
        return None

    def change_editing_language(self, code):
        if not code:
            return
        if code == ADD_LANGUAGE:
            # Ask after this signal has returned, and leave the combo on a real language.
            QTimer.singleShot(0, self.add_language_from_combo)
            return
        if not self.drafts.resolve():      # typed in the language it was started in
            self.fill_language_field()
            return
        self.editing_language = code
        selected = [item.element['id'] for item in self.scene.selectedItems()]
        self.render_scene(selected)
        self.show_properties()

    def add_language_from_combo(self):
        self.add_language()
        self.fill_language_field()
        self.change_editing_language(self.editing_language)

    def review_project(self):
        from .dynamics import issues
        from .project_languages import missing
        try:
            self.project.validate()
            messages = issues(self.project) + missing(self.project)
        except Exception as exc:
            self.show_problem(exc)
            return
        QMessageBox.information(self,tr('Revisión del proyecto'),'\n'.join(messages) or tr('No se han encontrado errores de configuración'))

    def show_problem(self, exc):
        """A reason why the project cannot be used, and then the place where it is corrected."""
        from .problem_places import place_of
        place = place_of(self, exc)
        if place is None:
            self.error(exc)
            return
        title, go = place
        self.error(tr("{reason}\n\nAl cerrar este aviso se abre: {place}", reason=exc, place=title))
        go()

    def active_rail(self):
        from .studio_shell import RAIL_OF
        return RAIL_OF.get(self.active_section, self.active_section)

    # --- typed text not confirmed yet ------------------------------------------------------------

    def update_draft_label(self):
        """The badge stays while there is unconfirmed text anywhere in Studio, whatever the section."""
        pending = self.drafts.pending()
        self.draft_label.setVisible(bool(pending))
        if pending:
            draft = next((draft for draft in pending if draft.reason), pending[0])
            text = tr("✎ {title}: {reason}", title=draft.title, reason=draft.reason) if draft.reason else \
                tr("✎ Texto sin confirmar en «{title}» · Intro confirma, Esc descarta", title=draft.title)
            self.draft_label.setToolTip(text)
            self.draft_label.setText(text if len(text) <= 90 else text[:89] + "…")
            refused = "true" if draft.reason else "false"
            if self.draft_label.property("refused") != refused:
                self.draft_label.setProperty("refused", refused)
                self.draft_label.style().unpolish(self.draft_label); self.draft_label.style().polish(self.draft_label)

    def show_draft(self):
        pending = self.drafts.pending()
        if pending:
            next((draft for draft in pending if draft.reason), pending[0]).focus()

    def guarded(self, callback):
        """``callback`` for a menu: menus do not take the focus from a field, so what is being
        typed is confirmed first and the command sees it."""
        return lambda *args: callback() if self.drafts.resolve() else None

    def show_side_panels(self, *args):
        """The two panels at the sides of the canvas, as chosen in the «Ver» menu. The project tree
        and the drawing tools only make sense while editing screens."""
        if not hasattr(self, "inspector_action"):
            return
        self.resources_panel.setVisible(self.resources_action.isChecked() and self.active_section in {"screens", "faceplates"})
        self.inspector_panel.setVisible(self.inspector_action.isChecked())
        self.wide_action.setChecked(not self.resources_action.isChecked() and not self.inspector_action.isChecked())

    def widen_canvas(self, wide):
        self.resources_action.setChecked(not wide)
        self.inspector_action.setChecked(not wide)
        self.show_side_panels()

    def change_variables_tab(self, index):
        if index != self.variables_tab and not self.drafts.resolve():
            self.variables_tabs.setCurrentIndex(self.variables_tab)
            return
        self.variables_tab = index
        self.page_title.setText((tr("Variables"), tr("Tipos de datos"), tr("Forzado de variables"))[index])

    def navigate(self, key):
        if key != self.active_section and not self.drafts.resolve():
            self.section_rail.show_section(self.active_section)
            return
        self.active_section = key
        self.update_connection_status()
        graphics = key in {"screens", "faceplates"}
        # The project tree and the drawing tools only make sense while editing screens.
        self.show_side_panels()
        titles = {"screens": tr("Pantallas"), "faceplates": tr("Librerías"), "variables": tr("Variables"),
                  "types": tr("Tipos de datos"), "connections": tr("Conexiones"), "diagnostics": tr("Diagnóstico"), "alarms": tr("Alarmas"), "historian": tr("Registros"), "automation": tr("Scripts y tareas")}
        self.page_title.setText(titles[key])
        self.pages.setCurrentWidget(self.section_pages[key])
        if key in {"variables", "types"}:
            self.variables_tabs.setCurrentIndex(1 if key == "types" else 0)
        if hasattr(self, "section_rail"):
            self.section_rail.show_section(key)
        if key in {"screens", "faceplates"} and getattr(self.project, key) and self.document_kind != key:
            from .faceplate_libraries import owner
            choices = [name for name in getattr(self.project,key) if key != 'faceplates' or not owner(self.project,name)]
            if not choices:
                return
            self.document_kind, self.document_name = key, choices[0]
            self.populate_navigation()
            self.render_scene()

    def build_graphics(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        tools = QHBoxLayout()
        self.document_label = label("", "sectionTitle")
        tools.addWidget(self.document_label)
        tools.addStretch()
        self.canvas_actions = []
        for title, callback, shortcut, visible in ((tr("Copiar"), self.copy_elements, "Ctrl+C", False), (tr("Cortar"), self.cut_elements, "Ctrl+X", False),
                                                   (tr("Pegar"), self.paste_elements, "Ctrl+V", False),
                                                   (tr("Duplicar"), self.duplicate_element, "Ctrl+D", True), (tr("Eliminar"), self.delete_element, "Delete", True)):
            action = QAction(title, page)
            action.setShortcut(shortcut)
            # Canvas only: in a text field Ctrl+C / Ctrl+V keep copying text.
            action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            self.canvas_actions.append(action)
            action.triggered.connect(self.guarded(callback))
            if visible:
                tools.addWidget(button(title, callback))
        self.snap_action = QCheckBox(tr("Ajustar a cuadrícula"))
        self.snap_action.setChecked(True)
        tools.addWidget(self.snap_action)
        self.zoom_field = QComboBox(); self.zoom_field.setMinimumWidth(112); self.zoom_field.addItems([tr("Encajar"),"50%","75%","100%","150%","200%"])
        def zoom():
            if self.zoom_field.currentIndex()==0:
                self.view.fit_canvas()
            else:
                factor = int(self.zoom_field.currentText().rstrip("%"))/100
                self.view.auto_fit=False; self.view.resetTransform(); self.view.scale(factor,factor)
        self.zoom_field.activated.connect(zoom); tools.addWidget(self.zoom_field)
        self.canvas_bar = bar = QWidget(); bar.setObjectName("canvasBar"); bar.setLayout(tools)
        tools.setContentsMargins(8, 4, 8, 4)
        layout.addWidget(bar)
        self.graphics_splitter = QSplitter()
        splitter = self.graphics_splitter
        layout.addWidget(splitter, 1)
        resources = QWidget()
        resources.setObjectName("resources")
        self.resources_panel = resources
        resources.setMinimumWidth(210)
        resources.setMaximumWidth(232)
        box = QVBoxLayout(resources)
        box.setContentsMargins(8, 8, 8, 8)
        box.setSpacing(5)
        header = QHBoxLayout(); header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(label(tr("PROYECTO"), "sectionTitle")); header.addStretch()
        self.add_screen_button = QToolButton(); self.add_screen_button.setObjectName("linkButton")
        self.add_screen_button.setText(tr("+ Pantalla")); self.add_screen_button.setToolTip(tr("Crear una pantalla"))
        self.add_screen_button.clicked.connect(self.guarded(lambda: self.new_document(False)))
        header.addWidget(self.add_screen_button)
        box.addLayout(header)
        box.addWidget(self.project_label)
        self.navigation = ProjectTree(self)
        self.navigation.currentItemChanged.connect(self.select_document)
        self.navigation.setToolTip(tr("Clic derecho para crear, renombrar, duplicar o eliminar. Arrastra para mover a una carpeta."))
        self.resource_tabs = QTabWidget()
        self.resource_tabs.addTab(self.navigation, tr("Proyecto"))
        self.layers = QListWidget(); self.layers.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.layers.itemSelectionChanged.connect(self.select_layers)
        self.layers.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.layers.customContextMenuRequested.connect(self.layer_menu)
        self.layers.setToolTip(tr("Elementos de la pantalla abierta, del fondo al frente. Selecciona aquí los que se tapan entre sí; "
                               "clic derecho para ocultar, bloquear u ordenar."))
        layers_page = QWidget(); layers_box = QVBoxLayout(layers_page); layers_box.setContentsMargins(0, 0, 0, 0)
        layers_hint = label(tr("Úsalo solo para elegir un elemento tapado por otro. Para el resto, clic derecho sobre el elemento."))
        layers_hint.setWordWrap(True)
        layers_box.addWidget(layers_hint); layers_box.addWidget(self.layers, 1)
        self.resource_tabs.addTab(layers_page, tr("Elementos"))
        self.resource_tabs.setTabToolTip(1, self.layers.toolTip())
        box.addWidget(self.resource_tabs, 1)
        box.addSpacing(4)
        self.toolbox_title = QToolButton();self.toolbox_title.setText(tr('Herramientas de dibujo ▾'))
        self.toolbox_title.setCheckable(True);self.toolbox_title.setChecked(True)
        box.addWidget(self.toolbox_title)
        self.toolbox = Toolbox()
        self.toolbox.itemClicked.connect(lambda item: item.data(Qt.ItemDataRole.UserRole) and self.add_element(item.data(Qt.ItemDataRole.UserRole)))
        self.tool_options=QWidget(); options=QVBoxLayout(self.tool_options);options.setContentsMargins(0,0,0,0)
        self.tool_search=QLineEdit();self.tool_search.setPlaceholderText(tr('🔍 Buscar herramienta…'));self.tool_search.setClearButtonEnabled(True)
        options.addWidget(self.tool_search);box.addWidget(self.tool_options)
        self.tool_search.textChanged.connect(self.toolbox.filter)
        def collapse_tools(checked):
            self.toolbox.setVisible(checked);self.tool_options.setVisible(checked)
            QSettings('abSCADA','Studio').setValue('toolsExpanded',checked)
        self.toolbox_title.toggled.connect(collapse_tools)
        box.addWidget(self.toolbox)
        self.workspace_row.insertWidget(0, resources)
        center = QWidget()
        center_layout = QVBoxLayout(center)
        center_layout.setContentsMargins(6, 0, 6, 0)
        center_layout.setSpacing(3)
        self.scene = CanvasScene(self)
        self.scene.selectionChanged.connect(self.show_properties)
        self.view = CanvasView(self.scene, self)
        for action in self.canvas_actions:
            self.view.addAction(action)
        self.first_steps = FirstSteps(self)
        center_layout.addWidget(self.first_steps)
        center_layout.addWidget(self.view, 1)
        splitter.addWidget(center)
        self.inspector_panel = self.build_inspector()
        splitter.addWidget(self.inspector_panel)
        splitter.setChildrenCollapsible(False)
        splitter.setSizes([850, 310])
        # Only while a line / pipe / polyline is being drawn: going back to selection.
        self.select_tool_button = button(tr("✕ Terminar dibujo (Esc)"), lambda: self.view.set_drawing_tool(None))
        self.select_tool_button.hide()
        tools.insertWidget(1, self.select_tool_button)
        self.snap_action.toggled.connect(self.set_document_snap)
        order = QToolButton(); order.setText(tr("Orden")); order.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(order)
        for title, mode in ((tr("Traer al frente"),"front"),(tr("Subir un nivel"),"up"),(tr("Bajar un nivel"),"down"),(tr("Enviar al fondo"),"back")):
            menu.addAction(title, self.guarded(lambda mode=mode: self.order_elements(mode)))
        menu.addSeparator()
        from .selection_editor import copy_style,paste_style
        menu.addAction(tr('Copiar formato'),self.guarded(lambda:copy_style(self)));menu.addAction(tr('Pegar formato'),self.guarded(lambda:paste_style(self)))
        menu.addAction(tr('Copiar solo colores'),self.guarded(lambda:copy_style(self,colors_only=True)))
        menu.addSeparator()
        menu.addAction(tr('Agrupar'),self.guarded(self.group_elements));menu.addAction(tr('Desagrupar'),self.guarded(self.ungroup_elements))
        order.setMenu(menu); tools.insertWidget(2,order)
        align = QToolButton(); align.setText(tr("Alinear")); align.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(align)
        for title, mode in ((tr("Izquierda"),"left"),(tr("Centro horizontal"),"center"),(tr("Derecha"),"right"),(tr("Arriba"),"top"),(tr("Centro vertical"),"middle"),(tr("Abajo"),"bottom")):
            menu.addAction(title, self.guarded(lambda mode=mode: self.align_elements(mode)))
        align.setMenu(menu); tools.insertWidget(3,align)
        self.graphics_page = page

    def build_inspector(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(268)
        scroll.setMaximumWidth(360)
        inspector = QWidget()
        inspector.setObjectName("inspector")
        layout = QVBoxLayout(inspector)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(5)
        self.selection_label = label(tr("PROPIEDADES"), "sectionTitle")
        layout.addWidget(self.selection_label)
        self.screen_properties = ScreenProperties(self)
        layout.addWidget(self.screen_properties)
        self.drawing_properties = DrawingProperties(self)
        self.element_draft = draft = Draft(self.drafts, tr("Propiedades del elemento"), self.apply_element)
        self.inspector_fields = QWidget()
        body = QVBoxLayout(self.inspector_fields)
        body.setContentsMargins(0, 0, 0, 0)
        body.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.id_field = QLineEdit()
        identity = QFormLayout()
        identity.addRow(tr("Nombre"), self.id_field)
        body.addLayout(identity)
        draft.watch("id", self.id_field)
        geometry = QGroupBox(tr("Posición y tamaño"))
        grid = QGridLayout(geometry)
        self.property_fields = {}
        for index, (key, title) in enumerate((("x", "X"), ("y", "Y"), ("w", tr("Ancho")), ("h", tr("Alto")))):
            field = QDoubleSpinBox()
            field.setRange(-MAX_COORDINATE, MAX_COORDINATE)   # the size limits depend on the element
            field.setCorrectionMode(QDoubleSpinBox.CorrectionMode.CorrectToNearestValue)
            field.setDecimals(1)
            field.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
            self.property_fields[key] = field
            grid.addWidget(QLabel(title), index//2, index%2*2)
            grid.addWidget(field, index//2, index%2*2+1)
            draft.watch(key, field)
        body.addWidget(geometry)
        grid.setColumnStretch(1,1);grid.setColumnStretch(3,1)
        body.addWidget(self.drawing_properties)
        self.content_group = QGroupBox(tr("Contenido y variable"))
        form = QFormLayout(self.content_group)
        from .project_text_editor import ProjectTextField
        self.text_field, self.unit_field = ProjectTextField(self), QLineEdit()
        self.tooltip_field = ProjectTextField(self)
        draft.watch("tooltip", self.tooltip_field)
        self.tag_field = QComboBox()
        self.tag_field.setEditable(True)
        self.decimals_field = QSpinBox()
        self.decimals_field.setRange(0, 10)
        for title, field in ((tr("Texto"), self.text_field), (tr("Variable"), self.tag_field), (tr("Unidad"), self.unit_field), (tr("Decimales"), self.decimals_field)):
            form.addRow(title, field)
        form.addRow(tr('Ayuda'), self.tooltip_field)
        for key, field in (("text", self.text_field), ("unit", self.unit_field), ("decimals", self.decimals_field), ("tag", self.tag_field)):
            draft.watch(key, field)
        from .selection_editor import select_tag
        self.tag_picker_button=button(tr('Seleccionar variable…'),lambda:select_tag(self))
        form.addRow(self.tag_picker_button)
        body.addWidget(self.content_group)
        self.text_list_button = button(tr("Configurar textos…"), lambda: edit_text_list(self))
        body.addWidget(self.text_list_button)
        appearance = QGroupBox(tr("Apariencia"))
        self.appearance_group = appearance
        form = QFormLayout(appearance)
        self.font_field = QSpinBox()
        self.font_field.setRange(8, 72)
        draft.watch("font_size", self.font_field)
        form.addRow(tr("Tamaño texto"), self.font_field)
        self.bold_field = QCheckBox(tr("Negrita")); self.bold_field.clicked.connect(self.auto_apply)
        self.align_field = QComboBox(); self.align_field.addItems([tr("Izquierda"), tr("Centro"), tr("Derecha")])
        self.align_field.activated.connect(self.auto_apply)
        self.text_color_field = ColorField(self.auto_apply, draft, "text_color")
        self.border_color_field = ColorField(self.auto_apply, draft, "border_color")
        form.addRow(self.bold_field); form.addRow(tr("Alineación"),self.align_field)
        form.addRow(tr("Texto"),self.text_color_field); form.addRow(tr("Borde"),self.border_color_field)
        self.color_field = ColorField(self.auto_apply, draft, "color")
        form.addRow(tr('Fondo'),self.color_field)
        body.addWidget(appearance)
        self.range_group = QGroupBox(tr("Escala"))
        form = QFormLayout(self.range_group)
        self.min_field, self.max_field = QDoubleSpinBox(), QDoubleSpinBox()
        for key, field in (("min", self.min_field), ("max", self.max_field)):
            field.setRange(-1e9, 1e9)
            draft.watch(key, field)
        form.addRow(tr("Mínimo"), self.min_field)
        form.addRow(tr("Máximo"), self.max_field)
        from .gauges import STYLES as GAUGE_STYLES
        self.gauge_style_field = QComboBox()
        for key, title in GAUGE_STYLES.items():
            self.gauge_style_field.addItem(title, key)
        self.gauge_style_field.activated.connect(self.auto_apply)
        self.warning_field, self.alarm_field = QLineEdit(), QLineEdit()
        for key, field in (("warning", self.warning_field), ("alarm", self.alarm_field)):
            field.setPlaceholderText(tr("Sin umbral"))
            draft.watch(key, field)
        form.addRow(tr("Estilo"), self.gauge_style_field)
        form.addRow(tr("Aviso desde"), self.warning_field)
        form.addRow(tr("Alarma desde"), self.alarm_field)
        body.addWidget(self.range_group)
        self.action_group = QGroupBox(tr("Acción de operación"))
        form = QFormLayout(self.action_group)
        self.action_field = QComboBox()
        self.action_field.addItem(tr("Alternar marcha / paro"), "toggle")
        self.action_field.addItem(tr("Escribir valor"), "set")
        self.action_field.addItem(tr("Abrir pantalla"), "screen")
        self.action_field.addItem(tr("Abrir emergente"), "popup")
        self.action_field.addItem(tr("Abrir objeto de librería emergente"), "faceplate_popup")
        self.action_field.addItem(tr("Cerrar emergente"), "close_popup")
        self.action_field.addItem(tr("Ejecutar script"), "script")
        self.action_field.addItem(tr('Cambiar idioma'), 'set_language')
        self.language_target_field = QComboBox()
        self.language_target_field.addItems(self.project.manifest.get('languages', ['es']))
        self.language_target_field.activated.connect(self.auto_apply)
        form.addRow(tr('Idioma'), self.language_target_field)
        self.action_field.addItem(tr("Pulsador momentáneo (1 / 0)"), "momentary")
        self.action_field.addItem(tr("Escribir al pulsar y soltar"), "press_release")
        self.action_field.addItem(tr("Lista de acciones"), "sequence")
        self.action_field.activated.connect(self.auto_apply)
        self.value_field = QLineEdit()
        draft.watch("value", self.value_field)
        form.addRow(tr("Acción"), self.action_field)
        self.sequence_summary = QLabel(); self.sequence_summary.setWordWrap(True)
        form.addRow(self.sequence_summary)
        self.sequence_button = QPushButton(tr("Editar acciones…"))
        self.sequence_button.clicked.connect(self.edit_button_actions)
        form.addRow(self.sequence_button)
        form.addRow(tr("Valor"), self.value_field)
        self.press_value_field=QLineEdit();self.release_value_field=QLineEdit()
        for key,title,field in [('press_value',tr('Al pulsar'),self.press_value_field),('release_value',tr('Al soltar'),self.release_value_field)]:
            draft.watch(key,field);form.addRow(title,field)
        self.screen_field = QComboBox()
        self.screen_field.activated.connect(self.auto_apply)
        form.addRow(tr("Pantalla"), self.screen_field)
        self.script_field = QComboBox()
        self.script_field.activated.connect(self.auto_apply)
        form.addRow(tr("Script"), self.script_field)
        self.popup_template_field = QComboBox()
        self.popup_template_field.activated.connect(self.auto_apply)
        form.addRow(tr("Objeto"), self.popup_template_field)
        self.popup_bindings = QWidget()
        self.popup_binding_form = QFormLayout(self.popup_bindings)
        self.popup_binding_form.setContentsMargins(0, 0, 0, 0)
        self.popup_binding_fields = {}
        form.addRow(self.popup_bindings)
        self.popup_variants = button(tr("Alternativas según condiciones…"), self.edit_popup_variants)
        self.popup_variants.setToolTip(tr("Abrir otro objeto cuando se cumpla una condición; si no se cumple ninguna, el de arriba"))
        form.addRow(self.popup_variants)
        self.popup_title_field = ProjectTextField(self)
        self.popup_title_field.setPlaceholderText(tr("Automático: objeto · equipo"))
        draft.watch("popup_title", self.popup_title_field)
        form.addRow(tr("Título"), self.popup_title_field)
        self.popup_modal = QCheckBox(tr("Bloquear la ventana principal"))
        self.popup_modal.clicked.connect(self.auto_apply)
        form.addRow(self.popup_modal)
        self.popup_monitor = QComboBox()
        self.popup_monitor.addItem(tr("Junto a la ventana que la abre"), 0)
        from .operation_windows import MAX_MONITORS
        for number in range(1, MAX_MONITORS + 1):
            self.popup_monitor.addItem(tr("Monitor {number}", number=number), number)
        self.popup_monitor.activated.connect(self.auto_apply)
        form.addRow(tr("Monitor"), self.popup_monitor)
        self.popup_mode = QComboBox()
        from .display_editor import MODE_TITLES
        for key, title in MODE_TITLES:
            self.popup_mode.addItem(title, key)
        self.popup_mode.activated.connect(self.auto_apply)
        form.addRow(tr("Modo"), self.popup_mode)
        self.popup_on_top = QCheckBox(tr("Siempre encima de otras aplicaciones"))
        self.popup_on_top.clicked.connect(self.auto_apply)
        form.addRow(self.popup_on_top)
        self.target_container_field = QComboBox()
        self.target_container_field.activated.connect(self.auto_apply)
        form.addRow(tr("Abrir en"), self.target_container_field)
        body.insertWidget(body.indexOf(appearance),self.action_group)
        self.container_group = QGroupBox(tr("Contenedor de pantalla"))
        container_form = QFormLayout(self.container_group)
        self.container_screen_field = QComboBox()
        self.container_screen_field.activated.connect(self.auto_apply)
        container_form.addRow(tr("Pantalla inicial"), self.container_screen_field)
        body.addWidget(self.container_group)
        self.image_group = QGroupBox(tr("Archivo de imagen"))
        image_layout = QVBoxLayout(self.image_group)
        self.image_label = label(tr("Sin archivo"))
        self.image_label.setWordWrap(True)
        image_layout.addWidget(self.image_label)
        image_layout.addWidget(button(tr("Elegir imagen…"), self.choose_image))
        body.addWidget(self.image_group)
        self.binding_group = QGroupBox(tr("Parámetros del objeto de librería"))
        self.binding_form = QFormLayout(self.binding_group)
        self.binding_fields = {}
        body.addWidget(self.binding_group)
        self.viewer_group = QGroupBox(tr("Visor"))
        viewer_form = QVBoxLayout(self.viewer_group)
        self.viewer_summary = label("")
        self.viewer_summary.setWordWrap(True)
        viewer_form.addWidget(self.viewer_summary)
        self.viewer_button = button(tr("Configurar…"), self.configure_viewer)
        viewer_form.addWidget(self.viewer_button)
        body.addWidget(self.viewer_group)
        # Typed fields apply through their draft, lists and boxes at once (auto_apply): there is no «Aplicar» button.
        from .dynamic_editor import edit_dynamics
        dynamic = button(tr('Propiedades dinámicas…'), lambda: edit_dynamics(self))
        dynamic.setToolTip(tr("Cambiar color, visibilidad, habilitación o texto según el valor de las variables"))
        body.insertWidget(body.indexOf(appearance), dynamic)
        advanced = QToolButton(); advanced.setText(tr("Avanzado")); advanced.setObjectName("linkButton")
        advanced.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        advanced_menu = QMenu(advanced)
        advanced_menu.addAction(tr("Editar el elemento como JSON…"), self.guarded(self.edit_selected_json))
        advanced.setMenu(advanced_menu)
        body.addWidget(advanced, 0, Qt.AlignmentFlag.AlignRight)
        from .selection_editor import CommonProperties
        self.common_properties=CommonProperties(self);self.common_properties.hide()
        layout.addWidget(self.common_properties)
        layout.addWidget(self.inspector_fields)
        layout.addStretch()

        self.inspector_fields.hide()
        # Long combo items and wide numeric ranges must not force a horizontal scrollbar
        # (fonts are wider on Linux): let those fields shrink to the panel width.
        for combo in inspector.findChildren(QComboBox):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(8)
        for spin in inspector.findChildren(QDoubleSpinBox) + inspector.findChildren(QSpinBox):
            spin.setMinimumWidth(64)
        scroll.setWidget(inspector)
        return scroll

    def build_variables(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        tools = QHBoxLayout()
        tools.addWidget(button(tr("+ Nueva variable"), self.add_variable, True))
        tools.addWidget(button(tr("Editar…"), self.edit_variable_form))
        tools.addWidget(button(tr("Duplicar…"), self.duplicate_variable))
        tools.addWidget(button(tr("Importar tabla…"), self.guarded(self.import_variables)))
        more = QToolButton(); more.setText(tr("Más")); more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        more_menu = QMenu(more)
        more_menu.addAction(tr("Importar DB de TIA Portal…"), self.guarded(self.import_tia_db))
        more_menu.addAction(tr("Exportar variables a CSV…"), self.guarded(self.export_variables))
        more_menu.addAction(tr("Copiar variables como tabla"), self.guarded(self.copy_variables))
        more_menu.addAction(tr("Nueva carpeta…"), self.guarded(lambda: self.new_variable_folder("")))
        more_menu.addSeparator()
        more_menu.addAction(tr("Expandir todas las estructuras"), lambda: self.table.expandAll())
        more_menu.addAction(tr("Contraer todas las estructuras"), lambda: self.table.collapseAll())
        more_menu.addSeparator()
        more_menu.addAction(tr("Editar como JSON (avanzado)…"), self.guarded(self.edit_variables))
        more.setMenu(more_menu); tools.addWidget(more)
        tools.addStretch()
        # A search box, clearly apart from the creation buttons: typing here only filters the list.
        self.filter = QLineEdit()
        self.filter.setObjectName("searchField")
        self.filter.setPlaceholderText(tr("🔍 Filtrar la lista…"))
        self.filter.setToolTip(tr("Muestra solo las variables cuyo nombre, tipo, conexión o dirección contienen este texto"))
        self.filter.setClearButtonEnabled(True)
        self.filter.setFixedWidth(300)
        self.filter.textChanged.connect(self.filter_variables_later)
        tools.addWidget(self.filter)
        layout.addLayout(tools)
        self.filter_notice = QLabel(); self.filter_notice.setObjectName("filterNotice"); self.filter_notice.hide()
        self.filter_notice.setTextFormat(Qt.TextFormat.RichText)
        self.filter_notice.linkActivated.connect(lambda link: self.filter.clear())
        layout.addWidget(self.filter_notice)
        # The last row of the list, or the one opened between two others: a new variable is typed there.
        self.new_variable_field = NameEntry(self.drafts, tr("Nueva variable"), self.create_variable, self.abandon_variable_row)
        self.new_variable_field.setObjectName("newVariableName")
        self.new_variable_field.setFrame(False)
        self.new_variable_field.setPlaceholderText(tr("+ Nueva variable: escribe el nombre y pulsa Intro"))
        self.type_draft = Draft(self.drafts, tr("Tipo de la variable"), self.apply_row_type)
        self.row_spec = None
        self.table = VariableTree(self, self.new_variable_field)
        self.table.customContextMenuRequested.connect(
            lambda pos: self.variable_menu(self.table.key(self.table.indexAt(pos)), self.table.viewport().mapToGlobal(pos)))
        self.table.doubleClicked.connect(self.edit_variable_form)
        self.table.selectionModel().currentChanged.connect(self.show_row_widgets)
        self.pending_variable_index = None   # where the row being typed will be inserted; None = at the end
        self.pending_variable_folder = ""     # folder of the variable being typed
        layout.addWidget(self.table, 1)
        self.variables_page = page

    def make_table(self, headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        table.setAlternatingRowColors(True)
        # The row number is the position in the project file; the header shows it.
        table.verticalHeader().setDefaultSectionSize(42)
        table.verticalHeader().setMinimumWidth(34)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        return table

    def build_catalogs(self):
        for key, title, headers in (("types", tr("+ Nuevo tipo"), [tr("Tipo"), tr("Campos"), tr("Definición")]),
                                    ("connections", tr("+ Nueva conexión"), [tr("Nombre"), tr("Protocolo"), tr("Equipo"), tr("Ciclo"), tr("Peticiones por ciclo"), tr("Configuración"), tr("Runtime activo")])):
            page = QWidget()
            layout = QVBoxLayout(page)
            layout.setContentsMargins(0, 0, 0, 0)
            row = QHBoxLayout()
            row.addStretch()
            row.addWidget(button(title, lambda checked=False, k=key: self.edit_catalog(k, True), True))
            row.addWidget(button(tr("Editar…"), lambda checked=False, k=key: self.edit_catalog(k, False)))
            row.addWidget(button(tr("Eliminar"), lambda checked=False, k=key: self.delete_catalog(k)))
            row.addWidget(button(tr("JSON avanzado…"), lambda checked=False, k=key: self.edit_catalog_json(k)))
            layout.addLayout(row)
            table = self.make_table(headers)
            table.cellDoubleClicked.connect(lambda row, col, k=key: self.edit_catalog(k, False))
            table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            table.customContextMenuRequested.connect(lambda pos, k=key, t=table: self.catalog_menu(k, t, t.viewport().mapToGlobal(pos), t.rowAt(pos.y())))
            setattr(self, key + "_table", table)
            layout.addWidget(table, 1)
            if key == "connections":
                self.connection_plan = ConnectionPlan(self, table, PLANNED)
                layout.addWidget(self.connection_plan, 1)
            if key == "types":
                # Last line of the list: type the name of a new data type and press Enter.
                self.new_type_field = NameEntry(self.drafts, tr("Nuevo tipo"), self.create_type)
                self.new_type_field.setObjectName("newTypeName")
                self.new_type_field.setPlaceholderText(tr("+ Nuevo tipo: escribe el nombre y pulsa Intro"))
                layout.addWidget(self.new_type_field)
            setattr(self, key + "_page", page)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        layout.addWidget(self.log)
        self.diagnostics_page = page

    def select_document(self, item, previous=None):
        value = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if not value or value[0] not in {"screens", "faceplates"}:
            return
        from .faceplate_libraries import owner
        if value[0] == 'faceplates' and owner(self.project, value[1]):
            # Read-only objects are used, not edited: drag them onto a screen or copy them first.
            self.statusBar().showMessage(tr("Objeto de solo lectura: arrástralo al lienzo para usarlo, o clic derecho → "
                                         "«Copiar al proyecto para modificarlo»"), 8000)
            return
        self.open_document(*value)

    def open_document(self, kind, name, selected_ids=()):
        """Show a screen or a library object in the canvas and in the project tree."""
        if self.drafts.resolve():       # typed for the document that is open
            self.view.set_drawing_tool(None)
            self.document_kind, self.document_name = kind, name
            self.navigate(kind)
            self.render_scene(selected_ids)
        self.navigation.show_document((self.document_kind, self.document_name))

    def document(self):
        return getattr(self.project, self.document_kind)[self.document_name]

    def open_faceplate_template(self, template):
        from .faceplate_libraries import owner
        if owner(self.project, template):
            from .library_editor import LibraryDialog
            LibraryDialog(self).exec()
            return
        self.open_document("faceplates", template)

    def render_scene(self, selected_ids=()):
        from .project_languages import languages
        codes = languages(self.project)
        if [self.editing_language_field.itemText(i) for i in range(self.editing_language_field.count() - 1)] != codes:
            if self.editing_language not in codes:
                self.editing_language = default_language(self.project)
            self.fill_language_field()
        self.scene.blockSignals(True)
        self.scene.clear()
        document = self.document()
        self.scene.setSceneRect(0, 0, document["width"], document["height"])
        for element in document["elements"]:
            item = ElementItem(self, element)
            self.scene.addItem(item)
            item.setSelected(element["id"] in selected_ids)
        self.scene.blockSignals(False)
        self.refresh_layers()
        self.snap_action.blockSignals(True); self.snap_action.setChecked(document.get("snap_to_grid",True)); self.snap_action.blockSignals(False)
        startup = self.document_kind == "screens" and self.document_name == self.project.manifest["startup_screen"]
        self.document_label.setText(self.document_name + (tr("  ▶ pantalla de inicio") if startup else ""))
        if self.view.auto_fit:
            self.view.fit_canvas()
        self.show_properties()

    def show_properties(self):
        if not hasattr(self, "inspector_fields"):
            return
        items = self.scene.selectedItems()
        self.screen_properties.setVisible(not items)
        self.screen_properties.refresh() if not items else self.screen_properties.draft.close()
        self.sync_layer_selection()
        self.common_properties.setVisible(len(items)>1)
        self.common_properties.refresh() if len(items)>1 else self.common_properties.draft.close()
        self.inspector_fields.setVisible(len(items) == 1)
        self.inspector_fields.setEnabled(len(items) == 1)
        self.selection_label.setText((tr("PROPIEDADES DE PANTALLA") if self.document_kind == "screens" else tr("PROPIEDADES DEL OBJETO DE LIBRERÍA")) if not items else tr("{count} ELEMENTOS", count=len(items)) if len(items) > 1 else TOOL_NAMES[items[0].element["kind"]].upper())
        if len(items)!=1:
            self.element_draft.close(); self.drawing_properties.close()
            return
        e = items[0].element
        self.element_draft.reload((self.document_kind, self.document_name, e["id"], self.editing_language),
                                  lambda: self.load_element(e))

    def load_element(self, e):
        """Fill the inspector with an element."""
        self.id_field.setText(e["id"])
        least = dict(zip(("w", "h"), minimum_size(e["kind"])))
        for key, field in self.property_fields.items():
            field.setMinimum(min(least[key], e[key]) if key in least else -MAX_COORDINATE)
            field.setToolTip(tr("Mínimo {value}", value=least[key]) if key in least else "")
            field.setValue(e[key])
        self.text_field.set_value(e.get("text", ""))
        self.tooltip_field.set_value(e.get('tooltip', ''))
        self.tag_field.clear()
        from .selection_editor import available_tags
        from .dynamics import compatible
        self.tag_field.addItems(['']+[name for name,tag in available_tags(self).items() if compatible(e,tag)])

        self.tag_field.setCurrentText(e.get("tag", ""))
        self.unit_field.setText(e.get("unit", ""))
        self.decimals_field.setValue(e.get("decimals", 2))
        self.font_field.setValue(e.get("font_size", 15))
        self.bold_field.setChecked(e.get("bold", False))
        self.align_field.setCurrentIndex({"left":0,"center":1,"right":2}[e.get("text_align","center")])
        self._display_text_color = e.get("text_color", "#f8fafc" if QColor(e.get("color", "#f1f5f9")).lightness()<110 else "#273b53")
        self.text_color_field.setText(self._display_text_color)
        self.border_color_field.setText(e.get("border_color", "#ccd7e3"))
        self.color_field.setText(e.get("color", ""))
        self.min_field.setValue(e.get("min", 0))
        self.max_field.setValue(e.get("max", 100))
        self.gauge_style_field.setCurrentIndex(max(0, self.gauge_style_field.findData(e.get("gauge_style", "dial"))))
        self.warning_field.setText(f'{e["warning"]:g}' if "warning" in e else "")
        self.alarm_field.setText(f'{e["alarm"]:g}' if "alarm" in e else "")
        for field in (self.gauge_style_field, self.warning_field, self.alarm_field):
            self.range_group.layout().setRowVisible(field, e["kind"] == "gauge")
        self.action_field.setCurrentIndex(max(0, self.action_field.findData(e.get("action", "toggle"))))
        self.screen_field.clear(); self.screen_field.addItems(list(self.project.screens))
        self.screen_field.setCurrentText(e.get("screen", self.document_name))
        self.screen_field.setEnabled(e.get("action") in {"screen", "popup"})
        opens_window = e.get("action") in {"popup", "faceplate_popup"}
        self.popup_modal.setVisible(opens_window)
        self.popup_modal.setChecked(e.get("modal", False))
        window = e.get("window", {})
        self.popup_monitor.setCurrentIndex(max(0, self.popup_monitor.findData(window.get("monitor", 0))))
        self.popup_on_top.setChecked(window.get("on_top", False))
        self.popup_mode.setCurrentIndex(max(0, self.popup_mode.findData(window.get("mode", "normal"))))
        for widget in (self.popup_monitor, self.popup_mode, self.popup_on_top):
            self.action_group.layout().setRowVisible(widget, opens_window)
        self.refresh_popup_faceplate(e)
        self.target_container_field.clear()
        self.target_container_field.addItem(tr("Zona actual"), "")
        self.target_container_field.addItem(tr("Ventana completa"), "__window__")
        from .screen_layouts import containers
        for name in sorted({c['id'] for doc in self.project.screens.values() for c in containers(doc)}):
            self.target_container_field.addItem(name, name)
        self.target_container_field.setCurrentIndex(max(0, self.target_container_field.findData(e.get('target_container', ''))))
        self.action_group.layout().setRowVisible(self.target_container_field, e.get('action') == 'screen')
        self.container_group.setVisible(e['kind'] == 'screen_container')
        self.container_screen_field.clear()
        self.container_screen_field.addItem(tr('(sin pantalla)'), '')
        for name, doc in self.project.screens.items():
            if name != self.document_name and not containers(doc):
                self.container_screen_field.addItem(name, name)
        self.container_screen_field.setCurrentIndex(max(0, self.container_screen_field.findData(e.get('screen', ''))))
        from .script_tree import choices as script_choices
        self.script_field.clear()
        for name, text in script_choices(self.project): self.script_field.addItem(text, name)
        self.script_field.setCurrentIndex(max(0, self.script_field.findData(e.get('script', ''))))
        self.action_group.layout().setRowVisible(self.script_field, e.get('action') == 'script')
        self.action_group.layout().setRowVisible(self.screen_field, e.get('action') in {'screen','popup'})
        self.action_group.layout().setRowVisible(self.value_field, e.get('action') == 'set')
        for key,field in [('press_value',self.press_value_field),('release_value',self.release_value_field)]:
            field.setText(str(e.get(key,'')));self.action_group.layout().setRowVisible(field,e.get('action')=='press_release')
        self.language_target_field.clear()
        self.language_target_field.addItems(self.project.manifest.get('languages', ['es']))
        self.language_target_field.setCurrentText(e.get('language', self.editing_language))
        self.action_group.layout().setRowVisible(self.language_target_field, e.get('action') == 'set_language')
        self.value_field.setText(str(e.get("value", "")))
        self.value_field.setEnabled(e.get("action") == "set")
        from .button_actions import label as action_label
        sequence = e.get("action") == "sequence"
        self.sequence_summary.setText("\n".join(f"{n}. {action_label(step)}" for n, step in enumerate(e.get("actions", []), 1))
                                      or tr("Sin acciones"))
        for widget in (self.sequence_summary, self.sequence_button):
            self.action_group.layout().setRowVisible(widget, sequence)
        self.content_group.setVisible(e["kind"] not in {"screen_container", "faceplate", "trend", "alarm_view"} | PATH_KINDS | SHAPE_KINDS)
        self.text_list_button.setVisible(e["kind"] == "text_list")
        for field,kinds in [(self.text_field,{'text','input','button','gauge'}),(self.unit_field,{'text','input','gauge'}),(self.decimals_field,{'text','input','gauge'})]:
            self.content_group.layout().setRowVisible(field,e['kind'] in kinds)
        show_tag=e['kind'] in {'text','input','lamp','bar','gauge','text_list'} or (e['kind']=='button' and e.get('action','toggle') in {'toggle','set','momentary','press_release'})
        self.content_group.layout().setRowVisible(self.tag_field,show_tag)
        self.tag_picker_button.setVisible(show_tag)
        self.appearance_group.setVisible(e["kind"] in {"text","button","input","text_list","gauge"} | SHAPE_KINDS)
        for widget in (self.font_field,self.bold_field,self.align_field,self.text_color_field,self.border_color_field):
            visible = e["kind"] in {"text","button","input","text_list"}
            widget.setVisible(visible)
            title = self.appearance_group.layout().labelForField(widget)
            if title: title.setVisible(visible)
        self.drawing_properties.setVisible(e["kind"] in PATH_KINDS | SHAPE_KINDS)
        if e["kind"] in PATH_KINDS | SHAPE_KINDS:
            self.drawing_properties.refresh(e)
        else:
            self.drawing_properties.close()
        self.viewer_group.setVisible(e["kind"] in {"trend", "alarm_view"})
        if e["kind"] == "trend":
            trend = self.project.trends.get(e.get("view"), {})
            self.viewer_group.setTitle(tr("Gráfica"))
            self.viewer_summary.setText(tr("{get}\n{len} curvas · {len2} ejes · ventana {get2} s", get=resolve(trend.get('title', ''), self.editing_language, default_language(self.project)), len=len(trend.get('curves', [])), len2=len(trend.get('axes', [])), get2=trend.get('window_seconds', 600)))
            self.viewer_button.setText(tr("Configurar gráfica…"))
        elif e["kind"] == "alarm_view":
            view = self.project.alarm_views.get(e.get("view"), {})
            self.viewer_group.setTitle(tr("Visor de alarmas"))
            self.viewer_summary.setText(resolve(view.get('title', ''), self.editing_language, default_language(self.project)))
            self.viewer_button.setText(tr("Configurar visor…"))
        self.range_group.setVisible(e["kind"] in {"bar", "gauge"})
        self.action_group.setVisible(e["kind"] == "button")
        self.image_group.setVisible(e["kind"] == "image")
        self.image_label.setText(e.get("source", tr("Sin archivo")))
        self.binding_group.setVisible(e["kind"] == "faceplate")
        focused = self.focused_parameter(getattr(self, "binding_fields", {}))
        while self.binding_form.count():
            entry = self.binding_form.takeAt(0)
            if entry.widget():
                entry.widget().deleteLater()
        self.element_draft.forget(*[("binding", parameter) for parameter in self.binding_fields])
        self.binding_fields = {}
        if e["kind"] == "faceplate":
            from .popup_variants_editor import binding_combo
            for parameter, kind in self.project.faceplates[e["template"]].get("parameters", {}).items():
                combo = binding_combo(self, e["template"], parameter, kind, e["bindings"][parameter])
                self.binding_fields[parameter] = self.element_draft.watch(("binding", parameter), combo)
                self.binding_form.addRow(parameter, combo)
            self.restore_parameter_focus(self.binding_fields, focused)

    @staticmethod
    def focused_parameter(fields):
        """The parameter whose list has the keyboard focus (Tab may have just moved to it)."""
        return next((name for name, combo in fields.items()
                     if combo.hasFocus() or (combo.lineEdit() is not None and combo.lineEdit().hasFocus())), None)

    @staticmethod
    def restore_parameter_focus(fields, parameter):
        # The lists are rebuilt after each change; the focus stays on the same parameter.
        if parameter in fields:
            fields[parameter].setFocus()

    def document_references(self):
        """``$`` references of the object being edited, with their kinds; none on a screen."""
        if self.document_kind != "faceplates":
            return {}
        from .structures import parameter_references
        return parameter_references(self.document().get("parameters", {}), self.project.types)

    def popup_binding_options(self, template, parameter, kind):
        """What can fill a parameter of an object (placed or opened in a window).

        A primitive takes a variable of its type; a structure or array takes a whole
        variable or part of one with the same shape. Inside an object, its own
        ``$`` references come first.
        """
        from .dynamics import parameter_writable
        from .structures import compatible
        types = self.project.types
        if kind in PRIMITIVES:
            needs_write = parameter_writable(self.project.faceplates[template], parameter, self.project.faceplates)
            options = [name for name, tag in self.index.tags().items()
                       if tag["type"] == kind and (not needs_write or tag.get("writable"))]
        else:
            options = [path for path, own in self.index.composites().items() if compatible(types, own, kind)]
        return ["$" + name for name, own in self.document_references().items() if compatible(types, own, kind)] + options

    def refresh_popup_faceplate(self, e):
        visible = e.get("action") == "faceplate_popup"
        layout = self.action_group.layout()
        for widget in (self.popup_template_field, self.popup_bindings, self.popup_title_field, self.popup_variants):
            layout.setRowVisible(widget, visible)
        count = len(e.get("variants", []))
        self.popup_variants.setText(tr("Alternativas según condiciones ({count})…", count=count) if count else tr("Alternativas según condiciones…"))
        self.popup_template_field.clear()
        self.popup_template_field.addItems(list(self.project.faceplates))
        self.popup_template_field.setCurrentText(e.get("template", ""))
        self.popup_title_field.set_value(e.get("title", ""))
        focused = self.focused_parameter(getattr(self, "popup_binding_fields", {}))
        while self.popup_binding_form.count():
            entry = self.popup_binding_form.takeAt(0)
            if entry.widget():
                entry.widget().deleteLater()
        self.element_draft.forget(*[("popup", parameter) for parameter in self.popup_binding_fields])
        self.popup_binding_fields = {}
        template = e.get("template")
        if not visible or template not in self.project.faceplates:
            return
        from .popup_variants_editor import binding_combo
        for parameter, kind in self.project.faceplates[template].get("parameters", {}).items():
            combo = binding_combo(self, template, parameter, kind, e.get("bindings", {}).get(parameter, ""))
            self.popup_binding_fields[parameter] = self.element_draft.watch(("popup", parameter), combo)
            self.popup_binding_form.addRow(parameter, combo)
        self.restore_parameter_focus(self.popup_binding_fields, focused)

    def edit_popup_variants(self):
        selected = self.scene.selectedItems()
        if len(selected) == 1 and selected[0].element.get("action") == "faceplate_popup":
            from .popup_variants_editor import edit_variants
            edit_variants(self, selected[0].element)

    def edit_button_actions(self):
        selected = self.scene.selectedItems()
        if len(selected) != 1 or selected[0].element.get("action") != "sequence":
            return
        from .button_actions_editor import ButtonActionsDialog
        element = selected[0].element
        dialog = ButtonActionsDialog(self, element)
        if dialog.exec():
            steps = dialog.result_steps()
            if steps != element.get("actions"):
                index = self.document()["elements"].index(element)
                updated = dict(copy.deepcopy(element), actions=steps)
                self.mutate(lambda: self.document()["elements"].__setitem__(index, updated), selected_ids=[element["id"]])

    def popup_faceplate_fields(self, e, previous):
        template = self.popup_template_field.currentText()
        if template not in self.project.faceplates:
            raise ValueError(tr("Crea primero un objeto de librería para abrirlo en una ventana"))
        same = template == previous.get("template")
        bindings = {}
        for parameter, kind in self.project.faceplates[template].get("parameters", {}).items():
            combo = self.popup_binding_fields.get(parameter) if same else None
            from .popup_variants_editor import combo_value
            value = combo_value(combo) if combo else ""
            if not value:
                # New template: forward a parameter with the same name, else the first match.
                options = self.popup_binding_options(template, parameter, kind)
                value = "$" + parameter if "$" + parameter in options else ""
            bindings[parameter] = value
        e.update(template=template, bindings=bindings)
        title = self.popup_title_field.text().strip()
        if title or isinstance(self.popup_title_field.original, dict):
            e["title"] = self.popup_title_field.translated_value()
        else:
            e.pop("title", None)
        e.pop("tag", None); e.pop("screen", None)

    def auto_apply(self, *args):
        if not self.element_draft.loading:
            self.apply_fields()

    def apply_fields(self):
        """Apply the inspector now. If it is refused, lists and boxes go back to the element and
        the typed text stays to be corrected."""
        if not self.drafts.finish(self.element_draft, explain=True, force=True):
            self.show_properties()

    def apply_element(self):
        """The inspector's fields to the selected element; raises if something is not valid."""
        selected = self.scene.selectedItems()
        if len(selected) != 1:
            return
        previous = selected[0].element
        e = copy.deepcopy(previous)
        tooltip = self.tooltip_field.translated_value()
        if tooltip:
            e['tooltip'] = tooltip
        else:
            e.pop('tooltip', None)
        e.update({key: field.value() for key, field in self.property_fields.items()})
        e.update(id=self.id_field.text().strip())
        if e["kind"] in {"text","button","input","text_list"}:
            e.update(text=self.text_field.translated_value(),font_size=self.font_field.value())
            e.update(bold=self.bold_field.isChecked(),text_align=["left","center","right"][self.align_field.currentIndex()],
                text_color=self.text_color_field.text(),border_color=self.border_color_field.text())
            if not QColor(e["text_color"]).isValid() or not QColor(e["border_color"]).isValid():
                raise ValueError(tr("Color inválido"))
            if "text_color" not in previous and e["text_color"] == self._display_text_color:
                e.pop("text_color")
        color = self.color_field.text().strip()
        if color and not QColor(color).isValid():
            raise ValueError(tr("Color inválido; usa un valor como #147d75"))
        if color:
            e["color"] = color
        else:
            e.pop("color", None)
        if e["kind"] == "faceplate":
            from .popup_variants_editor import combo_value
            e["bindings"] = {p: combo_value(combo) for p, combo in self.binding_fields.items()}
        else:
            if self.tag_field.currentText().strip():
                e["tag"] = self.tag_field.currentText().strip()
            else:
                e.pop("tag", None)
            if e["kind"] in {"text", "input"}:
                e.update(unit=self.unit_field.text(), decimals=self.decimals_field.value())
        if e['kind'] == 'screen_container':
            e['screen'] = self.container_screen_field.currentData() or ''
            e.pop('tag', None)
        if e["kind"] == "bar":
            e.update(min=self.min_field.value(), max=self.max_field.value())
        if e["kind"] == "gauge":
            e.update(min=self.min_field.value(), max=self.max_field.value(), text=self.text_field.translated_value(),
                     unit=self.unit_field.text(), decimals=self.decimals_field.value(),
                     gauge_style=self.gauge_style_field.currentData())
            for key, field in (("warning", self.warning_field), ("alarm", self.alarm_field)):
                raw = field.text().strip().replace(",", ".")
                if not raw:
                    e.pop(key, None)
                    continue
                try:
                    e[key] = float(raw)
                except ValueError:
                    raise ValueError(tr("Umbral inválido: escribe un número o déjalo vacío")) from None
        if e["kind"] == "button" and self.action_field.currentData() == "sequence":
            # Each action names its own variable and target; the first one is the previous single action.
            if previous.get("action") != "sequence":
                from .button_actions_editor import seed
                e["actions"] = seed(previous)
            for key in ("tag", "value", "script", "language", "screen", "target_container", "modal", "window",
                        "template", "bindings", "title", "variants", "press_value", "release_value"):
                e.pop(key, None)
            e["action"] = "sequence"
        elif e["kind"] == "button":
            e.pop("actions", None)
            e["action"] = self.action_field.currentData()
            if e['action'] == 'set_language':
                e['language'] = self.language_target_field.currentText()
                e.pop('tag', None)
            else:
                e.pop('language', None)
            tag = e.get('tag', '')
            from .dynamic_editor import reference_kind, available_tags
            kind = reference_kind(self, available_tags(self), tag)
            if e['action'] == 'toggle' and kind and kind != 'bool' and tag != previous.get('tag', ''):
                e['action'] = 'set'
            if e['action'] == 'screen':
                e['target_container'] = self.target_container_field.currentData() or ''
            else:
                e.pop('target_container', None)
            if e["action"] in {"screen", "popup"}:
                e["screen"] = self.screen_field.currentText()
                e.pop("tag", None)
            if e["action"] in {"popup", "faceplate_popup"}:
                e["modal"] = self.popup_modal.isChecked()
                window = {}
                if self.popup_monitor.currentData():
                    window["monitor"] = self.popup_monitor.currentData()
                if self.popup_mode.currentData() != "normal":
                    window["mode"] = self.popup_mode.currentData()
                if self.popup_on_top.isChecked():
                    window["on_top"] = True
                if window:
                    e["window"] = window
                else:
                    e.pop("window", None)
            else:
                e.pop("modal", None); e.pop("window", None)
            if e["action"] == "faceplate_popup":
                self.popup_faceplate_fields(e, previous)
            else:
                for key in ("template", "bindings", "title", "variants"):
                    e.pop(key, None)
            if e['action'] == 'script':
                e['script'] = self.script_field.currentData() or ''
                e.pop('tag', None); e.pop('screen', None)
            else:
                e.pop('script', None)
            if e["action"] == "close_popup":
                e.pop("tag", None)
                e.pop("screen", None)
            if e['action']=='press_release':
                from .value_editor import engineering_value
                for key,field,default in [('press_value',self.press_value_field,True if kind=='bool' else 1),('release_value',self.release_value_field,False if kind=='bool' else 0)]:
                    raw=field.text() or ('' if kind=='string' else str(default))
                    e[key]=engineering_value(raw,kind or 'string')
            if e["action"] == "set":
                raw_value = self.value_field.text()
                if not raw_value and previous.get("action", "toggle") != "set":
                    raw_value = {"bool": False, "int": 0, "float": 0.0, "string": ""}.get(kind, "")
                from .value_editor import engineering_value
                e["value"] = engineering_value(raw_value, kind or "string")
        if e != previous:
            index = self.document()["elements"].index(previous)
            self.change(lambda: self.document()["elements"].__setitem__(index, e), selected_ids=[e["id"]])

    def choose_image(self):
        selected = self.scene.selectedItems()
        if len(selected) != 1:
            return
        filename, _ = QFileDialog.getOpenFileName(self, tr("Seleccionar imagen"), "", tr("Imágenes (*.png *.jpg *.jpeg *.bmp *.svg)"))
        if filename:
            try:
                source = Path(filename).resolve()
                if not source.is_relative_to(self.project.root):
                    assets = self.project.root / "assets"
                    assets.mkdir(exist_ok=True)
                    target = assets / source.name
                    if target.exists():
                        target = assets / f"{source.stem}_{uuid.uuid4().hex[:6]}{source.suffix}"
                    shutil.copy2(source, target)
                    source = target
                e = selected[0].element
                self.mutate(lambda: e.__setitem__("source", source.relative_to(self.project.root).as_posix()))
            except OSError as exc:
                self.error(exc)

    def edit_selected_json(self):
        selected = self.scene.selectedItems()
        if len(selected) == 1:
            try:
                index = self.document()["elements"].index(selected[0].element)
                data = self.json_dialog(tr("Propiedades avanzadas"), selected[0].element)
                if data is not None:
                    self.mutate(lambda: self.document()["elements"].__setitem__(index, data), selected_ids=[data["id"]])
            except Exception as exc:
                self.error(exc)

    def editable(self):
        return True

    @property
    def dirty(self):
        return getattr(self, "_dirty", False)

    @dirty.setter
    def dirty(self, value):
        self._dirty = value
        if hasattr(self, "unsaved_label"):
            self.unsaved_label.setVisible(value)

    def show_title(self):
        """Window title and project name, with an asterisk while there are changes to save."""
        name = self.project.manifest["name"]
        self.setWindowTitle("abSCADA Studio · " + name + (" *" if self.dirty else ""))
        # Long names go on in the next line, also those without spaces.
        self.project_label.setText(re.sub(r"([_./-])", "\\1\u200b", name))
        self.project_label.setToolTip(name)

    def mark_saved(self):
        """The project equals the saved files: no asterisk, no question when closing."""
        self.history.mark_saved()
        self.dirty = False
        self.update_runtime_difference()
        self.show_title()

    def mark_dirty(self):
        self.dirty = True
        self.update_runtime_difference()
        self.show_title()

    def error(self, exc):
        self.log.appendPlainText(str(exc))
        QMessageBox.warning(self, tr("Revisar configuración"), str(exc))

    # --- changing the project ---------------------------------------------------------------------

    def change(self, callback, selected_ids=None):
        """Every edit goes through here: ``callback`` edits the live project; if the result is valid
        it becomes one undo step and the views it touches are refreshed. If not, the project goes
        back to how it was and the reason is raised."""
        self.settle_edits()
        selected = [item.element["id"] for item in self.scene.selectedItems()]
        if selected_ids is None:
            selected_ids = selected
        try:
            callback()
            changes = self.history.changes(self.project)
            self.check_project(changes)
        except Exception:
            self.restore_project(selected)
            raise
        if changes:
            self.record(changes)
        self.refresh_changed(changes.fields, selected_ids)

    def mutate(self, callback, selected_ids=None):
        """``change`` for commands: the reason of a refusal is shown. True if it was applied."""
        try:
            self.change(callback, selected_ids)
            return True
        except Exception as exc:
            self.error(exc)
            return False

    def record(self, changes):
        self.history.record(changes)
        self.index.invalidate(changes.fields)
        self.mark_dirty()
        self.update_history_actions()

    def restore_project(self, selected_ids=()):
        """Back to the last recorded state after an edit that was refused."""
        self.index.invalidate(self.history.restore(self.project))
        self.render_scene(selected_ids)

    # An edit made directly on the live project, piece by piece: dragging, arrow keys, typing code.
    # It is recorded as one step when it ends or when something else is about to happen.

    def close_live_edit(self):
        view = getattr(self, "view", None)
        if view is not None:
            view.finish_nudge()
        if hasattr(self, "automation_editor"):
            self.automation_editor.end_edit_group()

    # Called with the collections changed when the project was edited without going through any of
    # these methods: such an edit cannot be undone on its own and leaves views out of date. The
    # tests set it and fail; comparing the whole project at every step is not worth it in use.
    unrecorded_edit = None

    def settle_edits(self):
        """Every edit made until now is one or more steps of the history."""
        self.close_live_edit()
        if self.unrecorded_edit is not None:
            changes = self.history.changes(self.project)
            if changes:
                self.unrecorded_edit(sorted(changes.fields))

    def begin_interaction(self):
        self.settle_edits()
        self.interacting = True

    def end_interaction(self):
        self.interacting = False
        changes = self.history.changes(self.project)
        if changes:
            selected = [item.element["id"] for item in self.scene.selectedItems()]
            try:
                self.check_project(changes)
            except Exception as exc:
                self.restore_project(selected)
                self.error(exc)
                return
            self.record(changes)
        self.show_properties()

    def record_live_edit(self):
        """Record, without validating, what an editor writes in the project as it is typed (code)."""
        changes = self.history.changes(self.project)
        if changes:
            self.record(changes)

    def check_project(self, changes):
        """Validate after a change. A change inside the open screen and nowhere else checks
        that screen only; anything else checks the whole project (as saving does)."""
        if self.document_kind == "screens" and changes.only_inside("screens", self.document_name):
            self.project.validate_screen(self.document_name, self.index.tags())
        elif changes:
            self.project.validate()

    # What each Studio view shows, besides the drawing of the open document.
    VARIABLE_VIEWS = {"variables", "types", "connections", "historian"}
    CATALOG_VIEWS = {"variables", "types", "connections", "alarms", "historian", "scripts", "automation", "manifest"}
    SCENE_VIEWS = {"screens", "faceplates", "libraries", "manifest", "trends", "alarm_views"}
    NAVIGATION_VIEWS = {"screens", "faceplates", "manifest", "libraries"}

    def refresh_changed(self, changed, selected_ids=()):
        """Rebuild only the views whose data changed: moving an element redraws the canvas,
        not the variable list, the catalogs and the project tree."""
        if changed & self.VARIABLE_VIEWS:
            self.refresh_variables(types_changed="types" in changed)
        if changed & self.CATALOG_VIEWS:
            self.refresh_catalogs(changed)
        if changed & self.NAVIGATION_VIEWS and self.navigation_signature() != self.shown_navigation:
            self.populate_navigation()
        self.first_steps.refresh()
        if not changed or changed & self.SCENE_VIEWS:
            self.render_scene(selected_ids)
        else:
            self.show_properties()

    def navigation_signature(self):
        """Everything the project tree shows: names, folders, layouts, start screen, libraries."""
        from .history import pack
        from .screen_tree import is_layout
        project = self.project
        screens = [(name, document.get("folder", ""), is_layout(document)) for name, document in project.screens.items()]
        faceplates = [(name, {key: value for key, value in document.items() if key != "elements"})
                      for name, document in project.faceplates.items()]
        return pack([screens, faceplates, project.manifest, project.libraries])

    def edit_graphic_document(self):
        """Ordinary screen settings; JSON remains an explicit advanced option."""
        dialog = EditorDialog(self)
        dialog.setWindowTitle(tr("Ajustes de pantalla / plantilla"))
        dialog.resize(480, 400)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        dimensions = {}
        for key, title in (("width", tr("Ancho")), ("height", tr("Alto"))):
            field = QSpinBox()
            field.setRange(100, 10000)
            field.setValue(int(self.document()[key]))
            dimensions[key] = field
            form.addRow(title, field)
        layout.addLayout(form)
        parameters = None
        if self.document_kind == "faceplates":
            layout.addWidget(label(tr("PARÁMETROS DE LA PLANTILLA"), "sectionTitle"))
            parameters = QTableWidget(0, 2)
            parameters.setHorizontalHeaderLabels([tr("Nombre"), tr("Tipo")])
            parameters.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
            def add_parameter(name="", kind="float"):
                row = parameters.rowCount()
                parameters.insertRow(row)
                parameters.setItem(row, 0, QTableWidgetItem(name))
                combo = QComboBox()
                # Also data types (a whole Bomba) and arrays, typed as float[8] or Bomba[4].
                combo.setEditable(True)
                combo.addItems(["bool", "int", "float", "string"] + list(self.project.types))
                combo.setCurrentText(kind)
                combo.setToolTip(tr("Un tipo básico, un tipo de datos del proyecto o un array como float[8]"))
                parameters.setCellWidget(row, 1, combo)
            for name, kind in self.document().get("parameters", {}).items():
                add_parameter(name, kind)
            layout.addWidget(parameters)
            row = QHBoxLayout()
            row.addWidget(button(tr("+ Parámetro"), lambda: add_parameter()))
            row.addWidget(button(tr("Eliminar"), lambda: parameters.removeRow(parameters.currentRow())))
            layout.addLayout(row)
        advanced = button(tr("Documento JSON avanzado…"), lambda: (dialog.reject(), ProjectActions.edit_graphic_document(self)))
        layout.addWidget(advanced)
        self.dialog_buttons(dialog, layout)
        if dialog.exec() == EditorDialog.DialogCode.Accepted:
            data = copy.deepcopy(self.document())
            data.update({key: field.value() for key, field in dimensions.items()})
            if parameters is not None:
                definitions = [(parameters.item(i, 0).text().strip(), parameters.cellWidget(i, 1).currentText().strip()) for i in range(parameters.rowCount())]
                if len({name for name, kind in definitions}) != len(definitions) or any(not name for name, kind in definitions):
                    self.error(tr("Los parámetros deben tener nombres únicos y no vacíos"))
                    return
                data["parameters"] = dict(definitions)
            self.mutate(lambda: getattr(self.project, self.document_kind).__setitem__(self.document_name, data))

    def update_history_actions(self):
        self.undo_action.setEnabled(bool(self.history.past) or self.automation_editor.edit_group)
        self.redo_action.setEnabled(bool(self.history.future))

    def undo(self):
        self.step_history(self.history.undo)

    def redo(self):
        self.step_history(self.history.redo)

    def step_history(self, step):
        """What is being typed or moved is an edit too: it is finished first, so undoing takes it back."""
        if not self.drafts.resolve():
            return
        self.settle_edits()
        selected = [item.element["id"] for item in self.scene.selectedItems()]
        changes = step(self.project)
        if not changes:
            return
        self.index.invalidate(changes.fields)
        if self.document_name not in getattr(self.project, self.document_kind):
            self.document_kind, self.document_name = "screens", self.project.manifest["startup_screen"]
        self.mark_dirty()
        if self.history.is_saved:
            self.mark_saved()
        self.refresh_changed(changes.fields, selected)
        self.update_history_actions()

    def add_element(self, kind="text", position=None):
        if kind not in TOOL_NAMES:
            return
        if kind in PATH_KINDS and position is None:
            self.view.set_drawing_tool(kind)
            return
        self.view.set_drawing_tool(None)
        document = self.document()
        self._insertion_counter += 1
        offset = (self._insertion_counter % 5) * 20
        position = position or QPointF(document["width"]/2 - 90 + offset, document["height"]/2 - 30 + offset)
        e = dict(id=kind + "_" + uuid.uuid4().hex[:6], kind=kind, x=round(position.x()), y=round(position.y()), w=180, h=48, text=TOOL_NAMES[kind])
        if kind in PATH_KINDS:
            points = [[position.x(),position.y()],[position.x()+180,position.y()]]
            if kind != "line":
                points += [[position.x()+180,position.y()+100]]
            self.insert_path(kind,points); return
        if kind in SHAPE_KINDS:
            e.update(w=180,h=100,color="#e9eef3",stroke_color="#334155",stroke_width=2,filled=True)
        if kind == 'screen_container':
            from .screen_layouts import containers
            candidates = [name for name, doc in self.project.screens.items()
                          if name != self.document_name and not containers(doc)]
            if self.document_kind == 'faceplates':
                self.error(tr('Los contenedores se colocan en pantallas, no en objetos de librería'))
                return
            # The zone may stay empty: the layout is designed first, the content is chosen later.
            e.update(screen=candidates[0] if candidates else '', w=600, h=400)
        if kind == "text_list":
            e.update(texts=[], default_text="—", w=220)
        if kind == "lamp":
            e.update(w=48, h=48)
        if kind == "bar":
            e.update(w=80, h=180, min=0, max=100)
        if kind == "gauge":
            e.update(w=200, h=200, min=0, max=100, unit="", decimals=1, gauge_style="dial", text="")
        if kind == "image":
            e.update(w=200, h=140)
        if kind in {"trend", "alarm_view"}:
            if self.document_kind == "faceplates":
                self.error(tr("Los visores deben colocarse en una pantalla"))
                return
            from .screen_tree import new_view_id
            e.update(view=new_view_id(self.project, kind, e["id"]), w=720, h=420)
        if kind == "faceplate":
            from .library_browser import LibraryPicker
            picker = LibraryPicker(self, self.project)
            if picker.exec() != EditorDialog.DialogCode.Accepted or not picker.selected():
                return
            self.insert_library_object(picker.selected(), position)
            return
        def insert():
            if kind == "trend":
                self.project.trends[e["view"]] = dict(title=tr("Gráfica"), window_seconds=600,
                    axes=[dict(id="y", title=tr("Valor"), side="left", auto=True, min=0, max=100, visible=True)], curves=[])
            elif kind == "alarm_view":
                self.project.alarm_views[e["view"]] = dict(title=tr("Alarmas"), categories=[], min_priority=1, mode="pending", allow_ack=True)
            self.document()["elements"].append(e)
        if self.mutate(insert, selected_ids=[e["id"]]):
            self.statusBar().showMessage(tr("{palette_kind} añadido", palette_kind=TOOL_NAMES[kind]), 3000)

    def insert_library_object(self, name, position=None):
        """Add an instance of a library object; its parameters are linked to variables right away."""
        if self.document_kind == "faceplates" and name == self.document_name:
            self.error(tr("Un objeto de librería no puede contenerse a sí mismo"))
            return False
        template = self.project.faceplates[name]
        # The object is placed first; its variables are assigned afterwards in the properties panel.
        bindings = {parameter: "" for parameter in template.get("parameters", {})}
        document = self.document()
        width, height = template["width"], template["height"]
        if position is None:
            self._insertion_counter += 1
            offset = (self._insertion_counter % 5) * 20
            position = QPointF(document["width"] / 2 - width / 2 + offset, document["height"] / 2 - height / 2 + offset)
        else:
            position = QPointF(position.x() - width / 2, position.y() - height / 2)  # dropped by its centre
        base = name.split("__", 1)[-1]
        e = dict(id=f"{base}_{uuid.uuid4().hex[:6]}", kind="faceplate", x=round(position.x()), y=round(position.y()),
                 w=width, h=height, template=name, bindings=bindings)
        if self.mutate(lambda: self.document()["elements"].append(e), selected_ids=[e["id"]]):
            from .system_library import is_system, title
            self.statusBar().showMessage(tr("{title_name_if_is_sys} añadido", title_name_if_is_sys=title(name) if is_system(name) else name), 3000)
            return True
        return False

    def configure_viewer(self):
        selected = self.scene.selectedItems()
        if len(selected) != 1:
            return
        element = selected[0].element
        if element["kind"] == "trend":
            self.operational_editor.edit_trend(element["view"])
        elif element["kind"] == "alarm_view":
            self.operational_editor.edit_alarm_view(element["view"])

    def delete_element(self):
        ids = {i.element["id"] for i in self.scene.selectedItems()}
        if ids:
            from .screen_tree import release_viewers
            def delete():
                elements = self.document()["elements"]
                release_viewers(self.project, [e for e in elements if e["id"] in ids])
                self.document()["elements"] = [e for e in elements if e["id"] not in ids]
            self.mutate(delete, selected_ids=[])

    def duplicate_element(self):
        elements = []
        groups={}
        for item in self.scene.selectedItems():
            e = copy.deepcopy(item.element)
            e.update(id=e["kind"]+"_"+uuid.uuid4().hex[:6], x=e["x"]+20, y=e["y"]+20)
            if e.get('group'):e['group']=groups.setdefault(e['group'],'grupo_'+uuid.uuid4().hex[:6])
            elements.append(e)
        if elements:
            from .screen_tree import clone_viewers
            def add():
                clone_viewers(self.project, elements)
                self.document()["elements"].extend(elements)
            self.mutate(add, selected_ids=[e["id"] for e in elements])

    def refresh_variables(self, types_changed=True):
        """Bring the variable list up to date with the project and the filter."""
        variables, position = self.project.variables, self.pending_variable_index
        if position is not None and position >= len(variables):
            position = self.pending_variable_index = None
        query = self.filter.text()
        shown = self.table.refresh(query, variables[position]["name"] if position is not None else None,
                                   self.pending_variable_folder, types_changed)
        self.filter_notice.setVisible(bool(query))
        if query:
            self.filter_notice.setText(tr("Filtro «{text}»: se muestran {shown} de {total} variables · <a href='clear'>Quitar el filtro</a>",
                                          text=query, shown=shown, total=len(variables)))
        self.show_row_widgets()

    def show_row_widgets(self, *args):
        """Type list, link button and recording list, only on the current row: thousands of
        widgets made the list slow. They are rebuilt when what they show changes."""
        table = self.table
        if table.refreshing:
            return
        index = table.currentIndex().siblingAtColumn(0)
        node = table.source.node(index) if index.isValid() else None
        if node is None or node.kind is None:
            spec = None
        else:
            declared = node.key in self.index.variables()
            leaf = node.kind in PRIMITIVES
            spec = (node.key, node.kind, tuple(self.project.types) if declared else None, leaf,
                    tuple((file["id"], file["name"]) for file in recording.files(self.project)) if leaf else (),
                    self.index.recordings().get(node.key, ""))
            if not declared and not leaf:
                spec = None
        if spec == self.row_spec and (spec is None or table.widgets_at == index):
            return
        self.row_spec = spec
        self.type_draft.reload(spec and spec[0], lambda: self.build_row_widgets(index, spec))

    def build_row_widgets(self, index, spec):
        self.type_draft.forget("type")
        if spec is None:
            self.table.clear_row_widgets()
            return
        name, kind, types, leaf, files, assigned = spec
        widgets = {}
        if types is not None:
            widgets[KIND] = combo = self.variable_type_combo(kind)
            self.type_draft.watch("type", combo)
        if leaf:
            widgets[LINK] = button(tr("Enlace…"), lambda: self.tag_form(name))
            widgets[RECORDING] = record = QComboBox()
            record.addItem(tr("Ninguno"), "")
            for identifier, title in files:
                record.addItem(title, identifier)
            record.setCurrentIndex(max(0, record.findData(assigned)))
            record.currentIndexChanged.connect(lambda _: self.mutate(lambda: recording.assign(self.project, name, record.currentData())))
        else:
            row = QPersistentModelIndex(index)
            widgets[LINK] = button(tr("Campos"), lambda: self.table.setExpanded(QModelIndex(row), not self.table.isExpanded(QModelIndex(row))))
        self.table.set_row_widgets(index, widgets)

    def filter_variables_later(self, *args):
        """Typing in the filter of a long list rebuilds it once the user pauses, not at every key."""
        if len(self.project.variables) < 300:
            self.refresh_variables(types_changed=False)
            return
        timer = getattr(self, "_filter_timer", None)
        if timer is None:
            timer = self._filter_timer = QTimer(self)
            timer.setSingleShot(True); timer.setInterval(250)
            timer.timeout.connect(lambda: self.refresh_variables(types_changed=False))
        timer.start()

    def fill_table(self, table, rows):
        table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for j, value in enumerate(row):
                item = QTableWidgetItem(str(value))
                item.setToolTip(str(value))
                table.setItem(i, j, item)

    def refresh_catalogs(self, changed=None):
        """The lists of the other sections; only those that show something of ``changed``."""
        def touched(*names):
            return changed is None or bool(changed & set(names))
        if touched("variables", "types"):
            self.forcing_page.refresh()
        if touched("scripts", "automation"):
            self.automation_editor.refresh()
        if touched("alarms", "historian", "manifest"):
            self.operational_editor.refresh()
        if touched("types"):
            self.fill_table(self.types_table, [[name, len(fields), " · ".join(f"{k}: {v}" for k, v in fields.items())] for name, fields in self.project.types.items()])
        if touched("connections"):
            self.fill_table(self.connections_table, [[c["id"], definition(c["protocol"]).label, c.get("host", ""), f"{c.get('poll_ms', 250)} ms", "", " · ".join(f"{f.label}: {c.get(f.key, f.default)}" for f in definition(c["protocol"]).connection_fields if f.key != "host")] for c in self.project.connections])
        if touched("connections", "variables", "types"):
            self.connection_plan.refresh()

    def update_connection_status(self):
        if self.active_section!='connections':return
        live=self.runtime_window
        statuses=live.runtime.status() if live else {}
        for row,c in enumerate(self.project.connections):
            if not live:text=tr('Detenido')
            else:
                source=next((r for r in live.project.connections if r['id']==c['id']),None)
                text=statuses.get(c['id'],tr('No incluida en esta ejecución'))
                cycle=live.runtime.cycle_text(c['id'])
                if cycle:text+=' · '+cycle
                if source is not None and source!=c:text=tr('Configuración distinta · ')+text
            self.connections_table.setItem(row,LIVE,QTableWidgetItem(text))

    def edit_variable_form(self, *args):
        name = self.table.current_key()
        if not name or name == NEW_ROW or name.startswith(FOLDER_ROW):
            return
        if self.index.tag(name) is not None:
            self.tag_form(name)
        else:
            from .structures import root as root_of
            self.variable_form(self.index.variables()[root_of(name)])

    def dialog_buttons(self, dialog, layout):
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr("Aceptar"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Cancelar"))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

    def edit_catalog_json(self, key):
        try:
            data = self.json_dialog(tr("Definiciones avanzadas"), getattr(self.project, key))
            if data is not None:
                self.mutate(lambda: setattr(self.project, key, data))
        except Exception as exc:
            self.error(exc)

    def edit_catalog(self, key, new):
        table = getattr(self, key + "_table")
        item = table.item(table.currentRow(), 0)
        if new or item:
            (self.connection_form if key == "connections" else self.type_form)(None if new else item.text())

    def catalog_menu(self, key, table, position, row):
        menu = QMenu(self)
        if row >= 0:
            table.selectRow(row)
            menu.addAction(tr("Editar…"), lambda: self.edit_catalog(key, False))
            if key == "types":
                menu.addAction(tr("Renombrar…"), self.rename_type_dialog)
            menu.addSeparator()
        menu.addAction(tr("Nuevo tipo") if key == "types" else tr("Nueva conexión"),
                       self.new_type_field.setFocus if key == "types" else lambda: self.edit_catalog(key, True))
        if row >= 0:
            menu.addSeparator()
            menu.addAction(tr("Eliminar"), lambda: self.delete_catalog(key))
        menu.exec(position)

    def rename_type_dialog(self):
        from .variable_references import rename_type, type_usages
        item = self.types_table.item(self.types_table.currentRow(), 0)
        if item is None:
            return
        old = item.text()
        users = type_usages(self.project, old)
        prompt = tr("Nuevo nombre del tipo «{name}».", name=old)
        if users:
            prompt += "\n" + tr("Cambia también en: {places}", places=", ".join(users[:8]) + (" …" if len(users) > 8 else ""))
        new = self.ask_text(tr("Renombrar tipo de datos"), prompt, old)
        if new and new != old:
            self.mutate(lambda: rename_type(self.project, old, new))

    def create_type(self, name):
        from .structures import valid_name
        if not valid_name(name) or name in PRIMITIVES or name in self.project.types:
            raise ValueError(tr("El nombre del tipo y sus campos deben ser únicos y no vacíos"))
        # A type needs at least one field: it starts with a «valor» that is edited right after.
        self.change(lambda: self.project.types.__setitem__(name, {"valor": "float"}))

    def delete_catalog(self, key):
        table = getattr(self, key + "_table")
        item = table.item(table.currentRow(), 0)
        if item:
            name = item.text()
            if key == "types":
                from .faceplate_libraries import type_owner
                if type_owner(self.project, name):
                    self.error(tr("{name} pertenece a una librería vinculada y es de solo lectura", name=name))
                    return
                self.mutate(lambda: self.project.types.pop(name))
            else:
                self.mutate(lambda: self.project.connections.__setitem__(slice(None), [c for c in self.project.connections if c["id"] != name]))

    def connection_form(self, name):
        previous = next((copy.deepcopy(c) for c in self.project.connections if c["id"] == name), dict(id="", protocol="s7", poll_ms=250))
        dialog = EditorDialog(self)
        dialog.setWindowTitle(tr("Conexión de adquisición"))
        dialog.resize(440, 420)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        identifier = QLineEdit(previous["id"])
        identifier.setReadOnly(name is not None)
        protocol = QComboBox()
        for key, factory in REGISTRY.items():
            protocol.addItem(factory.definition.label, key)
        protocol.setCurrentIndex(max(0, protocol.findData(previous["protocol"])))
        cycle = QSpinBox()
        cycle.setObjectName("connectionCycle")
        cycle.setRange(50, 60000)
        cycle.setValue(previous.get("poll_ms", 250))
        for title, widget in ((tr("Nombre"), identifier), (tr("Protocolo"), protocol), (tr("Ciclo (ms)"), cycle)):
            form.addRow(title, widget)
        layout.addLayout(form)
        drafts = {previous["protocol"]: previous}
        active = None
        fields = None
        def state():
            nonlocal active, fields
            if fields:
                drafts[active] = fields.values()
                layout.removeWidget(fields)
                fields.setParent(None)
                fields.deleteLater()
            active = protocol.currentData()
            fields = ProtocolForm(definition(active).connection_fields, drafts.get(active, {}))
            layout.insertWidget(1, fields)
            secured.setVisible(any(f.key == "username" for f in definition(active).connection_fields))
        from .security_editor import set_connection_password, certificates_dialog
        secured = QWidget(); secured_row = QHBoxLayout(secured); secured_row.setContentsMargins(0, 0, 0, 0)
        for title, callback in ((tr("Contraseña…"), lambda: set_connection_password(dialog, self.project.root, identifier.text().strip())),
                                (tr("Certificados…"), lambda: certificates_dialog(self))):
            secured_button = QPushButton(title); secured_button.clicked.connect(callback); secured_row.addWidget(secured_button)
        secured_row.addStretch()
        layout.addWidget(secured)
        protocol.currentIndexChanged.connect(state)
        state()
        def current_data():
            return dict(id=identifier.text().strip(), protocol=protocol.currentData(), poll_ms=cycle.value(), **fields.values())
        def validate():
            from .value_editor import FieldError
            if not identifier.text().strip() or (name is None and any(c['id']==identifier.text().strip() for c in self.project.connections)):
                raise FieldError(tr('El nombre de la conexión debe ser único y no vacío'), identifier)
            candidate=copy.deepcopy(self.project)
            if name is None: candidate.connections.append(current_data())
            else: candidate.connections[next(i for i,c in enumerate(candidate.connections) if c['id']==name)]=current_data()
            candidate.validate()
        dialog.validator=validate
        from .connection_diagnostics import add_diagnostic
        add_diagnostic(dialog,layout,lambda:(current_data(),None,None,False),self)
        self.dialog_buttons(dialog, layout)
        if dialog.exec() == EditorDialog.DialogCode.Accepted:
            data = dict(id=identifier.text().strip(), protocol=protocol.currentData(),
                        poll_ms=cycle.value(), **fields.values())
            if name is None:
                self.mutate(lambda: self.project.connections.append(data))
            else:
                index = next(i for i, c in enumerate(self.project.connections) if c["id"] == name)
                self.mutate(lambda: self.project.connections.__setitem__(index, data))

    def type_form(self, name):
        from .faceplate_libraries import type_owner
        if name and type_owner(self.project, name):
            self.error(tr("{name} pertenece a una librería vinculada y es de solo lectura", name=name))
            return
        dialog = EditorDialog(self)
        dialog.setWindowTitle(tr("Estructura de datos"))
        dialog.resize(540, 480)
        layout = QVBoxLayout(dialog)
        identifier = QLineEdit(name or "")
        identifier.setPlaceholderText(tr("Nombre del tipo, por ejemplo Motor"))
        identifier.setToolTip(tr("Cambiar el nombre renombra el tipo en las variables, en otros tipos y en los parámetros de los objetos"))
        layout.addWidget(identifier)
        fields = QTableWidget(0, 2)
        fields.setHorizontalHeaderLabels([tr("Campo"), tr("Tipo")])
        fields.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        def add_field(field="", kind="float"):
            row = fields.rowCount()
            fields.insertRow(row)
            item = QTableWidgetItem(field)
            item.setData(Qt.ItemDataRole.UserRole, field)   # the name it had: a change is a rename
            fields.setItem(row, 0, item)
            combo = QComboBox()
            combo.setEditable(True)
            combo.addItems(["bool", "int", "float", "string"] + [n for n in self.project.types if n != name])
            combo.setCurrentText(kind)
            combo.setToolTip(tr("Un tipo básico, otro tipo de datos o un array: float[8], Motor[4]"))
            fields.setCellWidget(row, 1, combo)
        for field, kind in self.project.types.get(name, {}).items():
            add_field(field, kind)
        layout.addWidget(fields)
        row = QHBoxLayout()
        row.addWidget(button(tr("+ Campo"), lambda: add_field()))
        row.addWidget(button(tr("Eliminar campo"), lambda: fields.removeRow(fields.currentRow())))
        layout.addLayout(row)
        def renamed():
            """Fields whose name changed in the table: renamed everywhere instead of dropped and added."""
            pairs = [(fields.item(i, 0).data(Qt.ItemDataRole.UserRole), fields.item(i, 0).text().strip()) for i in range(fields.rowCount())]
            return [(old, new) for old, new in pairs if name and old and new and old != new]
        def apply(project, definitions):
            from .variable_references import rename_field, rename_type
            for old, new in renamed():
                rename_field(project, name, old, new)
            new_name = identifier.text().strip()
            if name and new_name != name:
                rename_type(project, name, new_name)
            project.types[new_name] = dict(definitions)
        def validate():
            definitions=[(fields.item(i,0).text().strip(),fields.cellWidget(i,1).currentText().strip()) for i in range(fields.rowCount())]
            from .value_editor import FieldError
            if len({field for field,kind in definitions}) != len(definitions) or not identifier.text().strip() or (identifier.text().strip() != name and identifier.text().strip() in self.project.types):
                raise FieldError(tr('El nombre del tipo y sus campos deben ser únicos y no vacíos'),identifier)
            candidate=copy.deepcopy(self.project); apply(candidate, definitions); candidate.validate()
        dialog.validator=validate
        self.dialog_buttons(dialog, layout)
        if dialog.exec() == EditorDialog.DialogCode.Accepted:
            definitions = [(fields.item(i, 0).text().strip(), fields.cellWidget(i, 1).currentText().strip()) for i in range(fields.rowCount())]
            new_name = identifier.text().strip()
            if len({field for field, kind in definitions}) != len(definitions) or (new_name != name and new_name in self.project.types):
                self.error(tr("El nombre del tipo y sus campos deben ser únicos"))
                return
            self.mutate(lambda: apply(self.project, definitions))

    def start_runtime(self):
        if self.runtime_window:
            self.runtime_window.showNormal()
            self.runtime_window.raise_()
            self.runtime_window.activateWindow()
            return
        if not self.drafts.resolve():
            return
        self.close_live_edit()
        runtime = None
        try:
            screen = self.document_name if self.document_kind == "screens" else self.project.manifest["startup_screen"]
            runtime = RuntimeWindow(self.project, screen)
            runtime.closed.connect(self.runtime_closed)
            runtime.diagnostic.connect(self.log.appendPlainText)
            runtime.start()
            self.runtime_window = runtime
            self.first_steps.runtime_opened()
            self.update_runtime_difference()
            runtime.show_operation()
            self.run_button.setText(tr("Mostrar runtime"))
            self.stop_button.show()
            self.log.appendPlainText(tr("Runtime iniciado"))
        except Exception as exc:
            if runtime is not None:
                runtime.close()
            self.show_problem(exc)

    def runtime_closed(self):
        self.runtime_window = None
        self.update_runtime_difference()
        self.run_button.setText(tr("▶  Abrir runtime"))
        self.stop_button.hide()
        self.log.appendPlainText(tr("Runtime detenido"))

    def stop_runtime(self):
        return self.runtime_window.close() if self.runtime_window else True

    def refresh(self):
        if self.runtime_window:
            self.runtime_window.refresh()

    def closeEvent(self, event):
        if self.maybe_save() and self.stop_runtime():
            self.drafts.discard()       # hiding the window would confirm what the user chose to leave
            self.wait_for_version()
            settings=QSettings('abSCADA','Studio');settings.setValue('graphicsSplitter',self.graphics_splitter.saveState());settings.setValue('resourcesPanel',self.resources_action.isChecked());settings.setValue('inspectorPanel',self.inspector_action.isChecked())
            event.accept()
        else:
            event.ignore()
