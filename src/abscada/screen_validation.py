"""Rules of the graphic documents: screens and library objects. No GUI dependencies.

``DocumentCheck`` checks a document as it is written, element by element: first the element on
its own (geometry, texts, appearance) and then what it refers to (variables, views, objects,
screens). ``check_expanded`` checks a screen with its library objects in place, where their
parameters are already real variables.
"""
from __future__ import annotations

import math

from . import button_actions, dynamics, structures
from .drawing import PATH_KINDS, SHAPE_KINDS, validate_drawing
from .geometry import DECIMALS, FONT_SIZE, MAX_COORDINATE, check_size
from .i18n import tr
from .operation_windows import validate_popup_button, validate_popup_writes, validate_window
from .operational_config import number
from .security import validate_element_permission
from .structures import PRIMITIVES
from .text_lists import validate_text_list

KINDS = PATH_KINDS | SHAPE_KINDS | {"screen_container", "text", "text_list", "lamp", "button", "input", "bar", "gauge", "image",
                                    "faceplate", "trend", "alarm_view"}
MAX_NESTING = 8
ACTIONS = {"toggle", "set", "momentary", "press_release", "screen", "popup", "faceplate_popup", "close_popup", "script",
           "set_language"}


class DocumentCheck:
    def __init__(self, project, tags, roots, attribute, name):
        self.project, self.tags, self.roots = project, tags, roots
        self.document = getattr(project, attribute)[name]
        self.is_object = attribute == "faceplates"
        self.name = f"faceplate:{name}" if self.is_object else name
        self.parameters = {}
        # $name, $name.field and $name[i]: primitive ones can feed elements, any one a nested object.
        self.references, self.values = {}, {}

    def check(self, place):
        self._canvas()
        if self.is_object:
            self._parameters()
        ids = set()
        for element in self.document["elements"]:
            place.item = str(element.get("id", ""))
            stored = element
            element = self.project._concrete(self.name, element, self.tags, self.roots, self.parameters, self.values)
            self._identity(element, ids)
            self._geometry(element)
            self._appearance(element)
            kind = self._variable(element)
            self._permission(element)
            self._actions(element)
            self._writable(element)
            self._content(element, kind)
            if element["kind"] == "gauge":
                self._limits(stored)
        place.item = ""

    # -- the document --

    def _canvas(self):
        document, name = self.document, self.name
        for dimension in ("width", "height"):
            value = document.get(dimension)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 < value <= MAX_COORDINATE:
                raise ValueError(tr("{name}: dimensiones inválidas", name=name))
        dynamics.validate_color(document.get("background", "#ffffff"))
        number(document.get("grid_size", 10), 1, 200)
        if not isinstance(document.get("grid_size", 10), int):
            raise ValueError(tr("La cuadrícula necesita un tamaño entero"))
        for option in ("show_grid", "snap_to_grid"):
            if not isinstance(document.get(option, True), bool):
                raise ValueError(tr("Opción de cuadrícula inválida"))
        if not isinstance(document.get("title", ""), str):
            raise ValueError(tr("Título de pantalla inválido"))

    def _parameters(self):
        types, parameters = self.project.types, self.document.get("parameters", {})
        if not isinstance(parameters, dict) or any(
                not structures.valid_name(key) or not key.strip() or not isinstance(kind, str) or not structures.known(kind, types)
                for key, kind in parameters.items()):
            raise ValueError(tr('Parámetros de objeto de librería inválidos'))
        self.parameters = parameters
        self.references = structures.parameter_references(parameters, types)
        self.values = {key: kind for key, kind in self.references.items() if kind in PRIMITIVES}

    # -- an element on its own --

    def _identity(self, element, ids):
        if not isinstance(element["id"], str) or not element["id"].strip():
            raise ValueError(tr("Los elementos necesitan un nombre"))
        if element["id"] in ids or element["kind"] not in KINDS:
            raise ValueError(tr("{name}: elemento duplicado o desconocido", name=self.name))
        ids.add(element["id"])

    def _geometry(self, element):
        for key in ("x", "y", "w", "h"):
            value = element[key]
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or abs(value) > MAX_COORDINATE:
                raise ValueError(tr("{name}: geometría inválida", name=self.name))
        if element["w"] <= 0 or element["h"] <= 0:
            raise ValueError(tr("{name}: tamaño inválido", name=self.name))

    def _appearance(self, element):
        if element.get("text_align", "center") not in {"left", "center", "right"} or not isinstance(element.get("bold", False), bool):
            raise ValueError(tr("Formato de texto inválido"))
        try:
            dynamics.validate(element, self.tags, self.values)
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError(f'{self.name} / {element["id"]}: {exc}') from exc
        visual = element.get("dynamics", {})
        styles = [visual.get(key, {}) for key in ("default", "bad", "disabled")] + [state["style"] for state in visual.get("states", [])]
        for style in styles:
            if "source" in style:
                self.project.asset(style["source"])
        validate_drawing(element)
        for key in ("text", "unit", "color", "text_color", "border_color"):
            if key in element and not isinstance(element[key], str):
                raise ValueError(tr("{key}: se esperaba texto", key=key))
        if "stroke_color" in element:
            dynamics.validate_color(element["stroke_color"])

    def _permission(self, element):
        try:
            validate_element_permission(element)
        except ValueError as exc:
            raise ValueError(f'{self.name} / {element["id"]}: {exc}') from exc

    # -- what it refers to --

    def _variable(self, element):
        """The ``tag`` of an element or an action exists; returns its type."""
        tag = element.get("tag", "")
        if not isinstance(tag, str):
            raise ValueError(tr("{name} / {id}: la referencia de variable debe ser texto", name=self.name, id=element["id"]))
        if tag in self.tags:
            return self.tags[tag]["type"]
        if tag and not (tag.startswith("$") and tag[1:] in self.values):
            raise ValueError(tr("{name}: variable inexistente {tag}", name=self.name, tag=tag))
        return self.values.get(tag.lstrip("$"))

    def _writable(self, element):
        tag = element.get("tag", "")
        if dynamics.writable_control(element) and tag in self.tags and not self.tags[tag].get("writable", False):
            raise ValueError(tr("{name} / {id}: variable de solo lectura: {tag}", name=self.name, id=element["id"], tag=tag))

    def _content(self, element, kind):
        """What each kind of element needs."""
        what, tag = element["kind"], element.get("tag", "")
        if what == "text_list":
            validate_text_list(element, kind)
        if tag and what == "lamp" and kind != "bool":
            raise ValueError(tr("Un piloto requiere una variable bool"))
        if tag and what == "bar" and kind not in {"int", "float"}:
            raise ValueError(tr("Una barra requiere una variable numérica"))
        if what == "bar" and element.get("max", 100) <= element.get("min", 0):
            raise ValueError(tr("El máximo de una barra debe ser mayor que el mínimo"))
        if what == "gauge":
            if tag and kind not in {"int", "float"}:
                raise ValueError(tr("Un indicador requiere una variable numérica"))
            from .gauges import validate as validate_gauge
            validate_gauge(element)
        if what == "image":
            self.project.asset(element.get("source", ""))
        if what in {"trend", "alarm_view"}:
            self._viewer(element)
        size = element.get("font_size", 15)
        if not isinstance(size, int) or not FONT_SIZE[0] <= size <= FONT_SIZE[1]:
            raise ValueError(tr("font_size debe ser un entero entre 8 y 72"))
        decimals = element.get("decimals", 2)
        if what in {"text", "input"} and (not isinstance(decimals, int) or not DECIMALS[0] <= decimals <= DECIMALS[1]):
            raise ValueError(tr("decimals debe estar entre 0 y 10"))
        if what == "faceplate":
            self._instance(element)

    def _limits(self, element):
        """The bands of an indicator linked to alarms, as they are stored: an index that changes is
        not the variable of the alarm."""
        if self.is_object and element.get("limits") is not None:
            raise ValueError(tr("{name} / {id}: en un objeto de librería los límites no pueden vincularse a una alarma del proyecto",
                                name=self.name, id=element["id"]))
        from .gauges import validate_limits
        try:
            validate_limits(element, self.project)
        except ValueError as exc:
            raise ValueError(tr("Pantalla «{screen}», indicador «{id}»: {reason}", screen=self.name, id=element["id"], reason=exc)) from exc

    def _viewer(self, element):
        views = self.project.trends if element["kind"] == "trend" else self.project.alarm_views
        if element.get("view") not in views:
            raise ValueError(tr("Configuración del visor inexistente"))
        if self.is_object:
            raise ValueError(tr("Los visores deben colocarse directamente en una pantalla"))
        check_size(element["kind"], element["w"], element["h"])

    def _instance(self, element):
        template = self.project.faceplates.get(element.get("template"))
        if template is None:
            raise ValueError(tr("Objeto de librería inexistente: {template}", template=element.get("template")))
        bindings, parameters = element.get("bindings", {}), template.get("parameters", {})
        if not isinstance(bindings, dict) or set(bindings) != set(parameters):
            raise ValueError(tr("Parámetros del objeto de librería incompletos"))
        for parameter, kind in parameters.items():
            if not self.project.binding_fits(bindings[parameter], kind, self.roots, self.references):
                raise ValueError(tr("Tipo incorrecto en parámetro {parameter}", parameter=parameter))

    # -- buttons --

    def _actions(self, element):
        if element["kind"] != "button":
            return
        if element.get("action") != button_actions.SEQUENCE:
            self._action(element)
            return
        try:
            button_actions.validate_structure(element)
        except ValueError as exc:
            raise ValueError(f'{self.name} / {element["id"]}: {exc}') from exc
        for position, step in enumerate(element["actions"], 1):
            try:
                self._action(button_actions.as_button(element, step))
            except ValueError as exc:
                raise ValueError(tr("{name} / {id}, acción {number}: {exc}", name=self.name, id=element["id"],
                                    number=position, exc=exc)) from exc

    def _action(self, element):
        """One action: a single-action button or one step of a list (seen as a button)."""
        from .project import coerce
        project, tag = self.project, element.get("tag", "")
        kind = self._variable(element)
        action = element.get("action", "toggle")
        if action not in ACTIONS:
            raise ValueError(tr('Acción de botón desconocida'))
        if action == "set_language" and element.get("language") not in project.manifest.get("languages", ["es"]):
            raise ValueError(tr("Idioma de destino no declarado"))
        if action == "faceplate_popup":
            try:
                validate_popup_button(element, project, self.tags, self.references)
            except (ValueError, TypeError) as exc:
                raise ValueError(f'{self.name} / {element["id"]}: {exc}') from exc
            self._variants(element)
        elif "variants" in element:
            raise ValueError(tr("{name} / {id}: solo «Abrir objeto en ventana» admite alternativas", name=self.name, id=element["id"]))
        if action in {"popup", "faceplate_popup"}:
            validate_window(element.get("window", {}))
            if not isinstance(element.get("modal", False), bool):
                raise ValueError(tr("El modo modal debe ser booleano"))
        if action in {"toggle", "momentary"} and tag and kind != "bool":
            raise ValueError(tr('Alternar o pulsador momentáneo requiere una variable bool'))
        if action == "press_release":
            for key in ("press_value", "release_value"):
                if key not in element:
                    raise ValueError(tr('Falta el valor al pulsar o soltar'))
                if tag:
                    coerce(element[key], kind)
        if action == "set":
            if "value" not in element:
                raise ValueError(tr('El botón necesita un valor de escritura'))
            if tag:
                coerce(element["value"], kind)
        if action in {"screen", "popup"} and element.get("screen") not in project.screens:
            raise ValueError(tr("Pantalla de destino inexistente"))
        self._writable(element)

    def _variants(self, element):
        """Alternatives of a faceplate pop-up: the first whose condition holds is opened."""
        variants = element.get("variants", [])
        if not isinstance(variants, list) or len(variants) > button_actions.MAX_VARIANTS:
            raise ValueError(tr("{name} / {id}: como máximo {count} alternativas", name=self.name, id=element["id"],
                                count=button_actions.MAX_VARIANTS))
        for position, variant in enumerate(variants, 1):
            try:
                if not isinstance(variant, dict) or not {"when", "template"} <= set(variant) <= button_actions.VARIANT_KEYS:
                    raise ValueError(tr("necesita condición y objeto"))
                dynamics.validate(dict(id=element["id"], kind="rectangle", dynamics={"visible": variant["when"]}), self.tags, self.values)
                validate_popup_button(dict(element, template=variant["template"], bindings=variant.get("bindings", {}),
                                           title=variant.get("title", "")), self.project, self.tags, self.references)
            except (ValueError, TypeError, KeyError) as exc:
                raise ValueError(tr("{name} / {id}, alternativa {number}: {exc}", name=self.name, id=element["id"],
                                    number=position, exc=exc)) from exc


def check_nesting(project):
    """Objects may contain other objects, without cycles and at most MAX_NESTING levels deep."""
    def visit(name, stack):
        if name in stack:
            raise ValueError(tr("Objetos de librería anidados en ciclo: {path}", path=" → ".join(stack + (name,))))
        if len(stack) >= MAX_NESTING:
            raise ValueError(tr("Demasiados niveles de objetos anidados (máximo {count})", count=MAX_NESTING))
        for element in project.faceplates.get(name, {}).get("elements", []):
            if element.get("kind") == "faceplate":
                visit(element.get("template"), stack + (name,))
    for name in project.faceplates:
        visit(name, ())


def check_expanded(project, tags, roots, screen):
    """Commands need writable variables, also through the parameters of an object."""
    for expanded in project.elements(screen):
        expanded = project._concrete(screen, expanded, tags, roots, {}, {})
        for element in [expanded] + [button_actions.as_button(expanded, step) for step in button_actions.steps(expanded)]:
            tag = element.get("tag")
            if dynamics.writable_control(element) and tag in tags and not tags[tag].get("writable", False):
                raise ValueError(tr("{screen} / {id}: variable de solo lectura: {tag}", screen=screen, id=element["id"], tag=tag))
            if element["kind"] == "button" and element.get("action") == "faceplate_popup":
                for variant in [element] + element.get("variants", []):
                    try:
                        validate_popup_writes(dict(element, template=variant["template"], bindings=variant.get("bindings", {})), project, tags)
                    except ValueError as exc:
                        raise ValueError(f'{screen} / {element["id"]}: {exc}') from exc
