"""Versioned, editable project documents. No GUI dependencies."""
from __future__ import annotations

import copy
import functools
import json
import math
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from dataclasses import dataclass, field
from .i18n import tr
from . import structures
from . import variable_links
from .structures import PRIMITIVES
from .screen_validation import KINDS  # noqa: F401  (part of the model)
from .security import default_security
from .opcua_server import default_server


def coerce(value, kind):
    if kind == "bool":
        if isinstance(value, bool):
            return value
        if value in (0, 1, "true", "false", "True", "False"):
            return value in (1, "true", "True")
        raise ValueError(tr("Se esperaba un booleano"))
    if kind == "int":
        if type(value) is int:     # the usual reading; a bool is not an int here
            return value
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            raise ValueError(tr("Se esperaba un entero")) from None
        if isinstance(value, bool) or not number.is_finite() or number != number.to_integral_value():
            raise ValueError(tr("Se esperaba un entero"))
        return int(number)
    if kind == "float":
        try:
            result = float(value)
        except (ValueError, TypeError, OverflowError):
            raise ValueError(tr("Se esperaba un número real")) from None
        if not math.isfinite(result):
            raise ValueError(tr("Valor numérico no finito"))
        return result
    if kind == "string":
        if not isinstance(value, str):
            raise ValueError(tr("Se esperaba un texto"))
        return value
    raise ValueError(tr("Tipo desconocido: {kind}", kind=kind))


_INDEXED_TEXT = re.compile(r"[\w$\]]\[")


@functools.lru_cache(maxsize=4096)
def _inside(root, relative):
    """Resolved path of an image of the project (asked at every validation and repaint)."""
    path = (Path(root) / relative).resolve()
    if not path.is_relative_to(Path(root)):
        raise ValueError(tr("La imagen debe estar dentro del proyecto"))
    return path


@dataclass
class Project:
    root: Path
    manifest: dict
    types: dict
    variables: list
    connections: list
    screens: dict
    faceplates: dict
    alarms: dict = field(default_factory=lambda: dict(categories=[], items=[], retention_days=365))
    historian: dict = field(default_factory=lambda: dict(files=[], retention_days=90))
    trends: dict = field(default_factory=dict)
    alarm_views: dict = field(default_factory=dict)

    scripts: dict = field(default_factory=dict)
    automation: dict = field(default_factory=lambda: dict(startup=[], tasks=[], timeout_seconds=10))
    libraries: dict = field(default_factory=dict)
    security: dict = field(default_factory=default_security)
    opcua_server: dict = field(default_factory=default_server)
    # Main project file inside root: "<Name>.abscada", or "project.json" for older projects.
    manifest_file: str = "project.json"
    # What this session read or wrote last (project_storage.ProjectDisk); None before that.
    disk: object = field(default=None, compare=False, repr=False)

    @property
    def manifest_path(self):
        return Path(self.root) / self.manifest_file

    @classmethod
    def load(cls, path):
        """Open a project from its .abscada file, its legacy project.json, or its folder."""
        from .project_documents import model
        from .project_storage import ProjectDisk, read_project
        revision = read_project(path)
        try:
            project = cls(revision.root, **model(revision.files, revision.manifest_file),
                          manifest_file=revision.manifest_file, disk=ProjectDisk(revision))
            project._update()
            project.validate()
        except ValueError as exc:
            document = getattr(exc, "document", None)
            if document is None:
                raise
            raise ValueError(f"{document} · {exc}") from exc
        return project

    def _update(self):
        """Bring the documents of older versions to the current form, in memory."""
        from . import faceplate_libraries, legacy_colors, recording, screen_tree
        from .project_documents import file_of
        from .project_validation import check_shapes
        from .validation import located
        check_shapes(self)
        with located(self.manifest_file):
            legacy_colors.migrate(self)
        with located(file_of("historian")):
            recording.migrate(self)
        with located("screens/"):
            screen_tree.migrate(self)
        with located(file_of("variables")):
            variable_links.migrate(self)
        with located(file_of("libraries")):
            faceplate_libraries.hydrate(self)

    def tags(self):
        """Expand structured variables into typed leaf tags.

        Linear in the number of leaves: each leaf copies only the variable's own settings,
        never its whole ``initial`` value, ``bindings`` or ``overrides``."""
        result = {}
        for variable in self.variables:
            result.update(self.tags_of(variable))
        return result

    def tags_of(self, variable):
        """The tags of one variable."""
        result = {}
        base = {key: value for key, value in variable.items() if key not in ("initial", "binding", "bindings", "overrides")}
        overrides, links = variable.get("overrides", {}), variable_links.links(variable)
        self._expand(result, variable["name"], variable["type"], variable["initial"], base, overrides, links, ())
        return result

    def _expand(self, result, name, kind, value, base, overrides, links, stack):
        if kind in PRIMITIVES:
            tag = dict(base)
            override = overrides.get(structures.relative(name), {})
            if set(override) - {"writable"}:
                raise ValueError(tr("{name}: override solo admite writable", name=name))
            tag.update(override)
            try:
                tag.update(name=name, type=kind, initial=coerce(value, kind))
            except ValueError as exc:
                raise ValueError(f"{name}: {exc}") from None
            if name in links:
                tag["binding"] = copy.deepcopy(links[name])
            result[name] = tag
            return
        item, length = structures.split_kind(kind)
        if length is not None:
            if not structures.known(kind, self.types):
                raise ValueError(tr("Tipo inválido o recursivo: {kind}", kind=kind))
            if not isinstance(value, list) or len(value) != length:
                raise ValueError(tr("{name}: el valor de un array debe ser una lista de {length} elementos", name=name, length=length))
            for index, element in zip(structures.indices(kind), value):
                self._expand(result, f"{name}[{index}]", item, element, base, overrides, links, stack)
            return
        if kind in stack or kind not in self.types:
            raise ValueError(tr("Tipo inválido o recursivo: {kind}", kind=kind))
        if not isinstance(value, dict):
            raise ValueError(tr("{name}: el valor de una estructura debe ser un objeto", name=name))
        fields = self.types[kind]
        if set(value) != set(fields):
            raise ValueError(tr("{name}: los campos no coinciden con el tipo {kind}", name=name, kind=kind))
        for field, field_type in fields.items():
            self._expand(result, f"{name}.{field}", field_type, value[field], base, overrides, links, stack + (kind,))

    def validate(self, checked=None, packed=None):
        """Raise ValueError unless every document meets every rule (see project_validation).
        ``checked``: what is known of the variables from an earlier check (Studio, between changes);
        ``packed``: the variables as they are now, as the history packs them."""
        from .project_validation import validate
        validate(self, checked, packed)

    def validate_screen(self, screen, tags=None):
        """Quick check after a change inside one screen and nowhere else (Studio, while
        drawing): the same checks as ``validate`` for that screen and for what depends on
        screens. ``validate`` still runs in full before saving and before operating. ``tags``
        are the current ones, when the caller already has them: drawing does not change them."""
        from .project_validation import validate_screen
        validate_screen(self, screen, tags)

    def binding_fits(self, source, kind, roots, references=None):
        """A faceplate parameter of ``kind`` can take ``source``.

        ``source`` is a variable path (a leaf, a whole structure or array, or a part of
        one), ``$parameter...`` of the faceplate that contains the instance, or "" for a
        parameter not assigned yet: the object can be placed first and linked later.
        """
        if not isinstance(source, str):
            return False
        if source == "":
            return True
        if source.startswith("$"):
            actual = (references or {}).get(source[1:])
        else:
            actual = structures.path_kind(self.types, roots, source)
        return structures.compatible(self.types, actual, kind)

    def _concrete(self, name, element, tags, roots, parameters, values):
        """The element with each variable index replaced by the first index (``A[Sel]`` → ``A[0]``).

        The index must be an integer variable or, inside an object, an integer ``$parameter``;
        every other check then runs on the sample path.
        """
        from .variable_references import _element_slots
        # Most elements hold no indexed path at all: a name followed by «[» can only appear
        # inside a string, so the serialised element tells it without walking it.
        try:
            if not _INDEXED_TEXT.search(json.dumps(element, ensure_ascii=False)):
                return element
        except (TypeError, ValueError):
            pass
        slots = [(container, key) for container, key in _element_slots(element)
                 if structures.index_tags(container[key])]
        if not slots:
            return element
        element = copy.deepcopy(element)
        everything = {**roots, **{"$" + key: kind for key, kind in parameters.items()}}
        for container, key in _element_slots(element):
            path = container[key]
            indices = structures.index_tags(path)
            if not indices:
                continue
            for index in indices:
                kind = values.get(index[1:]) if index.startswith("$") else tags.get(index, {}).get("type")
                if kind != "int":
                    raise ValueError(tr("{name} / {id}: el índice «{index}» de {path} debe ser una variable entera",
                                        name=name, id=element.get("id", ""), index=index, path=path))
            sample = structures.sample_path(self.types, everything, path)
            if sample is None:
                raise ValueError(tr("{name} / {id}: ruta con índice variable inválida: {path}", name=name, id=element.get("id", ""), path=path))
            container[key] = sample
        return element

    def _variable_of(self, name):
        """The variable a leaf belongs to."""
        source = next((variable for variable in self.variables if variable["name"] == structures.root(name)), None)
        if source is None or name not in self.tags_of(source):
            raise ValueError(tr("Variable inexistente: {name}", name=name))
        return source

    def set_binding(self, name, binding):
        """Configure one primitive leaf, including a field within a structure; None makes it local."""
        source = self._variable_of(name)
        if binding is not None:
            variable_links.check_link(name, binding)
        if structures.relative(name):
            bindings = source.setdefault("bindings", {})
            if binding is not None:
                bindings[name] = copy.deepcopy(binding)
            else:
                bindings.pop(name, None)
                if not bindings:
                    source.pop("bindings", None)
        elif binding is not None:
            source["binding"] = copy.deepcopy(binding)
        else:
            source.pop("binding", None)

    def configure_tag(self, name, initial, writable, binding):
        source = self._variable_of(name)
        initial = coerce(initial, self.tags_of(source)[name]["type"])
        if binding is not None:
            variable_links.check_link(name, binding)
        relative = structures.relative(name)
        if relative:
            structures.set_at(self.types, source["type"], source["initial"], structures.steps(name), initial)
            source.setdefault("overrides", {})[relative] = {"writable": writable}
        else:
            source.update(initial=initial, writable=writable)
        self.set_binding(name, binding)

    def save(self):
        """Validate and write the whole project as one revision, which is returned."""
        self.validate()
        from .project_storage import save_project
        return save_project(self)

    def asset(self, relative):
        if relative.startswith('library://'):
            from .faceplate_libraries import asset
            return asset(self, relative)
        return _inside(str(self.root), relative)

    def elements(self, screen):
        """Resolve faceplate parameter references into ordinary graphical elements."""
        return self.expand(self.screens[screen]["elements"])

    def expand(self, elements):
        """Expand a list of document elements; also used for faceplate pop-up windows.

        Objects placed inside an object are expanded in turn: their bindings may
        forward the outer object's parameters (``$motor``, ``$motor.marcha``).
        """
        from .operation_windows import resolve_popup_bindings
        from .dynamics import resolve_bindings
        for element in elements:
            if element["kind"] != "faceplate":
                yield copy.deepcopy(element)
                continue
            template = self.faceplates[element["template"]]
            sx, sy = element["w"] / template["width"], element["h"] / template["height"]
            outer = copy.deepcopy(element.get("_guards", []))
            if "background" in template:
                background = dict(id=element["id"]+".$background",kind="rectangle",x=element["x"],y=element["y"],
                    w=element["w"],h=element["h"],color=template["background"],stroke_color=template["background"],stroke_width=1,filled=True,dynamics=copy.deepcopy(element.get("dynamics",{})),visible=element.get("visible",True))
                if outer:
                    background["_guards"] = outer
                yield background
            for child in template["elements"]:
                child = resolve_bindings(child,element['bindings'])
                child['_guards']=outer+[element.get('dynamics',{})]
                if element.get('visible') is False: child['visible']=False
                child["id"] = element["id"] + "." + child["id"]
                child["x"] = element["x"] + child["x"] * sx
                child["y"] = element["y"] + child["y"] * sy
                child["w"] *= sx
                child["h"] *= sy
                if child["kind"] == "faceplate":
                    child["bindings"] = {key: structures.substitute(value, element["bindings"])
                                         for key, value in child.get("bindings", {}).items()}
                    yield from self.expand([child])
                    continue
                yield resolve_popup_bindings(child, element["bindings"])
