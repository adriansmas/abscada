"""The variables of a project as a table: one row per variable and per field. No Qt.

``export`` writes the table and ``Importer.plan`` reads one: it works out what every row would do
and what is wrong in which cell, without touching the project. ``Plan.apply`` does all of it.
The table is text and the columns are free: only the ones it has are taken into account.

Columns
    A column is a key of ``FIXED`` or ``link.<field>``, a binding field of some protocol. The cell
    «address» stands for the fields that ``ProtocolDefinition.notation`` says; everything else is
    asked to the definition of each protocol, so a new one needs nothing here.

Rows
    ``Level`` is a variable. A structure or an array has a row with its type and then one per
    simple field, by its full path (``Pump1.temps[2]``), with its own link.

What a cell means
    - A column that is not in the table does not change anything of the existing variables.
    - An empty cell is the usual value: local, read only, not recorded, 0 or empty. In a field,
      an empty «writable» means the same as its variable.
    - The type may also be the one of the PLC (``DINT``): it says the encoding too.
"""
from __future__ import annotations

import copy
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache

from . import i18n, recording, structures, variable_links
from .i18n import N_, tr
from .project import coerce
from .project_languages import default_language, edited, resolve
from .structures import DEFAULTS, PRIMITIVES

# Title of each column (what is exported) and other titles recognised when importing.
FIXED = {
    "name": (N_("Nombre"), "variable tag etiqueta name signal señal symbol símbolo path ruta"),
    "type": (N_("Tipo"), "type|data type|datatype|tipo de dato|tipo de datos|formato|format"),
    "initial": (N_("Valor inicial"), "inicial|initial|initial value|valor|value|default|start value|valor de arranque"),
    "folder": (N_("Carpeta"), "folder|grupo|group"),
    "connection": (N_("Conexión"), "connection|plc|equipo|device|dispositivo"),
    "address": (N_("Dirección PLC"), "dirección|address|plc address|logical address|dirección lógica|registro modbus|register"),
    "writable": (N_("Escritura"), "escribible|writable|write|acceso|access|permitir escritura"),
    "recording": (N_("Registro histórico"), "registro|histórico|record|recording|log|archivo|historian|fichero"),
    "description": (N_("Descripción"), "description|comentario|comment|observaciones|notas"),
}
FIXED = {key: (title, words.split("|") if "|" in words else words.split()) for key, (title, words) in FIXED.items()}
LINK = "link."
# Order of four bytes in one column: Modbus names it with the word order too.
EXTRA_TITLES = {"byte_order": ("orden", "order", "endianness")}
YES = {"si", "yes", "y", "s", "true", "verdadero", "1", "x", "rw", "r w", "lectura escritura", "read write", "lectura y escritura"}
NO = {"no", "n", "false", "falso", "0", "r", "ro", "solo lectura", "read only", "lectura", "read"}
KIND_NAMES = {"bool": {"bool", "boolean", "booleano", "digital"},
              "int": {"int", "integer", "entero", "word", "dword", "uint", "dint", "udint", "sint", "usint", "byte", "lint", "ulint"},
              "float": {"float", "real", "lreal", "double", "flotante", "decimal", "analog", "analogico"},
              "string": {"string", "text", "texto", "cadena"}}
ERROR, WARNING = "error", "warning"
NEW, UPDATE, SAME, SKIPPED, BLANK = "new", "update", "same", "skipped", "blank"


def fold(text):
    """Titles and words without accents, capitals or punctuation."""
    text = unicodedata.normalize("NFKD", text)
    return " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in text if not unicodedata.combining(c)).casefold()))


def definitions():
    from .connectors import REGISTRY
    return [factory.definition for factory in REGISTRY.values()]


def choices(column, project):
    """Usual texts for the cells of a column, for the editors: the options of its field, or what the
    project has. Empty if anything may be written."""
    if column == "type":
        return [*sorted(PRIMITIVES), *project.types]
    if column == "connection":
        return [connection["id"] for connection in project.connections]
    if column == "recording":
        return [file["id"] for file in recording.files(project)]
    if column == "writable":
        return [yes_no(True), yes_no(False)]
    if column == "folder":
        from .screen_tree import folders
        return folders(project, "variables")
    from .connectors import definition
    result, key = {}, column.removeprefix(LINK)
    for spec in {connection["protocol"]: definition(connection["protocol"]) for connection in project.connections}.values():
        for f in spec.binding_fields:
            if f.key == key:
                # When one text settles several fields it is the one that says it all («CDAB»).
                several = [text for text, found in spec.synonyms.get(key, {}).items() if len(found) > 1]
                result.update(dict.fromkeys(several or [str(value) for value, _ in f.options()]))
    return list(result)


def settled_by(column, text, project):
    """Other columns that the text of this one already decides («CDAB» in the order of bytes)."""
    from .connectors import definition
    key = column.removeprefix(LINK)
    found = [definition(c["protocol"]).synonyms.get(key, {}).get(text.strip().upper(), {}) for c in project.connections]
    return {LINK + other for several in found for other in several} - {column}


def title(column):
    """How a column is called, in the language of the application."""
    if column in FIXED:
        return tr(FIXED[column][0])
    key = column.removeprefix(LINK)
    return next((f.label for spec in definitions() for f in spec.binding_fields if f.key == key), key)


def columns():
    """Every column a table may have now, in order."""
    keys = dict.fromkeys(LINK + f.key for spec in definitions() for f in spec.binding_fields)
    return [*FIXED, *keys]


@lru_cache(maxsize=1)
def _catalogs():
    return [i18n.load_catalog(code) for code in i18n.LANGUAGES if code != i18n.SOURCE]


def _translations(text):
    """The text in every language of the application, whichever it is now."""
    found = {text}
    for catalog in _catalogs():
        if text in catalog:
            found.add(catalog[text])
        found.update(source for source, translated in catalog.items() if translated == text)
    return found


@lru_cache(maxsize=1)
def _titles(protocols):
    result = {}
    for column, (source, words) in FIXED.items():
        for word in (*_translations(source), column, *words):
            result.setdefault(fold(word), column)
    for spec in protocols:
        for f in spec.binding_fields:
            for word in (*_translations(f.label), f.key, *EXTRA_TITLES.get(f.key, ())):
                result.setdefault(fold(word), LINK + f.key)
    return result


def titles():
    """{folded title: column} of everything recognised in the first row of a table."""
    from .connectors import REGISTRY
    return _titles(tuple(_Fields(f.definition.binding_fields) for f in REGISTRY.values()))


@dataclass(frozen=True)
class _Fields:
    """The part of a ProtocolDefinition that the titles depend on (the whole one has no hash)."""
    binding_fields: tuple


# --- values as text ---------------------------------------------------------------------------------

_INTEGER = re.compile(r"[+-]?[0-9]+")


def number(text, kind, decimal="."):
    """An int or a float; thousands separators are refused: «1.234» may be two different numbers."""
    text = text.strip()
    if kind == "int" and _INTEGER.fullmatch(text):
        return int(text)
    mark = re.escape(decimal)
    if not re.fullmatch(rf"[+-]?(?:[0-9]+(?:{mark}[0-9]*)?|{mark}[0-9]+)(?:[eE][+-]?[0-9]+)?", text):
        other = "." if decimal == "," else ","
        if other in text:
            raise ValueError(tr("«{text}»: en esta tabla el decimal es «{decimal}» y no se admiten separadores de miles", text=text, decimal=decimal))
        raise ValueError(tr("«{text}» no es un número", text=text))
    return coerce(text.replace(decimal, "."), kind)


def boolean(text):
    word = fold(text)
    if word in YES or word in NO:
        return word in YES
    raise ValueError(tr("«{text}»: escribe sí o no", text=text))


def value_text(value, kind, decimal="."):
    if kind == "bool":
        return "true" if value else "false"
    if kind == "float":
        return repr(float(value)).replace(".", decimal)
    return str(value)


def read_value(text, kind, decimal="."):
    if kind == "string":
        return text
    if not text.strip():
        return DEFAULTS[kind]
    return boolean(text) if kind == "bool" else number(text, kind, decimal)


def yes_no(value):
    return "" if value is None else tr("Sí") if value else tr("No")


# --- the table ----------------------------------------------------------------------------------------

@dataclass
class Table:
    """Text cells. ``columns`` has the key of each one, or "" if it is not used; ``titles`` how the
    source called it. Every row has a cell per column."""
    columns: list = field(default_factory=list)
    titles: list = field(default_factory=list)
    rows: list = field(default_factory=list)       # tuples of texts

    def copy(self):
        return Table(list(self.columns), list(self.titles), list(self.rows))

    def place(self, column):
        """Position of a column; it is added, empty, if the table does not have it."""
        if column not in self.columns:
            self.columns.append(column)
            self.titles.append(title(column))
            self.rows = [row + ("",) for row in self.rows]
        return self.columns.index(column)

    def assign(self, position, column):
        """Say what a column of the source is. Two columns cannot be the same thing."""
        if column and column in self.columns:
            self.columns[self.columns.index(column)] = ""
        self.columns[position] = column

    def set(self, changes):
        """``{(row, position): text}``"""
        touched = {}
        for (row, position), text in changes.items():
            touched.setdefault(row, list(self.rows[row]))[position] = text
        for row, cells in touched.items():
            self.rows[row] = tuple(cells)


def recognised(text):
    """Whether a cell is the title of a column."""
    return fold(text) in titles()


def table_of(rows, connections=(), titled=None):
    """Rows of text as a Table. ``titled`` says whether the first one has the titles; None: it does
    if one of them is that of the name."""
    rows = [row for row in rows if any(cell.strip() for cell in row)]
    if not rows:
        return Table()
    width = max(map(len, rows))
    rows = [tuple(row) + ("",) * (width - len(row)) for row in rows]
    known, columns = titles(), []
    for cell in rows[0]:
        column = known.get(fold(cell), "")
        columns.append(column if column not in columns else "")
    if titled or titled is None and "name" in columns:
        return Table(columns, [cell.strip() for cell in rows[0]], rows[1:])
    # Without titles only what cannot be anything else is guessed; the rest is for the user.
    columns, ids = [""] * width, {connection["id"].casefold() for connection in connections}
    kinds = {name for names in KIND_NAMES.values() for name in names}
    for position in range(width):
        cells = {row[position].strip().casefold() for row in rows} - {""}
        guess = "name" if position == 0 else "type" if cells and cells <= kinds else "connection" if cells and cells <= ids else ""
        columns[position] = guess if guess not in columns else ""
    return Table(columns, [tr("Columna {number}", number=i + 1) for i in range(width)], rows)


def detect_decimal(table):
    """The decimal mark of the numbers of the table: a comma only if some number has one."""
    if "initial" not in table.columns:
        return "."
    initial = table.columns.index("initial")
    kind = table.columns.index("type") if "type" in table.columns else None
    for row in table.rows:
        if (kind is None or fold(row[kind]) not in KIND_NAMES["string"]) and re.fullmatch(r"\s*[+-]?[0-9]*,[0-9]+(?:[eE][+-]?[0-9]+)?\s*", row[initial]):
            return ","
    return "."


# --- the state of a variable or field ---------------------------------------------------------------

@dataclass(frozen=True)
class State:
    """What the table says of a simple variable or field, or of a structure (``kind`` only)."""
    kind: str
    initial: object = None
    connection: str = ""
    address: tuple | None = None      # sorted (field, value) pairs, complete and valid
    writable: bool | None = None      # None in a field: the same as its variable
    recording: str = ""
    folder: str = ""
    description: str = ""


class Reader:
    """The variables of a project as States and as texts."""
    def __init__(self, project):
        from .connectors import definition
        self.project = project
        self.protocols = {c["id"]: definition(c["protocol"]) for c in project.connections}
        self.variables = {v["name"]: v for v in project.variables}
        self.tags = project.tags()
        self.files = {file["id"]: file for file in recording.files(project)}
        self.recorded = recording.assignments(project)
        self.states = {}

    def state(self, path):
        """The State of a variable or field; None if there is none."""
        if path not in self.states:
            self.states[path] = self._state(path)
        return self.states[path]

    def _state(self, path):
        variable = self.variables.get(path)
        tag = self.tags.get(path)
        if variable is None and tag is None:
            return None
        whole = {}
        if variable is not None:
            whole = dict(folder=variable.get("folder", ""), writable=variable.get("writable", False),
                         description=resolve(variable.get("description", ""), default_language(self.project), default_language(self.project)))
        if tag is None:
            return State(variable["type"], **whole)
        link, address = tag.get("binding"), None
        if link:
            address = tuple(sorted(self.protocols[link["connection"]].validate_binding(link["address"], tag["type"], False).items()))
        if variable is None:
            owner = self.variables[structures.root(path)]
            whole = dict(writable=owner.get("overrides", {}).get(structures.relative(path), {}).get("writable"))
        return State(tag["type"], tag["initial"], link["connection"] if link else "", address,
                     recording=self.recorded.get(path, ""), **whole)

    def texts(self, state, decimal="."):
        """{column: text} of a state, as it is exported."""
        result = {"type": state.kind, "folder": state.folder, "connection": state.connection, "writable": yes_no(state.writable),
                  "recording": state.recording, "description": state.description, "initial": "", "address": ""}
        if state.kind in PRIMITIVES:
            result["initial"] = value_text(state.initial, state.kind, decimal)
        if state.address is not None:
            address, notation = dict(state.address), self.protocols[state.connection].notation
            if notation:
                result["address"] = notation.write(address, state.kind)
            result.update({LINK + key: str(value) for key, value in address.items() if not notation or key not in notation.keys})
        return result

    def rows(self):
        """The path of every row of the project, in order."""
        by_root = {}
        for path in self.tags:
            by_root.setdefault(structures.root(path), []).append(path)
        for name, variable in self.variables.items():
            yield name
            if variable["type"] not in PRIMITIVES:
                yield from by_root.get(name, ())


def export(project, decimal="."):
    """Every variable of the project as a Table that ``Importer`` reads back without differences."""
    reader = Reader(project)
    protocols = [reader.protocols[c["id"]] for c in project.connections]
    links = dict.fromkeys(LINK + f.key for spec in protocols for f in spec.binding_fields
                          if not spec.notation or f.key not in spec.notation.keys)
    result = Table([*FIXED, *links])
    # A title may be the same in two protocols for different things: the key tells them apart.
    names = [title(column) for column in result.columns]
    known = titles()
    result.titles = [name if known.get(fold(name)) == column else column.removeprefix(LINK) for name, column in zip(names, result.columns)]
    for path in reader.rows():
        texts = reader.texts(reader.state(path), decimal)
        result.rows.append(tuple(path if column == "name" else texts.get(column, "") for column in result.columns))
    return result


# --- importing ----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Issue:
    level: str
    column: str
    text: str


@dataclass
class Row:
    """What one row does. ``changes`` has {column: (text before, text after)}; ``shown`` the text of
    what an empty cell means here."""
    path: str = ""
    status: str = BLANK
    issues: list = field(default_factory=list)
    changes: dict = field(default_factory=dict)
    shown: dict = field(default_factory=dict)
    kind: str | None = None    # of a field, although the row has errors
    state: State | None = None
    extent: object = None
    reset: bool = False        # its variable changes of type: nothing of the old one stays

    @property
    def failed(self):
        return any(issue.level == ERROR for issue in self.issues)


@dataclass
class _Leaf:
    """The part of a Row that depends on its own cells only: kept while they do not change."""
    state: State | None
    issues: tuple
    shown: dict
    extent: object
    assumed: tuple


class Importer:
    """Reads tables against one state of the project, which must not change meanwhile."""
    def __init__(self, project):
        self.project = project
        self.reader = Reader(project)
        from .screen_tree import folders
        self.folders = {path.casefold(): path for path in folders(project, "variables")}
        self.connections = {}
        for identifier in self.reader.protocols:
            self.connections.setdefault(identifier.casefold(), []).append(identifier)
        self.recordings = {}
        for identifier, file in self.reader.files.items():
            name = resolve(file.get("name", ""), default_language(project), default_language(project))
            self.recordings.setdefault(name.casefold(), []).append(identifier)
        self._memory = {}
        self._extents = None

    # --- one row ----------------------------------------------------------------------------------------

    def connection(self, text):
        text = text.strip()
        if not text or text in self.reader.protocols:
            return text
        found = self.connections.get(text.casefold(), [])
        if len(found) != 1:
            raise ValueError(tr("No existe la conexión «{name}»", name=text))
        return found[0]

    def recording(self, text):
        text = text.strip()
        if not text or text in self.reader.files:
            return text
        found = self.recordings.get(text.casefold(), [])
        if len(found) != 1:
            raise ValueError(tr("No existe el registro «{name}»", name=text) if not found else
                             tr("Hay varios registros llamados «{name}»: escribe el identificador", name=text))
        return found[0]

    def folder(self, text):
        from .screen_tree import clean_folder
        path = clean_folder(text)
        return self.folders.get(path.casefold(), path)

    def kind(self, text, spec):
        """``(kind, link fields)`` of a type cell: a type of the project, or one of the PLC."""
        text = text.strip()
        if structures.known(text, self.project.types):
            return text, {}
        if spec is not None:
            for f in spec.binding_fields:
                for value, label, kinds in f.choices:
                    if len(kinds) == 1 and text.casefold() in (str(value).casefold(), label.casefold()):
                        return kinds[0], {f.key: value}
                found = spec.synonyms.get(f.key, {}).get(text.upper())
                if found:
                    kinds = next((kinds for value, _, kinds in f.choices if value == found.get(f.key)), ())
                    if len(kinds) == 1:
                        return kinds[0], dict(found)
        for kind, names in KIND_NAMES.items():
            if fold(text) in names:
                return kind, {}
        raise ValueError(tr("Tipo desconocido: {kind}", kind=text))

    @staticmethod
    def infer(cells, spec):
        """The only type compatible with the options of the link that are written; None if several."""
        kinds, given = set(PRIMITIVES), False
        for f in spec.binding_fields if spec else ():
            text = cells.get(LINK + f.key, "").strip()
            if text and any(options for _, _, options in f.choices):
                def fits(kind):
                    if text.upper() in spec.synonyms.get(f.key, {}):
                        value = spec.synonyms[f.key][text.upper()].get(f.key)
                        return value in [option for option, _ in f.options(kind)]
                    try:
                        f.parse(text, kind)
                        return True
                    except ValueError:
                        return False
                kinds, given = {kind for kind in kinds if fits(kind)}, True
        return next(iter(kinds)) if given and len(kinds) == 1 else None

    def link(self, spec, kind, cells, typed, base, issue, assumed):
        """The complete address that the cells describe; None if something is wrong with it.
        ``base`` is the present one, for what the table does not have a column for."""
        if not spec.supports_type(kind):
            issue(ERROR, "connection", tr("{label}: tipo SCADA no soportado: {kind}", label=spec.label, kind=kind))
            return None
        fields = {f.key: f for f in spec.fields_for(kind)}
        notation, address, wrong = spec.notation, {}, False
        written = notation.keys if notation else frozenset()

        def put(key, value, column):
            nonlocal wrong
            if key not in fields:
                issue(ERROR, column, tr("«{value}» no corresponde a una variable {kind}", value=value, kind=kind)); wrong = True
            elif address.setdefault(key, value) != value:
                issue(ERROR, column, tr("«{value}» no coincide con el resto de la fila, que indica «{other}»", value=value, other=address[key])); wrong = True

        text = cells.get("address", "")
        if text.strip():
            if notation is None:
                issue(ERROR, "address", tr("{label} no usa esta columna: indica {fields}", label=spec.label, fields=", ".join(f.label for f in fields.values())))
                return None
            try:
                for key, value in notation.read(text, kind).items():
                    fields[key].validate(value, kind) if key in fields else None
                    put(key, value, "address")
            except ValueError as exc:
                issue(ERROR, "address", str(exc)); return None
        for key, value in typed.items():
            put(key, value, "type")
        every = {f.key: f for f in spec.binding_fields}
        for column, text in cells.items():
            if not column.startswith(LINK) or not text.strip():
                continue
            key = column.removeprefix(LINK)
            if key not in fields:
                issue(WARNING, column, tr("No se usa en una variable {kind}", kind=kind) if key in every else tr("{label} no lo usa", label=spec.label))
                continue
            try:
                value = fields[key].parse(text, kind)
            except ValueError as exc:
                several = spec.synonyms.get(key, {}).get(text.strip().upper())
                if several is None:
                    issue(ERROR, column, str(exc)); wrong = True
                    continue
                for other, value in several.items():
                    put(other, value, column)
                continue
            put(key, value, column)
        if wrong:
            return None
        if base:
            for key, value in base.items():
                if key in fields and key not in address and LINK + key not in cells and not (key in written and "address" in cells):
                    address[key] = value
        # What tells the data apart has to be written. The rest has a usual value, which is said.
        missing = [f.label for f in fields.values() if f.key not in address and not f.choices and not f.optional
                   and (f.key in written or isinstance(f.default, str))]
        if missing:
            issue(ERROR, "address" if written else LINK + next(f.key for f in fields.values() if f.label in missing),
                  tr("Falta la dirección: {fields}", fields=", ".join(missing)))
            return None
        for f in fields.values():
            if f.key not in address:
                options = [value for value, _ in f.options(kind)]
                address[f.key] = f.usual(kind)
                if len(options) > 1 and any(kinds for _, _, kinds in f.choices) or not options and isinstance(f.default, int):
                    assumed.append((LINK + f.key, f.label, str(address[f.key])))
        for f in fields.values():
            try:
                f.validate(address[f.key], kind)
            except ValueError as exc:
                issue(ERROR, LINK + f.key, str(exc)); wrong = True
        if wrong:
            return None
        try:
            spec.check_binding(address, kind, False)
        except ValueError as exc:
            issue(ERROR, "address", str(exc))
            return None
        return address

    def leaf(self, cells, kind, base, field_of):
        """A simple variable, or a field of a structure (``field_of``). ``kind`` None: the row says it."""
        issues, assumed, spec = [], [], None

        def issue(level, column, text):
            issues.append(Issue(level, column, text))

        def value(column, read, otherwise):
            """The cell read; without it, or if it is wrong, ``otherwise``."""
            if column not in cells:
                return otherwise
            try:
                return read(cells[column])
            except ValueError as exc:
                issue(ERROR, column, str(exc))
                return otherwise

        connection = value("connection", self.connection, base.connection if base else "")
        spec = self.reader.protocols.get(connection)
        typed, written = {}, cells.get("type", "")
        if written.strip():
            found, typed = value("type", lambda text: self.kind(text, spec), (None, {}))
            if kind is not None and found is not None and found != kind:
                issue(ERROR, "type", tr("Este campo es {kind}", kind=kind))
            kind = kind or found
        elif kind is None:
            kind = base.kind if base else self.infer(cells, spec)
            if kind is None:
                issue(ERROR, "type", tr("Falta el tipo"))
        if kind is None:
            return _Leaf(None, tuple(issues), {}, None, ())
        if base is not None and base.kind != kind:     # the value and the address were of the other type
            base = State(kind, DEFAULTS[kind], writable=base.writable, recording=base.recording, folder=base.folder, description=base.description)
            if "connection" not in cells:
                connection, spec = "", None
        initial = value("initial", lambda text: read_value(text, kind, self.decimal), base.initial if base else DEFAULTS[kind])
        writable = value("writable", lambda text: boolean(text) if text.strip() else None, base.writable if base else None)
        if writable is None and field_of is None:
            writable = False
        address = None
        failed = any(i.level == ERROR for i in issues)
        if spec is not None:
            present = dict(base.address) if base and base.address is not None and base.connection == connection else None
            address = self.link(spec, kind, cells, typed, present, issue, assumed)
            effective = writable if writable is not None else field_of
            if address is not None and effective:
                try:
                    spec.check_binding(address, kind, True)
                except ValueError as exc:
                    issue(ERROR, "writable", str(exc))
        elif not failed:
            for column, text in cells.items():
                if (column == "address" or column.startswith(LINK)) and text.strip():
                    issue(ERROR, "connection", tr("Hay dirección, pero falta la conexión"))
                    break
        record = value("recording", self.recording, base.recording if base else "")
        folder = description = ""
        if field_of is None:
            folder = value("folder", self.folder, base.folder if base else "")
            description = cells.get("description", base.description if base else "")
        else:
            for column in ("folder", "description"):
                if cells.get(column, "").strip():
                    issue(WARNING, column, tr("No se usa: va en la fila de la variable entera"))
        for column, label, text in assumed:
            if column in cells:
                issue(WARNING, column, tr("Sin indicar: se usa {value}", value=text))
        if any(i.level == ERROR for i in issues):
            return _Leaf(None, tuple(issues), {}, None, ())
        state = State(kind, initial, connection, None if address is None else tuple(sorted(address.items())), writable, record, folder, description)
        shown = self.reader.texts(state, self.decimal)
        extent = None
        if address is not None:
            shown.update({LINK + key: str(v) for key, v in address.items()})
            extent = self.extent(connection, address, kind)
        return _Leaf(state, tuple(issues), shown, extent, tuple(a for a in assumed if a[0] not in cells))

    def format_of(self, row, cells, spec):
        """``(kind, options of the link that the row says)``, although its address is missing."""
        if row.state is not None and row.state.address is not None and self.reader.protocols[row.state.connection] is spec:
            kind, own = row.state.kind, dict(row.state.address)
            return kind, {f.key: own[f.key] for f in spec.fields_for(kind) if f.choices and f.key in own}
        kind, own = row.kind, {}
        if cells.get("type", "").strip():
            found, own = self.kind(cells["type"], spec)
            kind = kind or found
        kind = kind or self.infer(cells, spec)
        if kind is None:
            raise ValueError(tr("Falta el tipo"))
        for f in spec.fields_for(kind):
            text = cells.get(LINK + f.key, "")
            if f.choices and text.strip():
                several = spec.synonyms.get(f.key, {}).get(text.strip().upper())
                own.update(several or {f.key: f.parse(text, kind)})
        return kind, own

    def extent(self, connection, address, kind):
        spec = self.reader.protocols[connection]
        return spec.extent(address, kind) if spec.extent else None

    def head(self, cells, kind, base):
        """The row of a whole structure or array."""
        issues = []
        for column, text in cells.items():
            if text.strip() and column not in ("name", "type", "folder", "writable", "description"):
                issues.append(Issue(ERROR, column, tr("No se indica en la variable entera, sino en la fila de cada campo")))
        try:
            writable = boolean(cells["writable"]) if cells.get("writable", "").strip() else (
                False if "writable" in cells or base is None else base.writable)
        except ValueError as exc:
            issues.append(Issue(ERROR, "writable", str(exc))); writable = False
        folder = self.folder(cells["folder"]) if "folder" in cells else base.folder if base else ""
        state = State(kind, writable=writable, folder=folder, description=cells.get("description", base.description if base else ""))
        return state, issues

    # --- the whole table --------------------------------------------------------------------------------

    def plan(self, table, update=True, decimal=None):
        """What importing the table would do. ``update`` False: existing variables stay as they are."""
        self.decimal = decimal or detect_decimal(table)
        reader, types, remembered = self.reader, self.project.types, {}
        used = [(position, column) for position, column in enumerate(table.columns) if column]
        name_at = table.columns.index("name") if "name" in table.columns else None
        type_at = table.columns.index("type") if "type" in table.columns else None
        rows = [Row() for _ in table.rows]
        plan = Plan(self, rows, update)
        if name_at is None:
            plan.notices.append(tr("Falta la columna del nombre: pulsa el título de una columna para decir qué contiene."))
            for row in rows:
                row.status, row.issues = NEW, [Issue(ERROR, "name", tr("Falta el nombre"))]
            return plan

        # 1. Names, and the type of each variable that is a structure.
        seen, roots = {}, {name: variable["type"] for name, variable in reader.variables.items()}
        for number_, (cells, row) in enumerate(zip(table.rows, rows)):
            if not any(cells[position].strip() for position, _ in used):
                continue
            row.status, row.path = NEW, cells[name_at].strip()
            steps = structures.steps(row.path) if row.path else None
            root = structures.root(row.path)
            if not row.path:
                row.issues.append(Issue(ERROR, "name", tr("Falta el nombre")))
            elif steps is None or not structures.valid_name(root):
                row.issues.append(Issue(ERROR, "name", tr("«{name}» no es un nombre válido: no puede llevar corchetes, empezar por «$» ni tener campos vacíos", name=row.path)))
                row.path = ""
            else:
                for step in steps:       # Table[01] is Table[1]
                    root = structures.join(root, f"[{step}]" if isinstance(step, int) else step)
                row.path = root
                if row.path in seen:
                    row.issues.append(Issue(ERROR, "name", tr("Nombre repetido: también está en la fila {row}", row=seen[row.path] + 1)))
                    first = rows[seen[row.path]]
                    if not first.issues:
                        first.issues.append(Issue(ERROR, "name", tr("Nombre repetido: también está en la fila {row}", row=number_ + 1)))
                    continue
                seen[row.path] = number_
                kind = cells[type_at].strip() if type_at is not None else ""
                if not steps and (update or row.path not in reader.variables):
                    if kind and kind not in PRIMITIVES and structures.known(kind, types):
                        roots[row.path] = kind
                    elif kind or row.path not in roots:
                        roots[row.path] = None           # simple: its own row says which

        # 2. Each row on its own.
        signature = (tuple(table.columns), self.decimal)
        writables, assumed = {}, {}
        for number_ in whole_first(rows):
            cells, row = table.rows[number_], rows[number_]
            if row.issues:
                continue
            root, is_field = structures.root(row.path), structures.root(row.path) != row.path
            existing = root in reader.variables
            if existing and not update:
                row.status = SKIPPED
                continue
            values = {column: cells[position] for position, column in used if column != "name"}
            before = reader.state(row.path)
            kind = roots.get(root)
            if not is_field and kind is not None and kind not in PRIMITIVES:
                row.state, row.issues = self.head(values, kind, before)
                row.reset = existing and reader.variables[root]["type"] != kind
                writables[root] = row.state.writable
                row.shown = {"type": kind, "writable": yes_no(row.state.writable), "folder": row.state.folder}
            else:
                field_of, wanted, base = None, None, before
                if is_field:
                    if root not in roots:
                        row.issues.append(Issue(ERROR, "name", tr("No existe la variable «{name}»: añade una fila con su nombre y su tipo de datos", name=root)))
                        continue
                    wanted = kind and structures.path_kind(types, {root: kind}, row.path)
                    if wanted not in PRIMITIVES:
                        row.issues.append(Issue(ERROR, "name", tr("«{name}» no es un campo simple de «{root}»", name=row.path, root=root) if wanted else
                                                tr("«{root}» no tiene el campo «{field}»", root=root, field=structures.relative(row.path))))
                        continue
                    row.kind = wanted
                    if existing and reader.variables[root]["type"] != kind:
                        base = before = None
                    field_of = writables.get(root)
                    if field_of is None:
                        field_of = reader.variables.get(root, {}).get("writable", False)
                elif existing and reader.variables[root]["type"] not in PRIMITIVES:
                    base = None if before is None else State("", writable=before.writable, folder=before.folder, description=before.description)
                key = (signature, cells, wanted, field_of, row.path if base else None)
                leaf = remembered[key] = self._memory.get(key) or remembered.get(key) or self.leaf(values, wanted, base, field_of)
                row.issues = list(leaf.issues)
                row.shown, row.extent, row.state = leaf.shown, leaf.extent, leaf.state
                row.reset = row.state is not None and not is_field and before is not None and before.kind != row.state.kind
                for item in leaf.assumed:
                    assumed[item] = assumed.get(item, 0) + 1
            if row.state is None or row.failed:
                continue
            if before is None:
                row.status = UPDATE if is_field and existing else NEW
                if row.status == UPDATE:
                    row.changes = {column: ("", text) for column, text in row.shown.items() if text}
            else:
                row.changes = self.differences(before, row.state)
                row.status = UPDATE if row.changes else SAME
            if row.reset:
                row.issues.append(Issue(WARNING, "type", tr("Cambia de tipo: era {kind}", kind=before.kind)))
        self._memory = remembered
        for (column, label, text), count in assumed.items():
            plan.notices.append(tr("{field} no está en la tabla: se usa {value} en {count} filas", field=label, value=text, count=count))
        self._fields_of_failed(rows)
        self._overlaps(rows, reader)
        return plan

    def differences(self, before, after):
        old, new = self.reader.texts(before, self.decimal), self.reader.texts(after, self.decimal)
        return {column: (old.get(column, ""), new.get(column, "")) for column in {**old, **new} if old.get(column, "") != new.get(column, "")}

    @staticmethod
    def _fields_of_failed(rows):
        """A field cannot go in if the row that creates its structure cannot."""
        failed = {row.path for row in rows if row.failed and row.path == structures.root(row.path)}
        for row in rows:
            root = structures.root(row.path)
            if row.path != root and root in failed and not row.failed and row.status != SKIPPED:
                row.issues.append(Issue(ERROR, "name", tr("La fila de «{name}» tiene errores", name=root)))

    def _overlaps(self, rows, reader):
        """Mark the rows whose data share positions of the device with others, in the table or not."""
        if self._extents is None:
            self._extents = []
            for path, tag in reader.tags.items():
                state = reader.state(path)
                if state.address is not None:
                    extent = self.extent(state.connection, dict(state.address), state.kind)
                    if extent is not None:
                        self._extents.append((path, state.connection, extent))
        decided = {row.path for row in rows if row.state is not None}
        reset = {row.path for row in rows if row.reset}
        areas = {}
        for path, connection, extent in self._extents:
            if path not in decided and structures.root(path) not in reset:
                areas.setdefault((connection, extent.area), []).append((extent.start, extent.end, path, None))
        for row in rows:
            if row.extent is not None:
                areas.setdefault((row.state.connection, row.extent.area), []).append((row.extent.start, row.extent.end, row.path, row))
        for taken in areas.values():
            taken.sort(key=lambda item: item[:3])
            last = taken[0]
            for item in taken[1:]:
                if item[0] < last[1]:
                    for (_, _, _, row), (_, _, other, _) in ((item, last), (last, item)):
                        if row is not None and not any(issue.column == "address" for issue in row.issues):
                            row.issues.append(Issue(WARNING, "address", tr("Comparte dirección con «{name}»", name=other)))
                if item[1] > last[1]:
                    last = item


def whole_first(rows):
    """Positions of the rows with a name, as they come, but the row of a structure before those of
    its fields: these depend on it wherever it is written."""
    first = {}
    for number_, row in enumerate(rows):
        if row.path:
            first.setdefault(structures.root(row.path), number_)
    return sorted((number_ for number_, row in enumerate(rows) if row.path),
                  key=lambda number_: (first[structures.root(rows[number_].path)], structures.root(rows[number_].path) != rows[number_].path))


class Plan:
    def __init__(self, importer, rows, update):
        self.importer, self.rows, self.update = importer, rows, update
        self.notices = []

    def count(self, status):
        return sum(row.status == status and not row.failed for row in self.rows)

    @property
    def errors(self):
        return sum(row.failed for row in self.rows)

    @property
    def warnings(self):
        return sum(bool(row.issues) and not row.failed for row in self.rows)

    @property
    def effective(self):
        return any(row.status in (NEW, UPDATE) for row in self.rows)

    def apply(self, project):
        """Write everything in ``project``, which is as it was when the table was read. Nothing is
        done if some row has an error."""
        if self.errors:
            raise ValueError(tr("Hay {count} filas con errores: corrígelas o elimínalas", count=self.errors))
        from .screen_tree import ensure_folder
        variables, language = {variable["name"]: variable for variable in project.variables}, default_language(project)
        recorded = {}
        for number_ in whole_first(self.rows):
            row = self.rows[number_]
            if row.status not in (NEW, UPDATE):
                continue
            state, root = row.state, structures.root(row.path)
            simple, is_field = state.kind in PRIMITIVES, row.path != root
            every = row.status == NEW or row.reset or "type" in row.changes
            if root not in variables:
                variables[root] = dict(name=root, type=state.kind, initial=None, writable=False)
                project.variables.append(variables[root])
            variable = variables[root]
            if not is_field:
                if every:
                    for key in ("binding", "bindings", "overrides"):
                        variable.pop(key, None)
                    variable.update(type=state.kind, initial=structures.default_value(project.types, state.kind))
                    if not simple:
                        variable["overrides"] = {}
                if every or "writable" in row.changes:
                    variable["writable"] = state.writable
                for key, value in (("folder", state.folder and ensure_folder(project, state.folder, "variables")), ("description", state.description)):
                    if value and (every or key in row.changes):
                        # The other languages of a description stay.
                        variable[key] = value if key == "folder" else edited(variable.get(key, ""), value, language, language)
                    elif not value and key in row.changes:
                        variable.pop(key, None)
            if simple:
                self._apply_leaf(project, variable, row, every, is_field)
                if every or "recording" in row.changes:
                    recorded[row.path] = state.recording
        if recorded:
            recording.assign_all(project, recorded)

    @staticmethod
    def _apply_leaf(project, variable, row, every, is_field):
        state, relative = row.state, structures.relative(row.path)
        if every or "initial" in row.changes:
            variable["initial"] = structures.set_at(project.types, variable["type"], variable["initial"], structures.steps(row.path), state.initial)
        if is_field and (every or "writable" in row.changes):
            overrides = variable.setdefault("overrides", {})
            if state.writable is None:
                overrides.pop(relative, None)
            else:
                overrides[relative] = {"writable": state.writable}
        if every or any(column in ("connection", "address") or column.startswith(LINK) for column in row.changes):
            link = None
            if state.address is not None:
                from .connectors import definition
                protocol = next(c["protocol"] for c in project.connections if c["id"] == state.connection)
                link = dict(connection=state.connection, version=definition(protocol).version, address=dict(state.address))
            variable_links.put(variable, row.path, link)


# --- numbering addresses ---------------------------------------------------------------------------

def number_addresses(table, plan, chosen):
    """Consecutive addresses for the ``chosen`` rows, after the one of the first: {(row, column): text}.

    Each datum goes behind the previous one, as its width and its protocol say. The format of each
    one is its own or, if it does not have it, the one of the previous datum of the same type."""
    importer, changes = plan.importer, {}
    first = plan.rows[chosen[0]] if chosen else None
    if first is None or first.extent is None:
        raise ValueError(tr("La primera fila elegida necesita una dirección numérica válida: las demás van detrás"))
    connection, spec = first.state.connection, importer.reader.protocols[first.state.connection]
    if spec.place is None:
        raise ValueError(tr("{label} no usa direcciones numéricas", label=spec.label))
    area, position = first.extent.area, first.extent.end
    general, formats = dict(first.state.address), {first.state.kind: dict(first.state.address)}
    for number_ in chosen[1:]:
        row = plan.rows[number_]
        cells = {column: text for column, text in zip(table.columns, table.rows[number_]) if column}
        try:
            kind, own = importer.format_of(row, cells, spec)
            address = dict(own)
            for f in spec.fields_for(kind):
                options = [value for value, _ in f.options(kind)]
                for source in (formats.get(kind, {}), general):
                    if f.key not in address and f.key in source and (not options or source[f.key] in options):
                        address[f.key] = source[f.key]
                if options and f.key not in address:
                    if len(options) > 1:
                        raise ValueError(tr("Falta la dirección: {fields}", fields=f.label))
                    address[f.key] = options[0]
            address = spec.place(address, kind, position)
            address = spec.validate_binding(address, kind, False)
        except ValueError as exc:
            raise ValueError(tr("Fila {row}: {error}", row=number_ + 1, error=exc)) from None
        extent = spec.extent(address, kind)
        if extent.area != area:
            raise ValueError(tr("Fila {row}: {error}", row=number_ + 1, error=tr("está en otra zona ({place}); numérala aparte", place=extent.text)))
        position, formats[kind] = extent.end, address
        texts = {"connection": connection}
        written = spec.notation.keys if spec.notation else ()
        if spec.notation:
            texts["address"] = spec.notation.write(address, kind)
        usual = {f.key: f.usual(kind) for f in spec.fields_for(kind)}
        for key, value in address.items():
            texts[LINK + key] = "" if key in written or value == usual[key] and LINK + key not in table.columns else str(value)
        for column, text in texts.items():
            if text or column in table.columns:
                changes[number_, column] = text
    return changes
