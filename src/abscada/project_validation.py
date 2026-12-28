"""Every rule a project must meet, by domain. No GUI dependencies.

``validate`` checks a whole project and ``validate_screen`` what an edit inside one screen can
break. Each domain first checks its document on its own (shape, names, ranges) and then
against the others (the connection of a link, the variable of an alarm, the target of a button).

Every error is a ValueError with an attribute ``document``: the file it is in.
"""
from __future__ import annotations

from . import structures
from . import variable_links
from .i18n import tr
from .project_documents import file_of
from .screen_validation import DocumentCheck, check_expanded, check_nesting
from .structures import PRIMITIVES
from .validation import filenames, located


def validate(project):
    from .faceplate_libraries import validate_links
    from .project_languages import default_language, resolved_project
    from .project_languages import validate as validate_texts, validate_codes
    check_shapes(project)
    with located(project.manifest_file):
        validate_codes(project)   # linked libraries are translated into these languages
    with located(file_of("libraries")):
        validate_links(project)
    with located(project.manifest_file):
        validate_texts(project)
    # The rest sees the texts already in the default language.
    project = resolved_project(project, default_language(project))

    _check_names(project)
    tags = _check_variables(project)
    _check_operations(project, tags)
    _check_connections(project)
    _check_links(project, tags)
    _check_startup(project)
    roots = {variable["name"]: variable["type"] for variable in project.variables}
    for attribute in ("screens", "faceplates"):
        for name in getattr(project, attribute):
            _check_document(project, tags, roots, attribute, name)
    with located("faceplates/"):
        check_nesting(project)
    for name in project.screens:
        _check_expanded(project, tags, roots, name)
    _check_display(project)
    _check_access(project)
    _check_organisation(project)


def validate_screen(project, screen, tags=None):
    """The checks of ``screen`` and of what depends on screens, for edits that touch nothing else.
    ``tags``: those of the project, if the caller has them."""
    from .project_languages import default_language, resolved_project
    from .project_languages import validate as validate_texts
    check_shapes(project, only=screen)
    with located(file_of("screens", screen)):
        validate_texts(project, only=("screens", screen))
    project = resolved_project(project, default_language(project), only=screen)
    _check_names(project)
    tags = project.tags() if tags is None else tags
    _check_startup(project)
    roots = {variable["name"]: variable["type"] for variable in project.variables}
    _check_document(project, tags, roots, "screens", screen)
    _check_expanded(project, tags, roots, screen)
    _check_display(project)
    _check_organisation(project)


# -- shape ---------------------------------------------------------------------------------------

def check_shapes(project, only=None):
    """The containers everything else takes for granted, migrations of older formats included."""
    def expect(value, kind, where=""):
        if not isinstance(value, kind):
            message = tr("se esperaba una lista") if kind is list else tr("se esperaba un objeto")
            raise ValueError(f"{where}: {message}" if where else message)

    def objects(owner, key, where="", required=False):
        """``owner[key]``, if it is there, is a list of objects."""
        if key in owner:
            expect(owner[key], list, where + key)
            for position, item in enumerate(owner[key], 1):
                expect(item, dict, f"{where}{key} {position}")
        elif required:
            raise ValueError(tr("falta «{key}»", key=key))

    def graphics(attribute, name):
        with located(file_of(attribute, name)):
            document = getattr(project, attribute)[name]
            expect(document, dict)
            objects(document, "elements", required=True)

    if only is not None:
        graphics("screens", only)
        return
    with located(project.manifest_file):
        expect(project.manifest, dict)
    for attribute in ("types", "alarms", "historian", "trends", "alarm_views", "automation"):
        with located(file_of(attribute)):
            expect(getattr(project, attribute), dict)
    for attribute in ("variables", "connections"):
        with located(file_of(attribute)):
            objects(vars(project), attribute)
    for attribute, keys in (("alarms", ("categories", "items")), ("historian", ("files", "tags")), ("automation", ("tasks",))):
        with located(file_of(attribute)):
            for key in keys:
                objects(getattr(project, attribute), key, required=attribute == "alarms")
    for attribute, keys in (("trends", ("axes", "curves")), ("alarm_views", ())):
        with located(file_of(attribute)):
            for name, view in getattr(project, attribute).items():
                expect(view, dict, name)
                for key in keys:
                    objects(view, key, name + " / ")
    for attribute in ("screens", "faceplates"):
        expect(getattr(project, attribute), dict)
        for name in getattr(project, attribute):
            graphics(attribute, name)


# -- variables and connections -------------------------------------------------------------------

def _check_names(project):
    for attribute in ("screens", "faceplates", "scripts"):
        with located(attribute + "/"):
            filenames(getattr(project, attribute))
    with located(project.manifest_file):
        if not isinstance(project.manifest.get("name"), str) or not project.manifest["name"]:
            raise ValueError(tr("El proyecto necesita un nombre"))
    with located(file_of("variables")) as place:
        names = []
        for position, variable in enumerate(project.variables, 1):
            place.item = f"variables {position}"
            names.append(variable["name"])
        if any(not structures.valid_name(name) for name in names) or len(names) != len(set(names)):
            raise ValueError(tr("Nombres de variables vacíos, duplicados o con puntos"))
    with located(file_of("types")):
        structures.check_definitions(project.types)


def _check_variables(project):
    """Each variable on its own; returns the expanded tags."""
    with located(file_of("variables")) as place:
        for variable in project.variables:
            place.item = variable["name"]
            for key in ("type", "initial"):
                if key not in variable:
                    raise ValueError(tr("{name}: falta «{key}»", name=variable["name"], key=key))
            if not isinstance(variable["type"], str) or not structures.known(variable["type"], project.types):
                raise ValueError(tr("Tipo inválido o recursivo: {kind}", kind=variable["type"]))
            variable_links.check(variable)
            overrides = variable.get("overrides", {})
            if not isinstance(overrides, dict) or not all(isinstance(value, dict) for value in overrides.values()):
                raise ValueError(tr("{name}: «overrides» debe ser un objeto con los ajustes de cada campo", name=variable["name"]))
        place.item = ""
        tags = project.tags()
        for variable in project.variables:
            # Links and overrides of fields that no longer exist would come back with an old
            # address if a field with that name were created again.
            place.item = name = variable["name"]
            orphans = [key for key in variable.get("bindings", {}) if key not in tags or structures.root(key) != name]
            orphans += [key for key in variable.get("overrides", {}) if structures.join(name, key) not in tags]
            if orphans:
                raise ValueError(tr("{name}: enlaces o ajustes de campos inexistentes: {fields}", name=name, fields=", ".join(orphans)))
    return tags


def _check_connections(project):
    from .connectors import REGISTRY, definition
    with located(file_of("connections")) as place:
        if len({connection["id"] for connection in project.connections}) != len(project.connections):
            raise ValueError(tr("Conexiones duplicadas"))
        for connection in project.connections:
            if not isinstance(connection["id"], str) or not connection["id"].strip():
                raise ValueError(tr("Las conexiones necesitan un nombre"))
            place.item = connection["id"]
            if connection.get("protocol") not in REGISTRY:
                raise ValueError(tr("Protocolo desconocido: {get}", get=connection.get('protocol')))
            cycle = connection.get("poll_ms", 250)
            if isinstance(cycle, bool) or not isinstance(cycle, int) or not 50 <= cycle <= 60000:
                raise ValueError(tr("poll_ms debe estar entre 50 y 60000"))
            definition(connection["protocol"]).validate_connection(connection)


def _check_links(project, tags):
    """Links of the variables against the connections they name."""
    from .connectors import definition
    protocols = {connection["id"]: definition(connection["protocol"]) for connection in project.connections}
    with located(file_of("variables")) as place:
        for name, tag in tags.items():
            place.item = name
            writable = tag.get("writable", False)
            if not isinstance(writable, bool):
                raise ValueError(tr("{name}: writable debe ser booleano", name=name))
            if "binding" not in tag:
                continue
            link = tag["binding"]
            if link["connection"] not in protocols:
                raise ValueError(tr("{name}: conexión inexistente", name=name))
            protocol = protocols[link["connection"]]
            if link.get("version", 1) != protocol.version:
                raise ValueError(tr("{name}: versión de enlace no soportada", name=name))
            variable_links.check_address(name, protocol, link, tag["type"], writable)


# -- the other domains ---------------------------------------------------------------------------

def _check_operations(project, tags):
    from .operational_config import OPERATIONS
    for attribute, check in OPERATIONS:
        with located(file_of(attribute)):
            check(project, tags)


def _check_startup(project):
    with located(project.manifest_file):
        if not project.screens or project.manifest.get("startup_screen") not in project.screens:
            raise ValueError(tr("Pantalla inicial inexistente"))


def _check_document(project, tags, roots, attribute, name):
    """A screen or library object as it is written."""
    with located(file_of(attribute, name)) as place:
        DocumentCheck(project, tags, roots, attribute, name).check(place)


def _check_expanded(project, tags, roots, name):
    """A screen with the elements of its library objects in place."""
    with located(file_of("screens", name)):
        check_expanded(project, tags, roots, name)


def _check_display(project):
    from .operation_windows import validate_display
    with located(project.manifest_file):
        validate_display(project)


def _check_access(project):
    from .opcua_server import validate_server
    from .security import validate_security
    with located(file_of("security")):
        validate_security(project.security)
    with located(file_of("opcua_server")):
        validate_server(project.opcua_server)


def _check_organisation(project):
    """Layouts, folders, settings of new screens and scripts: what relates several documents."""
    from .screen_layouts import validate_layouts
    from .screen_tree import validate_folders
    from .scripting import validate_scripts
    with located("screens/"):
        validate_layouts(project)
    with located(project.manifest_file):
        validate_folders(project)
        defaults = project.manifest.get("screen_defaults", {})
        if not isinstance(defaults, dict) or set(defaults) - {"width", "height"}:
            raise ValueError(tr("screen_defaults admite width y height"))
        for value in defaults.values():
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10000:
                raise ValueError(tr("El tamaño de las pantallas nuevas debe estar entre 1 y 10000 px"))
    with located(file_of("automation")):
        validate_scripts(project)
