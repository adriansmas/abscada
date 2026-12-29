"""Engineering workspace. Live operation belongs to RuntimeWindow."""
from __future__ import annotations
import copy
import uuid
from PySide6.QtCore import Qt, QModelIndex, QPersistentModelIndex, QSize, QMimeData, QPointF, QSettings, QTimer
from PySide6.QtGui import QAction, QDrag
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QSplitter,
    QListWidget, QListWidgetItem, QStackedWidget,
    QLineEdit, QTableWidget, QTableWidgetItem, QPushButton, QLabel, QComboBox,
    QPlainTextEdit, QFormLayout, QSpinBox,
    QDialogButtonBox, QCheckBox,
    QHeaderView, QMessageBox, QTabWidget, QMenu, QToolButton,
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
from .flexible_bar import FlexibleBar
from .column_widths import ColumnWidths
from .theme import STYLE, STUDIO_STYLE, breakable, prepare_application, search_field
from .runtime_window import RuntimeWindow
from .engineering import OperationalEngineering
from .drawing import PATH_KINDS, SHAPE_KINDS
from .inspector import Inspector
from .drawing_actions import DrawingActions
from .dialogs import EditorDialog
from .i18n import tr
from .project_languages import default_language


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
        self.setMinimumHeight(70)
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
        self.setFont(prepare_application())
        self.setStyleSheet(STYLE + STUDIO_STYLE)
        self.resize(1440, 860)
        # A laptop of 1366 × 768 with the texts at 150 % has 911 × 512, less the bars of the system.
        self.setMinimumSize(860, 420)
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
        top.setContentsMargins(0, 0, 0, 0)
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
        self.runtime_changed=label(tr('Cambios posteriores al arranque'),'muted');self.runtime_changed.setToolTip(self.runtime_changed.text());self.runtime_changed.hide();top.addWidget(self.runtime_changed)
        self.restart_button=button(tr('Reiniciar con cambios'),self.restart_runtime);self.restart_button.hide();top.addWidget(self.restart_button)
        self.stop_button = button(tr("Detener runtime"), self.stop_runtime)
        self.stop_button.hide()
        top.addWidget(self.stop_button)
        self.run_button = button(tr("▶  Abrir runtime"), self.start_runtime, True)
        top.addWidget(self.run_button)
        self.header = FlexibleBar(top)
        self.header.shorten(self.mode_label)
        self.header.shorten(self.unsaved_label, tr("● Guardar"))
        self.header.shorten(self.draft_label, tr("✎ Texto sin confirmar"))
        self.header.shorten(self.runtime_changed, tr("Con cambios"))
        main.addWidget(self.header)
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

    def refused(self, exc):
        """A change was refused. If what stops it is in a screen or an object, the user can go there."""
        from .problem_places import place_of
        place = place_of(self, exc) if "/" in getattr(exc, "document", "") else None
        if place is None:
            self.error(exc)
            return
        title, go = place
        self.log.appendPlainText(str(exc))
        box = QMessageBox(QMessageBox.Icon.Warning, tr("Revisar configuración"), str(exc), QMessageBox.StandardButton.Close, self)
        box.button(QMessageBox.StandardButton.Close).setText(tr("Cerrar"))
        there = box.addButton(tr("Ir a {place}", place=title), QMessageBox.ButtonRole.AcceptRole)
        box.exec()
        if box.clickedButton() is there:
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
        self.inspector.setVisible(self.inspector_action.isChecked())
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
        self.canvas_buttons = []       # also in the «Edición» menu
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
                self.canvas_buttons.append(button(title, callback)); tools.addWidget(self.canvas_buttons[-1])
        self.snap_action = QCheckBox(tr("Ajustar a cuadrícula"))
        self.snap_action.setChecked(True); self.snap_action.setToolTip(tr("Ajustar a cuadrícula"))
        tools.addWidget(self.snap_action)
        self.zoom_field = QComboBox(); self.zoom_field.setMinimumWidth(126); self.zoom_field.addItems([tr("Encajar"),"50%","75%","100%","150%","200%"])
        def zoom():
            if self.zoom_field.currentIndex()==0:
                self.view.fit_canvas()
            else:
                factor = int(self.zoom_field.currentText().rstrip("%"))/100
                self.view.auto_fit=False; self.view.resetTransform(); self.view.scale(factor,factor)
        self.zoom_field.activated.connect(zoom); tools.addWidget(self.zoom_field)
        self.canvas_bar = bar = FlexibleBar(tools); bar.setObjectName("canvasBar")
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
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
        self.tool_search=search_field(tr('Buscar herramienta…'))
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
        self.view.setMinimumHeight(100)
        center_layout.addWidget(self.view, 1)
        splitter.addWidget(center)
        self.inspector = Inspector(self)
        splitter.addWidget(self.inspector)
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

    def build_variables(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        tools = QHBoxLayout(); tools.setContentsMargins(0, 0, 0, 0)
        create = button(tr("+ Nueva variable"), self.add_variable, True); create.setToolTip(create.text())
        load = button(tr("Importar tabla…"), self.guarded(self.import_variables)); load.setToolTip(load.text())
        tools.addWidget(create)
        tools.addWidget(button(tr("Editar…"), self.edit_variable_form))
        tools.addWidget(button(tr("Duplicar…"), self.duplicate_variable))
        tools.addWidget(load)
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
        self.filter = search_field(tr("Filtrar la lista…"))
        self.filter.setObjectName("searchField")
        self.filter.setToolTip(tr("Muestra solo las variables cuyo nombre, tipo, conexión o dirección contienen este texto"))
        self.filter.setMinimumWidth(130); self.filter.setMaximumWidth(300)
        self.filter.textChanged.connect(self.filter_variables_later)
        tools.addWidget(self.filter, 1000)     # up to its maximum, before the gap
        bar = FlexibleBar(tools)
        bar.shorten(load, tr("Importar…"))
        bar.shorten(create, tr("+ Nueva"))
        layout.addWidget(bar)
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

    def make_table(self, name, columns, main):
        """``columns``: (key, title); ``main``, the one with most room."""
        table = QTableWidget(0, len(columns))
        table.setHorizontalHeaderLabels([title for key, title in columns])
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        table.setAlternatingRowColors(True)
        # The row number is the position in the project file; the header shows it.
        table.verticalHeader().setDefaultSectionSize(42)
        table.verticalHeader().setMinimumWidth(34)
        table.widths = ColumnWidths(table, name, [key for key, title in columns], main)
        return table

    def build_catalogs(self):
        for key, title, main, columns in (
                ("types", tr("+ Nuevo tipo"), "definition", [("name", tr("Tipo")), ("fields", tr("Campos")), ("definition", tr("Definición"))]),
                ("connections", tr("+ Nueva conexión"), "settings", [
                    ("name", tr("Nombre")), ("protocol", tr("Protocolo")), ("host", tr("Equipo")), ("cycle", tr("Ciclo")),
                    ("requests", tr("Peticiones por ciclo")), ("settings", tr("Configuración")), ("live", tr("Runtime activo"))])):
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
            table = self.make_table(key, columns, main)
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
        self.document_label.setText(tr("{name}  ▶ inicio", name=self.document_name) if startup else self.document_name)
        self.document_label.setToolTip(tr("▶ Pantalla de inicio del runtime") if startup else "")
        if self.view.auto_fit:
            self.view.fit_canvas()
        self.show_properties()

    def show_properties(self):
        if hasattr(self, "inspector"):
            self.sync_layer_selection()
            self.inspector.refresh()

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
        self.project_label.setText(breakable(name))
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
            self.project.validate(self.index.checked, changes.packed.get("variables"))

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
            if "alarms" in changed:
                self.scene.update()        # the bands of the gauges follow the thresholds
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
        same_row, before = table.widgets_at == index, self.row_spec
        if spec == before and (spec is None or same_row):
            return
        self.row_spec = spec
        if spec and before and same_row and [spec[i] for i in (0, 2, 3, 4)] == [before[i] for i in (0, 2, 3, 4)]:
            self.type_draft.reload(spec[0], self.fill_row_widgets)      # the same widgets with other values
        else:
            self.type_draft.reload(spec and spec[0], lambda: self.build_row_widgets(index, spec))

    def build_row_widgets(self, index, spec):
        self.type_draft.forget("type")
        if spec is None:
            self.table.clear_row_widgets()
            return
        name, kind, types, leaf, files, assigned = spec
        widgets = {}
        if types is not None:
            widgets[KIND] = self.variable_type_combo(kind)
            self.type_draft.watch("type", widgets[KIND])
        if leaf:
            widgets[LINK] = button(tr("Enlace…"), lambda: self.tag_form(name))
            widgets[RECORDING] = record = QComboBox()
            record.addItem(tr("Ninguno"), "")
            for identifier, title in files:
                record.addItem(title, identifier)
            record.currentIndexChanged.connect(lambda _: self.mutate(lambda: recording.assign(self.project, name, record.currentData())))
        else:
            row = QPersistentModelIndex(index)
            widgets[LINK] = button(tr("Campos"), lambda: self.table.setExpanded(QModelIndex(row), not self.table.isExpanded(QModelIndex(row))))
        self.row_widgets = widgets
        self.fill_row_widgets()
        self.table.set_row_widgets(index, widgets)

    def fill_row_widgets(self):
        name, kind, types, leaf, files, assigned = self.row_spec
        if KIND in self.row_widgets:
            self.row_widgets[KIND].setCurrentText(kind)
        if RECORDING in self.row_widgets:
            record = self.row_widgets[RECORDING]
            record.blockSignals(True)
            record.setCurrentIndex(max(0, record.findData(assigned)))
            record.blockSignals(False)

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
        table.widths.measure()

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
