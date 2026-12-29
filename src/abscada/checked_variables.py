"""What is known of each variable: its expanded tags and that it meets its rules. No Qt.

Expanding and checking a variable depends only on the variable itself, on the data types and, for
its links, on the connections. ``CheckedVariables`` keeps the result under the exact content of
the variable, so a change in one of 10 000 variables expands and checks that one. There is nothing
to invalidate: a variable with other content is another entry, and other types or connections
start again. ``project_validation`` always works with one of these; it is empty when a project is
opened, saved or operated, and Studio keeps the same one between changes.
"""
from . import structures, variable_links
from .history import pack
from .i18n import tr


def check_shape(variable, types):
    """The rules of a variable that can be told without expanding it."""
    name = variable["name"]
    if not structures.valid_name(name):
        raise ValueError(tr("Nombres de variables vacíos, duplicados o con puntos"))
    for key in ("type", "initial"):
        if key not in variable:
            raise ValueError(tr("{name}: falta «{key}»", name=name, key=key))
    if not isinstance(variable["type"], str) or not structures.known(variable["type"], types):
        raise ValueError(tr("Tipo inválido o recursivo: {kind}", kind=variable["type"]))
    variable_links.check(variable)
    overrides = variable.get("overrides", {})
    if not isinstance(overrides, dict) or not all(isinstance(value, dict) for value in overrides.values()):
        raise ValueError(tr("{name}: «overrides» debe ser un objeto con los ajustes de cada campo", name=name))


def check_fields(variable, tags):
    """Links and overrides of fields that no longer exist would come back with an old address if a
    field with that name were created again."""
    name = variable["name"]
    orphans = [key for key in variable.get("bindings", {}) if key not in tags]
    orphans += [key for key in variable.get("overrides", {}) if structures.join(name, key) not in tags]
    if orphans:
        raise ValueError(tr("{name}: enlaces o ajustes de campos inexistentes: {fields}", name=name, fields=", ".join(orphans)))


def check_link(name, tag, protocols):
    """The link of a tag against the connection it names. ``protocols``: {connection: definition}."""
    writable = tag.get("writable", False)
    if not isinstance(writable, bool):
        raise ValueError(tr("{name}: writable debe ser booleano", name=name))
    if "binding" not in tag:
        return
    link = tag["binding"]
    if link["connection"] not in protocols:
        raise ValueError(tr("{name}: conexión inexistente", name=name))
    protocol = protocols[link["connection"]]
    if link.get("version", 1) != protocol.version:
        raise ValueError(tr("{name}: versión de enlace no soportada", name=name))
    variable_links.check_address(name, protocol, link, tag["type"], writable)


class Known:
    __slots__ = ("tags", "own", "links")

    def __init__(self, tags):
        self.tags = tags
        self.own = self.links = False      # which of its rules are known to be met


class CheckedVariables:
    def __init__(self):
        self._known = {}
        self._types = self._connections = None

    def _entries(self, project, place=None, packed=None, own=False):
        """What is known of each variable, in their order, expanding the ones that are new."""
        if packed is None or len(packed) != len(project.variables):
            packed = [self._packed(variable) for variable in project.variables]
        types = pack(project.types)
        if types != self._types:
            self._known, self._types = {}, types
        before, known, entries = self._known, {}, []
        for variable, key in zip(project.variables, packed):
            entry = before.get(key)
            if place is not None and (entry is None or not entry.own):
                place.item = variable["name"]
            if own and (entry is None or not entry.own):
                check_shape(variable, project.types)
            if entry is None:
                entry = Known(project.tags_of(variable))
            if own and not entry.own:
                check_fields(variable, entry.tags)
                entry.own = True
            if key is not None:
                known[key] = entry
            entries.append(entry)
        self._known = known                # only what the project has now is kept
        return entries

    @staticmethod
    def _packed(variable):
        try:
            return pack(variable)
        except ValueError:
            return None                    # not plain data: its own rules say what is wrong

    @staticmethod
    def merged(entries):
        """Every leaf by its path, as ``Project.tags``. Read it, do not change it."""
        result = {}
        for entry in entries:
            result.update(entry.tags)
        return result

    def tags(self, project):
        return self.merged(self._entries(project))

    def check(self, project, place, packed=None):
        """The rules of each variable on its own; returns what is known of them. ``place`` (see
        ``validation.located``) is told which one is being checked. ``packed``: the variables as
        ``history.pack`` gives them, if the caller has them."""
        return self._entries(project, place, packed, own=True)

    def check_links(self, entries, project, protocols, place):
        """The links of ``entries`` (just returned by ``check``) against the connections."""
        connections = pack(project.connections)
        if connections != self._connections:
            self._connections = connections
            for entry in entries:
                entry.links = False
        for entry in entries:
            if not entry.links:
                for name, tag in entry.tags.items():
                    place.item = name
                    check_link(name, tag, protocols)
                entry.links = True
