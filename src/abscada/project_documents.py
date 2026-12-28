"""The documents a project is made of: the only inventory. No GUI dependencies.

Loading, saving, recovery, the detection of external changes and Git versions all take from
here which files belong to a project, how they are written and how they are read. Everything
else in the folder (``runtime/``, accounts, secrets, certificates, images, other files) is not
part of the model and a save never touches it.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Callable
from .i18n import tr
from .project_files import LEGACY_MANIFEST, SUFFIX
from .security import default_security
from .opcua_server import default_server


@dataclass(frozen=True)
class Document:
    """A JSON file in the root of the project, holding one attribute of ``Project``."""
    attribute: str
    required: bool = False              # a project without this file does not open
    omit: Callable[[object], bool] = lambda value: False   # not written while it says so

    @property
    def file(self):
        return self.attribute + ".json"


# An optional document that is not written is deleted from the folder: a missing file means its
# default value, so projects without users or an OPC UA server keep the same files.
DOCUMENTS = (
    Document("types", required=True), Document("variables", required=True), Document("connections", required=True),
    Document("alarms"), Document("historian"), Document("trends"), Document("alarm_views"), Document("automation"),
    Document("libraries", omit=lambda value: not value),
    Document("security", omit=lambda value: value == default_security()),
    Document("opcua_server", omit=lambda value: value == default_server()),
)
# {attribute of Project: extension}: a folder with one file per document.
FOLDERS = {"screens": ".json", "faceplates": ".json", "scripts": ".py"}
_ROOT_FILES = frozenset(document.file for document in DOCUMENTS)


def file_of(attribute, name=None):
    """Path inside the project of the document with ``attribute`` (item ``name`` of a folder)."""
    return f"{attribute}/{name}{FOLDERS[attribute]}" if attribute in FOLDERS else f"{attribute}.json"


def is_manifest(name):
    return "/" not in name and (name == LEGACY_MANIFEST or os.path.splitext(name)[1].lower() == SUFFIX)


def is_managed(name, manifest_file):
    """``name`` (relative, with «/») is a document of the project whose manifest is ``manifest_file``."""
    if name == manifest_file:
        return is_manifest(name)
    if name in _ROOT_FILES:
        return True
    folder, separator, file = name.partition("/")
    return (bool(separator) and folder in FOLDERS and not set(file) & set("/\\\0") and file not in (".", "..")
            and os.path.normcase(os.path.splitext(file)[1]) == FOLDERS[folder])


def on_disk(root, manifest_file):
    """{document: directory entry} of the documents in the folder, listing each folder once.

    Names are the exact ones in the folder, letter case included: Windows opens
    «00_LAYOUT.json» when asked for «00_layout.json», and a rename that only changes the case
    would look like no change at all."""
    found = {}
    for folder in ("", *FOLDERS):
        try:
            with os.scandir(os.path.join(root, folder)) as entries:
                for entry in entries:
                    # Windows also takes «Types.json» for types.json.
                    name = f"{folder}/{entry.name}" if folder else \
                        os.path.normcase(entry.name) if os.path.normcase(entry.name) in _ROOT_FILES else entry.name
                    if is_managed(name, manifest_file) and entry.is_file():
                        found[name] = entry
        except (FileNotFoundError, NotADirectoryError):
            continue
    return found


# -- writing -------------------------------------------------------------------------------------

def documents(project):
    """{document: content} of the whole project, exactly as it is saved."""
    from .faceplate_libraries import owner, type_owner
    from .validation import filename
    data = {project.manifest_file: project.manifest}
    for document in DOCUMENTS:
        value = getattr(project, document.attribute)
        if document.attribute == "types":
            # Types of linked libraries live in libraries.json, like their objects.
            value = {name: fields for name, fields in value.items() if not type_owner(project, name)}
        if not document.omit(value):
            data[document.file] = value
    for attribute in ("screens", "faceplates"):
        for name, value in getattr(project, attribute).items():
            if attribute == "faceplates" and owner(project, name):
                continue
            filename(name)
            data[file_of(attribute, name)] = value
    result = {name: (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
              for name, value in data.items()}
    for name, source in project.scripts.items():
        filename(name)
        result[file_of("scripts", name)] = source.encode("utf-8")
    return result


# -- reading -------------------------------------------------------------------------------------

def text(name, content):
    """The text of a document; a UTF-8 byte order mark (Notepad) is accepted."""
    try:
        return content.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError as exc:
        raise ValueError(tr("{name}: no está guardado en UTF-8 (byte {position})", name=name, position=exc.start)) from exc


def _constant(value):
    raise ValueError(tr("{value} no es un número admitido", value=value))


def parse(name, content):
    source = text(name, content)
    if not source.strip("\0 \n\t"):
        raise ValueError(tr("{name}: el archivo está vacío", name=name))
    try:
        return json.loads(source, parse_constant=_constant)
    except json.JSONDecodeError as exc:
        raise ValueError(tr("{name}: JSON incompleto o dañado en la línea {line}, columna {column} ({reason})",
                            name=name, line=exc.lineno, column=exc.colno, reason=exc.msg)) from exc
    except (ValueError, RecursionError) as exc:
        raise ValueError(tr("{name}: contenido no admitido ({reason})", name=name, reason=exc)) from exc


def model(files, manifest_file):
    """{attribute of Project: value} from the content of the documents of a project."""
    manifest = parse(manifest_file, files[manifest_file])
    if not isinstance(manifest, dict):
        raise ValueError(tr("{name}: se esperaba un objeto", name=manifest_file))
    if manifest.get("schema_version") != 1:
        raise ValueError(tr("Versión de proyecto no soportada (se requiere 1)"))
    result = {"manifest": manifest}
    for document in DOCUMENTS:
        if document.file in files:
            result[document.attribute] = parse(document.file, files[document.file])
        elif document.required:
            raise ValueError(tr("Falta {name}: la carpeta del proyecto está incompleta", name=document.file))
    for attribute, suffix in FOLDERS.items():
        read = text if attribute == "scripts" else parse
        result[attribute] = {name[len(attribute) + 1:-len(suffix)]: read(name, files[name])
                             for name in sorted(files) if name.startswith(attribute + "/")}
    return result
