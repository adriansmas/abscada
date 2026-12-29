"""What the user can edit of each control: the only definition.

``definition()`` lists the properties by section. Each one says which controls have it (``kinds``,
and ``actions`` for a button), its limits and its default, and knows how to show itself, read what
the user wrote and put it in the element. The properties panel (``inspector``), the one for several
elements and «Copiar estilo» (``selection_editor``) are built from it: a new property is added
here and nowhere else.

An edit writes only the properties the user has changed. The others stay as they are in the
project, also when they are missing there and only their default is shown.
"""
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QWidget

from .button_actions import SEQUENCE
from .button_actions_editor import TITLES, seed
from .drawing import PATH_KINDS, SHAPE_KINDS, STROKE_WIDTH, stroke_color, stroke_width
from .geometry import DECIMALS, FONT_SIZE, MAX_COORDINATE, minimum_size
from .graphic_properties import ColorField
from .i18n import tr
from .project_text_editor import ProjectTextField
from .value_editor import engineering_value

WRITTEN = {"text", "button", "input", "text_list"}      # with a text of their own to give style to
DRAWN = PATH_KINDS | SHAPE_KINDS
VIEWS = {"trend", "alarm_view"}
WRITING = ("toggle", "set", "momentary", "press_release")
WINDOWS = ("popup", "faceplate_popup")


def action_of(element):
    return element.get("action", "toggle")


class Property:
    """One property. The subclasses say which widget edits it.

    ``name`` tells apart two properties kept under the same ``key``; ``inside`` is the dictionary
    of the element that holds it. ``optional``: it is taken out when it is left empty or with its
    default. ``required``: a button that starts an action needs it, so it gets its default."""
    whole_row = False

    def __init__(self, key, title="", kinds=None, actions=(), default="", name=None, inside=None,
                 optional=False, required=False, style=False, common=False):
        self.key, self.title, self.name = key, title, name or key
        self.kinds, self.actions = kinds, frozenset(actions)
        self.default, self.inside = default, inside
        self.optional, self.required = optional, required
        self.style, self.common = style, common
        self.widget = self.shown = None

    # -- the element --

    def applies(self, element):
        if self.kinds is None and not self.actions:
            return True
        if self.kinds is not None and element["kind"] in self.kinds:
            return True
        return element["kind"] == "button" and action_of(element) in self.actions

    def get(self, element, panel=None):
        """What the element has, or what it is drawn or works with when it has nothing."""
        holder = element.get(self.inside, {}) if self.inside else element
        return holder[self.key] if self.key in holder else self.default_of(element, panel)

    def default_of(self, element, panel=None):
        return self.default(element, panel) if callable(self.default) else self.default

    def put(self, element, value):
        if self.optional and (value == "" or not callable(self.default) and value == self.default):
            self.remove(element)
        elif self.inside:
            element.setdefault(self.inside, {})[self.key] = value
        else:
            element[self.key] = value

    def remove(self, element):
        holder = element.get(self.inside, {}) if self.inside else element
        holder.pop(self.key, None)
        if self.inside and not holder:
            element.pop(self.inside, None)

    def settle(self, element, previous, panel):
        """After the edit: what this property needs because of the others."""
        if self.required and self.key not in element:
            self.put(element, self.default_of(element, panel))

    # -- the widget --

    def build(self, panel):
        """Create ``widget``. ``panel`` has the ``draft`` that confirms typed text, ``apply_now``
        for what is chosen, and ``studio``."""
        raise NotImplementedError

    def load(self, element, panel):
        self.show(self.get(element, panel))
        self.shown = self.raw()

    def show(self, value):
        raise NotImplementedError

    def raw(self):
        """What the widget has, to know whether the user has changed it."""
        raise NotImplementedError

    def changed(self):
        return self.raw() != self.shown

    def value(self, element, panel):
        """What the user wrote, checked; raises with the reason."""
        return self.raw()


class Text(Property):
    placeholder = ""

    def __init__(self, *args, placeholder="", **options):
        super().__init__(*args, **options)
        self.placeholder = placeholder

    def build(self, panel):
        self.widget = QLineEdit()
        self.widget.setPlaceholderText(self.placeholder)
        panel.draft.watch(self.name, self.widget)

    def show(self, value):
        self.widget.setText(str(value))

    def raw(self):
        return self.widget.text()


class Identifier(Text):
    def value(self, element, panel):
        return self.raw().strip()


class Translated(Text):
    """A text of the project, in the language being edited."""
    def build(self, panel):
        self.widget = ProjectTextField(panel.studio)
        self.widget.setPlaceholderText(self.placeholder)
        panel.draft.watch(self.name, self.widget)

    def show(self, value):
        self.widget.set_value(value)

    def value(self, element, panel):
        return self.widget.translated_value()


class Threshold(Text):
    """A limit of a gauge: a number that may not be there. Not shown while it is linked to an alarm."""
    def applies(self, element):
        return super().applies(element) and self.key not in element.get("limits", {})

    def show(self, value):
        self.widget.setText("" if value == "" else f"{value:g}")

    def value(self, element, panel):
        text = self.raw().strip()
        if not text:
            return ""
        try:
            return engineering_value(text, "float")
        except ValueError:
            raise ValueError(tr("Umbral inválido: escribe un número o déjalo vacío")) from None


class Order(Text):
    """A value to be written in the variable of the button: it has the type of the variable."""
    def __init__(self, key, title, actions, defaults):
        super().__init__(key, title, kinds=(), actions=actions, required=True)
        self.defaults = defaults

    @staticmethod
    def kind(element, panel):
        from .dynamic_editor import available_tags, reference_kind
        return reference_kind(panel.studio, available_tags(panel.studio), element.get("tag", "")) or "string"

    def default_of(self, element, panel=None):
        return self.defaults[self.kind(element, panel)]

    def value(self, element, panel):
        text = self.raw()
        return engineering_value(text, self.kind(element, panel)) if text.strip() else self.default_of(element, panel)

    def settle(self, element, previous, panel):
        super().settle(element, previous, panel)
        if element.get("tag") != previous.get("tag") and not self.changed():
            # Another variable: the value is kept if it has any sense in it.
            try:
                element[self.key] = engineering_value(str(element[self.key]), self.kind(element, panel))
            except ValueError:
                element[self.key] = self.default_of(element, panel)


class Number(Property):
    """``limits``: (low, high), or a function that gives them for an element."""
    def __init__(self, key, title, limits, decimals=0, **options):
        options.setdefault("default", 0)
        super().__init__(key, title, **options)
        self.limits, self.decimals = limits, decimals

    def build(self, panel):
        self.widget = QDoubleSpinBox() if self.decimals else QSpinBox()
        if self.decimals:
            self.widget.setDecimals(self.decimals)
        self.widget.setCorrectionMode(self.widget.CorrectionMode.CorrectToNearestValue)
        self.widget.setMinimumWidth(64)
        if panel.several:        # empty when they have different values
            self.widget.setSpecialValueText("—")
            self.widget.setRange(0, self.limits_of(None)[1])
        elif not callable(self.limits):
            self.widget.setRange(*self.limits)
        panel.draft.watch(self.name, self.widget)

    def limits_of(self, element):
        return self.limits(element) if callable(self.limits) else self.limits

    def load(self, element, panel):
        if callable(self.limits):
            low, high = self.limits(element)
            self.widget.setRange(min(low, element[self.key]), high)
            self.widget.setToolTip(tr("Mínimo {value}", value=low) if low > -high else "")
        super().load(element, panel)

    def show(self, value):
        self.widget.setValue(value or 0)

    def raw(self):
        return self.widget.value()


class Color(Property):
    def build(self, panel):
        self.widget = ColorField(panel.apply_now, panel.draft, self.name)

    def show(self, value):
        self.widget.setText(value)

    def raw(self):
        return self.widget.text()

    def value(self, element, panel):
        if self.raw() and not QColor(self.raw()).isValid():
            raise ValueError(tr("Color inválido; usa un valor como #147d75"))
        return self.raw()


class Check(Property):
    whole_row = True

    def __init__(self, *args, **options):
        options.setdefault("default", False)
        super().__init__(*args, **options)

    def build(self, panel):
        self.widget = QCheckBox(self.title)
        self.widget.clicked.connect(panel.apply_now)

    def show(self, value):
        self.widget.setChecked(value)

    def raw(self):
        return self.widget.isChecked()


class Choice(Property):
    """One of ``options``: [(value, text)], or a function of the element and the panel that gives them."""
    def __init__(self, key, title, options, **others):
        super().__init__(key, title, **others)
        self.options = options

    def build(self, panel):
        self.widget = combo = QComboBox()
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(8)
        if not callable(self.options):
            self.fill(self.options)
        combo.activated.connect(panel.apply_now)

    def fill(self, options):
        self.widget.clear()
        for value, text in options:
            self.widget.addItem(text, value)

    def load(self, element, panel):
        if callable(self.options):
            self.fill(self.options(element, panel))
        super().load(element, panel)

    def show(self, value):
        index = self.widget.findData(value)
        if index < 0:       # not valid any more: it is shown as it is, not as the first one
            self.widget.addItem(str(value), value)
            index = self.widget.count() - 1
        self.widget.setCurrentIndex(index)

    def raw(self):
        return self.widget.currentData()


class Limit(Choice):
    """Where a limit of a gauge comes from: its own number or the threshold of an alarm."""
    def __init__(self, key, title):
        super().__init__(key, title, self.sources, kinds={"gauge"}, name=key + "_from", inside="limits", optional=True)

    @staticmethod
    def sources(element, panel):
        from .gauges import linkable
        return [("", tr("Valor propio")), *((alarm["id"], tr("Alarma «{id}» (≥ {threshold})", id=alarm["id"], threshold=f"{alarm.get('threshold', 0):g}"))
                                            for alarm in linkable(panel.studio.project, element.get("tag", "")))]

    def settle(self, element, previous, panel):
        if self.key in element.get("limits", {}):
            element.pop(self.key, None)
        elif self.key in previous.get("limits", {}):       # it stays where it was, now as a number
            from .gauges import with_limits
            element.setdefault(self.key, with_limits(previous, panel.studio.project)[self.key])


class Target(Choice):
    """What a button needs to have chosen: at first the one ``preferred`` gives, else the first."""
    def __init__(self, key, title, options, action, preferred=None):
        super().__init__(key, title, options, kinds=(), actions=action, required=True)
        self.preferred = preferred

    def default_of(self, element, panel=None):
        values = [value for value, text in self.options(element, panel)]
        wanted = self.preferred and self.preferred(panel.studio)
        return wanted if wanted in values else next(iter(values), "")


class Action(Choice):
    """What a button does. Starting an action takes out what belongs to the others."""
    def settle(self, element, previous, panel):
        if action_of(element) == "toggle" and element.get("tag") != previous.get("tag") and Order.kind(element, panel) != "bool" \
                and element.get("tag"):
            element["action"] = "set"       # only a bool can be toggled
        if action_of(element) == action_of(previous):
            return
        for part in panel.parts:
            if part.actions and not part.applies(element):
                part.remove(element)
        if action_of(element) == SEQUENCE:
            element["actions"] = seed(previous)


class Variable(Property):
    """A variable or a ``$`` parameter, from the list of those that fit or typed."""
    def build(self, panel):
        self.widget = combo = QComboBox()
        combo.setEditable(True)
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(8)
        panel.draft.watch(self.name, combo)

    def load(self, element, panel):
        from .dynamic_editor import available_tags
        from .dynamics import compatible
        self.widget.clear()
        self.widget.addItems([""] + [name for name, tag in available_tags(panel.studio).items() if compatible(element, tag)])
        super().load(element, panel)

    def show(self, value):
        self.widget.setCurrentText(value)

    def raw(self):
        return self.widget.currentText().strip()


class Bindings(Property):
    """The variable of each parameter of a library object, placed or opened by a button."""
    whole_row = True

    def __init__(self, *args, **options):
        super().__init__(*args, required=True, **options)
        self.combos = {}

    def build(self, panel):
        self.widget = QWidget()
        self.form = QFormLayout(self.widget)
        self.form.setContentsMargins(0, 0, 0, 0)

    @staticmethod
    def parameters(element, panel):
        return panel.studio.project.faceplates[element["template"]].get("parameters", {})

    def default_of(self, element, panel=None):
        """Inside an object, a parameter with the same name is passed on."""
        result = {}
        for parameter, kind in self.parameters(element, panel).items():
            own = "$" + parameter
            result[parameter] = own if own in panel.studio.popup_binding_options(element["template"], parameter, kind) else ""
        return result

    def settle(self, element, previous, panel):
        if element["template"] != previous.get("template"):
            self.remove(element)
        super().settle(element, previous, panel)

    def clear(self, panel):
        panel.draft.forget(*[(self.name, parameter) for parameter in self.combos])
        self.combos = {}
        while self.form.count():
            widget = self.form.takeAt(0).widget()
            if widget:
                widget.hide(); widget.deleteLater()

    def load(self, element, panel):
        from .popup_variants_editor import binding_combo
        # The lists are made again after each change; the focus stays on the same parameter (Tab may
        # have just moved to it).
        focused = next((name for name, combo in self.combos.items() if combo.hasFocus() or combo.lineEdit().hasFocus()), None)
        self.clear(panel)
        bindings = self.get(element, panel)
        for parameter, kind in self.parameters(element, panel).items():
            combo = binding_combo(panel.studio, element["template"], parameter, kind, bindings.get(parameter, ""))
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(8)
            self.combos[parameter] = panel.draft.watch((self.name, parameter), combo)
            self.form.addRow(parameter, combo)
        if focused in self.combos:
            self.combos[focused].setFocus()
        self.shown = self.raw()

    def raw(self):
        from .popup_variants_editor import combo_value
        return {parameter: combo_value(combo) for parameter, combo in self.combos.items()}


class Command:
    """A button of the panel that opens an editor. ``title`` may depend on the element; ``keys`` are
    the ones of the element it edits; ``run`` receives the panel."""
    whole_row, title = True, ""

    def __init__(self, text, run, kinds=None, actions=(), keys=(), tip="", name=None):
        self.text, self.run, self.keys, self.tip, self.name = text, run, keys, tip, name
        self.kinds, self.actions = kinds, frozenset(actions)

    applies = Property.applies

    def build(self, panel):
        self.widget = QPushButton("" if callable(self.text) else self.text)
        self.widget.setToolTip(self.tip)
        self.widget.clicked.connect(lambda: self.run(panel))

    def load(self, element, panel):
        if callable(self.text):
            self.widget.setText(self.text(element))

    def remove(self, element):
        for key in self.keys:
            element.pop(key, None)


class Note(Command):
    """Text about the element; ``text`` receives it and the panel."""
    def __init__(self, text, **options):
        super().__init__(text, None, **options)

    def build(self, panel):
        self.widget = QLabel()
        self.widget.setObjectName("muted")
        self.widget.setWordWrap(True)

    def load(self, element, panel):
        self.widget.setText(self.text(element, panel))


class Section:
    """A box of the panel, shown while any of its parts applies. ``grid``: titles and fields in
    two columns. ``draw``: another widget the panel puts here (the points of a path)."""
    def __init__(self, title, *parts, grid=False):
        self.title, self.parts, self.grid = title, parts, grid


# -- lists and texts that depend on the project ------------------------------------------------------

def _size(position):
    return lambda element: (minimum_size(element["kind"])[position] if element else 1, MAX_COORDINATE)


def _text_color(element, panel):
    from .graphics import text_color
    return text_color(element)


def _border_color(element, panel):
    from .graphics import border_color
    return border_color(element)


def _screens(element, panel):
    return [(name, name) for name in panel.studio.project.screens]


def _contents(element, panel):
    """What a container can show: neither its own screen nor another one with containers."""
    from .screen_layouts import containers
    studio = panel.studio
    return [("", tr("(sin pantalla)"))] + [(name, name) for name, document in studio.project.screens.items()
                                           if name != studio.document_name and not containers(document)]


def _containers(element, panel):
    from .screen_layouts import containers
    names = sorted({zone["id"] for document in panel.studio.project.screens.values() for zone in containers(document)})
    return [("", tr("Zona actual")), ("__window__", tr("Ventana completa"))] + [(name, name) for name in names]


def _scripts(element, panel):
    from .script_tree import choices
    return choices(panel.studio.project)


def _templates(element, panel):
    names = list(panel.studio.project.faceplates)
    if not names:
        raise ValueError(tr("Crea primero un objeto de librería para abrirlo en una ventana"))
    return [(name, name) for name in names]


def _languages(element, panel):
    codes = panel.studio.project.manifest.get("languages", ["es"])
    return [(code, code) for code in codes]


def _steps(element, panel):
    from .button_actions import label
    return "\n".join(f"{number}. {label(step)}" for number, step in enumerate(element.get("actions", []), 1)) or tr("Sin acciones")


def _variants(element):
    count = len(element.get("variants", []))
    return tr("Alternativas según condiciones ({count})…", count=count) if count else tr("Alternativas según condiciones…")


def _view(element, panel):
    from .project_languages import default_language, resolve
    project = panel.studio.project
    view = (project.trends if element["kind"] == "trend" else project.alarm_views).get(element.get("view"), {})
    title = resolve(view.get("title", ""), panel.studio.editing_language, default_language(project))
    if element["kind"] == "alarm_view":
        return title
    return tr("{title}\n{curves} curvas · {axes} ejes · ventana {seconds} s", title=title, curves=len(view.get("curves", [])),
              axes=len(view.get("axes", [])), seconds=view.get("window_seconds", 600))


def definition():
    """The sections of the panel, in order. New objects at each call: each panel has its widgets."""
    from . import element_commands as commands
    from .display_editor import MODE_TITLES
    from .gauges import STYLES
    from .operation_windows import MAX_MONITORS
    everywhere = (-MAX_COORDINATE, MAX_COORDINATE)
    scale = {"bar", "gauge"}
    return (
        Section("", Identifier("id", tr("Nombre"))),
        Section(tr("Posición y tamaño"),
                Number("x", "X", everywhere, 1), Number("y", "Y", everywhere, 1),
                Number("w", tr("Ancho"), _size(0), 1, common=True), Number("h", tr("Alto"), _size(1), 1, common=True), grid=True),
        Section(tr("Trazo"),
                Color("stroke_color", tr("Color"), DRAWN, default=lambda e, panel: stroke_color(e["kind"]), optional=True, style=True, common=True),
                Number("stroke_width", tr("Grosor"), STROKE_WIDTH, 1, kinds=DRAWN, default=lambda e, panel: stroke_width(e["kind"]), style=True),
                Choice("stroke_style", tr("Estilo"), (("solid", tr("Continuo")), ("dash", tr("Discontinuo")), ("dot", tr("Punteado"))),
                       kinds=DRAWN, default="solid", style=True),
                Choice("arrows", tr("Extremos"), (("none", tr("Sin flechas")), ("start", tr("Al inicio")), ("end", tr("Al final")),
                                                  ("both", tr("Ambos"))), kinds=PATH_KINDS, default="none"),
                Check("filled", tr("Relleno"), SHAPE_KINDS, default=True, style=True)),
        Section(tr("Contenido y variable"),
                Translated("text", tr("Texto"), {"text", "input", "button", "gauge"}),
                Variable("tag", tr("Variable"), {"text", "input", "lamp", "bar", "gauge", "text_list"}, WRITING, optional=True),
                Command(tr("Seleccionar variable…"), commands.select_tag, {"text", "input", "lamp", "bar", "gauge", "text_list"}, WRITING),
                Text("unit", tr("Unidad"), {"text", "input", "gauge"}),
                Number("decimals", tr("Decimales"), DECIMALS, kinds={"text", "input", "gauge"},
                       default=lambda e, panel: 1 if e["kind"] == "gauge" else 2),
                Translated("tooltip", tr("Ayuda"), WRITTEN | {"lamp", "bar", "gauge", "image"}, optional=True),
                Command(tr("Configurar textos…"), commands.edit_texts, {"text_list"}, name="edit_texts")),
        Section(tr("Acción de operación"),
                Action("action", tr("Acción"), tuple(TITLES.items()), kinds={"button"}, default="toggle"),
                Note(_steps, name="steps", kinds=(), actions=(SEQUENCE,)),
                Command(tr("Editar acciones…"), commands.edit_actions, (), (SEQUENCE,), keys=("actions",), name="edit_actions"),
                Order("value", tr("Valor"), ("set",), dict(bool=False, int=0, float=0.0, string="")),
                Order("press_value", tr("Al pulsar"), ("press_release",), dict(bool=True, int=1, float=1.0, string="")),
                Order("release_value", tr("Al soltar"), ("press_release",), dict(bool=False, int=0, float=0.0, string="")),
                Target("language", tr("Idioma"), _languages, ("set_language",), lambda studio: studio.editing_language),
                Target("screen", tr("Pantalla"), _screens, ("screen", "popup"), lambda studio: studio.document_name),
                Choice("target_container", tr("Abrir en"), _containers, kinds=(), actions=("screen",), optional=True),
                Target("script", tr("Script"), _scripts, ("script",)),
                Target("template", tr("Objeto"), _templates, ("faceplate_popup",)),
                Command(_variants, commands.edit_variants, (), ("faceplate_popup",), keys=("variants",),
                        tip=tr("Abrir otro objeto cuando se cumpla una condición; si no se cumple ninguna, el de arriba")),
                Translated("title", tr("Título"), (), ("faceplate_popup",), optional=True, placeholder=tr("Automático: objeto · equipo")),
                Check("modal", tr("Bloquear la ventana principal"), (), WINDOWS, optional=True),
                Choice("monitor", tr("Monitor"), ((0, tr("Junto a la ventana que la abre")), *(
                    (number, tr("Monitor {number}", number=number)) for number in range(1, MAX_MONITORS + 1))),
                       kinds=(), actions=WINDOWS, default=0, inside="window", optional=True),
                Choice("mode", tr("Modo"), tuple(MODE_TITLES), kinds=(), actions=WINDOWS, default="normal", inside="window", optional=True),
                Check("on_top", tr("Siempre encima de otras aplicaciones"), (), WINDOWS, inside="window", optional=True)),
        Section(tr("Parámetros del objeto de librería"), Bindings("bindings", "", {"faceplate"}, ("faceplate_popup",))),
        Section("", Command(tr("Propiedades dinámicas…"), commands.edit_dynamics,
                            tip=tr("Cambiar color, visibilidad, habilitación o texto según el valor de las variables"))),
        Section(tr("Apariencia"),
                Number("font_size", tr("Tamaño texto"), FONT_SIZE, kinds=WRITTEN, default=15, style=True, common=True),
                Check("bold", tr("Negrita"), WRITTEN, style=True),
                Choice("text_align", tr("Alineación"), (("left", tr("Izquierda")), ("center", tr("Centro")), ("right", tr("Derecha"))),
                       kinds=WRITTEN, default="center", style=True),
                Color("text_color", tr("Color de texto"), WRITTEN, default=_text_color, optional=True, style=True, common=True),
                Color("border_color", tr("Borde"), WRITTEN, default=_border_color, optional=True, style=True, common=True),
                Color("color", tr("Fondo"), WRITTEN | {"gauge"} | SHAPE_KINDS, optional=True, style=True, common=True)),
        Section(tr("Escala"),
                Number("min", tr("Mínimo"), (-1e9, 1e9), 2, kinds=scale), Number("max", tr("Máximo"), (-1e9, 1e9), 2, kinds=scale, default=100),
                Choice("gauge_style", tr("Estilo"), tuple(STYLES.items()), kinds={"gauge"}, default="dial"),
                Limit("warning", tr("Aviso según")),
                Threshold("warning", tr("Aviso desde"), {"gauge"}, optional=True, placeholder=tr("Sin umbral")),
                Limit("alarm", tr("Alarma según")),
                Threshold("alarm", tr("Alarma desde"), {"gauge"}, optional=True, placeholder=tr("Sin umbral"))),
        Section(tr("Contenedor de pantalla"),
                Choice("screen", tr("Pantalla inicial"), _contents, kinds={"screen_container"}, name="container_screen")),
        Section(tr("Archivo de imagen"),
                Note(lambda e, panel: e.get("source") or tr("Sin archivo"), kinds={"image"}),
                Command(tr("Elegir imagen…"), commands.choose_image, {"image"})),
        Section(tr("Visor"), Note(_view, name="view", kinds=VIEWS),
                Command(tr("Configurar…"), lambda panel: panel.studio.configure_viewer(), VIEWS)),
    )


def properties(sections):
    return [part for section in sections for part in section.parts if isinstance(part, Property)]


def style_keys(element):
    """What «Copiar estilo» takes from an element and may put in it."""
    keys = {part.key for part in properties(definition()) if part.style and part.applies(element)}
    return keys | ({"lamp_colors"} if element["kind"] == "lamp" else set())
