"""«Ajustes del proyecto»: general data, size of new screens and the operation windows.

manifest["screen_defaults"] = {"width": 1920, "height": 1080} is the canvas size proposed for new
screens; it is usually the resolution of the operator's monitor.
"""
import copy

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QListWidget, QListWidgetItem, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from .dialogs import EditorDialog
from .geometry import minimum_size
from .i18n import tr

DEFAULT_SIZE = (1280, 720)


def screen_size(project):
    defaults = project.manifest.get("screen_defaults", {})
    return defaults.get("width", DEFAULT_SIZE[0]), defaults.get("height", DEFAULT_SIZE[1])


def validate_settings(project):
    defaults = project.manifest.get("screen_defaults", {})
    if not isinstance(defaults, dict) or set(defaults) - {"width", "height"}:
        raise ValueError(tr("screen_defaults admite width y height"))
    for value in defaults.values():
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10000:
            raise ValueError(tr("El tamaño de las pantallas nuevas debe estar entre 1 y 10000 px"))


def scale_screens(project, width, height, names):
    """Resize screens to a new canvas size, scaling the position and size of their elements."""
    for name in names:
        document = project.screens[name]
        fx, fy = width / document["width"], height / document["height"]
        document.update(width=width, height=height)
        for element in document["elements"]:
            least = minimum_size(element["kind"])      # the points of a path are fractions of its box
            element.update(x=round(element["x"] * fx, 1), y=round(element["y"] * fy, 1),
                           w=max(least[0], round(element["w"] * fx, 1)), h=max(least[1], round(element["h"] * fy, 1)))


def edit_project_settings(studio):
    from .display_editor import DisplayPanel, apply_display
    project = studio.project
    dialog = EditorDialog(studio); dialog.setWindowTitle(tr("Ajustes del proyecto")); dialog.resize(780, 560)
    layout = QVBoxLayout(dialog)
    tabs = QTabWidget(); layout.addWidget(tabs)

    general = QWidget(); body = QVBoxLayout(general)
    identity = QGroupBox(tr("Proyecto")); form = QFormLayout(identity)
    name = QLineEdit(project.manifest["name"]); name.setObjectName("projectName")
    startup = QComboBox(); startup.setObjectName("startupScreen"); startup.addItems(list(project.screens))
    startup.setCurrentText(project.manifest["startup_screen"])
    form.addRow(tr("Nombre"), name)
    form.addRow(tr("Pantalla de inicio"), startup)
    from .project_languages import languages, default_language
    from .project_languages import KNOWN, language_name, set_languages
    chosen = QListWidget(); chosen.setObjectName("projectLanguages"); chosen.setMaximumHeight(130)
    def add_language_row(code, checked):
        row = QListWidgetItem(f"{language_name(code)}  ({code})")
        row.setData(Qt.ItemDataRole.UserRole, code)
        row.setFlags(row.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        row.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        chosen.addItem(row)
    for code in languages(project):
        add_language_row(code, True)
    for code in KNOWN:
        if code not in languages(project):
            add_language_row(code, False)
    other = QLineEdit(); other.setPlaceholderText(tr("Otro idioma: código ISO y Intro"))
    def add_other():
        code = other.text().strip().lower()
        if code and not any(chosen.item(i).data(Qt.ItemDataRole.UserRole) == code for i in range(chosen.count())):
            add_language_row(code, True)
        other.clear()
    other.returnPressed.connect(add_other)
    def checked_codes():
        return [chosen.item(i).data(Qt.ItemDataRole.UserRole) for i in range(chosen.count())
                if chosen.item(i).checkState() == Qt.CheckState.Checked]
    default = QComboBox(); default.setObjectName("defaultLanguage")
    def refill_default():
        keep = default.currentData() or default_language(project)
        default.clear()
        for code in checked_codes():
            default.addItem(f"{language_name(code)}  ({code})", code)
        default.setCurrentIndex(max(0, default.findData(keep)))
    chosen.itemChanged.connect(refill_default); refill_default()
    initial = QComboBox()
    for key, title in [('project', tr('Proyecto')), ('station', tr('Puesto')), ('user', tr('Usuario'))]:
        initial.addItem(title, key)
    initial.setCurrentIndex(max(0, initial.findData(project.manifest.get('initial_language', 'project'))))
    form.addRow(tr('Idiomas del proyecto'), chosen)
    form.addRow("", other)
    form.addRow(tr('Idioma por defecto'), default)
    form.addRow(tr('Idioma inicial'), initial)
    body.addWidget(identity)

    size = QGroupBox(tr("Tamaño de las pantallas")); form = QFormLayout(size)
    width, height = QSpinBox(), QSpinBox()
    for field, value in zip((width, height), screen_size(project)):
        field.setRange(1, 10000); field.setValue(value)
    width.setObjectName("screenWidth"); height.setObjectName("screenHeight")
    width.setFixedWidth(100); height.setFixedWidth(100)
    row = QHBoxLayout(); row.addWidget(width); row.addWidget(QLabel("×")); row.addWidget(height)
    monitor = QPushButton(tr("Usar la resolución de este monitor"))
    def use_monitor():
        geometry = (studio.screen() or QGuiApplication.primaryScreen()).geometry()
        width.setValue(geometry.width()); height.setValue(geometry.height())
    monitor.clicked.connect(use_monitor); row.addWidget(monitor); row.addStretch()
    form.addRow(tr("Pantallas nuevas (px)"), row)
    resize = QPushButton(tr("Escalar las pantallas existentes a este tamaño…"))
    resize.setObjectName("scaleScreens")
    form.addRow(resize)
    note = QLabel(tr("Diseña las pantallas con la resolución del monitor de operación. En el runtime se escalan "
                  "a la ventana según la pestaña «Operación»."))
    note.setWordWrap(True); note.setObjectName("muted"); form.addRow(note)
    body.addWidget(size); body.addStretch()
    tabs.addTab(general, tr("General"))

    display = DisplayPanel(studio)
    tabs.addTab(display, tr("Operación"))

    records = QWidget(); form = QFormLayout(records)
    retention, alarm_retention = QSpinBox(), QSpinBox()
    for field, value in ((retention, project.historian.get("retention_days", 90)), (alarm_retention, project.alarms.get("retention_days", 365))):
        field.setRange(1, 36500); field.setValue(value); field.setSuffix(tr(" días")); field.setFixedWidth(130)
    retention.setObjectName("historianRetention"); alarm_retention.setObjectName("alarmRetention")
    form.addRow(tr("Conservar valores registrados"), retention)
    form.addRow(tr("Conservar alarmas y eventos"), alarm_retention)
    note = QLabel(tr("Los días más antiguos se borran automáticamente. Para guardar una copia de los datos usa "
                  "Herramientas → Copia de seguridad de los registros."))
    note.setWordWrap(True); note.setObjectName("muted"); form.addRow(note)
    tabs.addTab(records, tr("Registros"))

    scale_request = []
    def ask_scale():
        from PySide6.QtWidgets import QMessageBox
        target = (width.value(), height.value())
        names = [n for n, d in project.screens.items() if (d["width"], d["height"]) != target]
        if not names:
            QMessageBox.information(dialog, tr("Escalar pantallas"), tr("Todas las pantallas tienen ya ese tamaño."))
            return
        if QMessageBox.question(dialog, tr("Escalar pantallas"),
                                tr("Se cambiará el tamaño de {len} pantallas a {target_0} × {target_1} px, moviendo y escalando sus elementos (los textos mantienen su tamaño de letra). Se aplica al pulsar Aceptar y se puede deshacer con Ctrl+Z. ¿Continuar?", len=len(names), target_0=target[0], target_1=target[1])) == QMessageBox.StandardButton.Yes:
            scale_request[:] = [names]
            resize.setText(tr("Se escalarán {len} pantallas al aceptar", len=len(names)))
    resize.clicked.connect(ask_scale)

    def apply(target):
        set_languages(target, checked_codes(), default.currentData() or '')
        target.manifest['initial_language'] = initial.currentData()
        target.manifest["name"] = name.text().strip()
        target.manifest["startup_screen"] = startup.currentText()
        if (width.value(), height.value()) == DEFAULT_SIZE:
            target.manifest.pop("screen_defaults", None)
        else:
            target.manifest["screen_defaults"] = dict(width=width.value(), height=height.value())
        apply_display(target.manifest, display.data())
        if retention.value() != project.historian.get("retention_days", 90):
            target.historian["retention_days"] = retention.value()
        if alarm_retention.value() != project.alarms.get("retention_days", 365):
            target.alarms["retention_days"] = alarm_retention.value()
        if scale_request:
            scale_screens(target, width.value(), height.value(), scale_request[0])

    def validate():
        add_other()      # a language typed and not confirmed with Enter also counts
        candidate = copy.deepcopy(project); apply(candidate); candidate.validate()
    dialog.validator = validate
    studio.dialog_buttons(dialog, layout)
    if dialog.exec() == EditorDialog.DialogCode.Accepted:
        candidate = copy.deepcopy(project); apply(candidate)
        if candidate != project:
            studio.mutate(lambda: apply(studio.project))
            studio.editing_language = studio.editing_language if studio.editing_language in languages(studio.project) else default_language(studio.project)
            studio.fill_language_field()
            studio.render_scene(); studio.show_properties()
