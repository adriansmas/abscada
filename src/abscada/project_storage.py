"""The project folder as one transaction: it holds a whole revision or the next one, never a mix.

A save writes the new and the previous content of every document that changes in a folder of
its own, ``.abscada-save-<revision>/``, and then publishes a journal there: the list of added,
changed and removed documents with their digests. From that moment the save is decided. The
documents are then replaced one by one and the journal is deleted.

The name of the journal is the phase, so changing phase is one atomic rename that needs no space:

  ``commit.json``    the save goes ahead: every document must end with its new content
  ``rollback.json``  a document could not be replaced: every document goes back

A process that dies with the journal published leaves everything needed to finish. Whoever
opens or saves the project next finishes it before looking at a single document. Every step
can be repeated: a document that already has the wanted content is left alone. If something
needed is missing, nothing is touched and the project does not open.

Writers exclude each other with a lock the operating system releases when they die. Readers
take no lock (the folder may be read-only): they check that nothing changed while they read.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from .durable import file_lock, read, remove, replace, sync_directory, write_synced
from .i18n import tr
from .project_documents import documents, is_managed, is_manifest, on_disk
from .project_files import LOCK_FILE, SAVE_PREFIX, locate

log = logging.getLogger("abscada.project")

COMMIT, ROLLBACK = "commit.json", "rollback.json"
OLD = "old version"      # a save interrupted in abSCADA 0.5.0b5 or earlier, which kept no journal
JOURNAL_VERSION = 1
# A writer takes a fraction of a second; one that needs longer than this is stuck.
WAIT_SECONDS = 10


class UnfinishedSave(ValueError):
    """An interrupted save that cannot be finished or undone safely."""


@dataclass(frozen=True)
class Revision:
    """The documents of a project as they were read or saved, byte by byte. Immutable."""
    root: Path
    manifest_file: str
    files: dict      # {document: bytes}; never modified
    time: float = field(default_factory=time.time)


class ProjectDisk:
    """What this session knows to be on disk: the last revision it read or wrote.

    It describes the folder, not the edited model, so every copy of a project (undo steps,
    drafts of a dialog) shares the same one."""
    def __init__(self, revision):
        self.revision = revision

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self


# -- reading -------------------------------------------------------------------------------------

def read_project(path):
    """The revision in a project folder (or of its main file), finishing an interrupted save first."""
    path = Path(path).expanduser().resolve()
    folder = path if path.is_dir() else path.parent
    deadline, failure = time.monotonic() + WAIT_SECONDS, None
    while True:
        last = time.monotonic() >= deadline
        try:
            pending = _journal(folder)
            if pending and _recover(folder):
                continue
            # Still pending here: the folder cannot be written, so the outcome is only worked out.
            revision = _read(path, pending)
            if revision is not None:
                return revision
        except (UnfinishedSave, OSError) as exc:
            # Files come and go under the reader while a writer works: only a failure that
            # repeats with nobody saving is real.
            if last or (str(exc) == failure and not _busy(folder)):
                raise
            failure = str(exc)
        if last:
            raise ValueError(tr("El proyecto {root} está cambiando continuamente; inténtalo de nuevo", root=folder))
        time.sleep(0.02)


def _busy(folder):
    """Another process may be saving right now."""
    try:
        with open(folder / LOCK_FILE, "rb"):
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _signature(entries):
    """Changes whenever a document is replaced, edited, added or removed."""
    result = {}
    for name, entry in entries.items():
        status = os.stat(entry.path)
        result[name] = (status.st_mtime_ns, status.st_ctime_ns, status.st_size, status.st_ino)
    return result


def _read(path, pending):
    """One consistent revision, or None if somebody wrote in the meantime.

    A writer publishes its journal before touching a document and deletes it after the last
    one. So with the same journal at both ends, checked before the second signature, equal
    signatures mean that every document belongs to the same revision."""
    root, manifest_file = _locate(path, pending)
    before = _signature(entries := on_disk(root, manifest_file))
    files = {name: _content(entry.path, name) for name, entry in entries.items()}
    if pending:
        for name, content in _outcome(pending, root, files).items():
            if content is None:
                files.pop(name, None)
            else:
                files[name] = content
    if _journal(root) != pending or _signature(on_disk(root, manifest_file)) != before:
        return None
    if manifest_file not in files:
        return None
    return Revision(root, manifest_file, files)


def _locate(path, pending):
    if pending and pending.manifest_file:
        folder = pending.folder.parent
        if path == folder or path.name == pending.manifest_file:
            return folder, pending.manifest_file
    return locate(path)


def _content(path, name):
    try:
        return read(path)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise OSError(exc.errno, tr("No se puede leer {name}: {reason}", name=name, reason=exc.strerror or exc)) from exc


# -- saving --------------------------------------------------------------------------------------

def save_project(project):
    """Write the project as one revision; ``project.disk`` then describes it.

    Nothing is written if the documents on disk are not the ones this session read or wrote."""
    content = documents(project)
    root = Path(project.root).resolve()
    known = project.disk.revision if project.disk and project.disk.revision.root == root else None
    try:
        created = [folder for folder in (root, *root.parents) if not folder.exists()]
        root.mkdir(parents=True, exist_ok=True)
        for folder in created:
            sync_directory(folder.parent)
        with _writing(root):
            _finish(root)
            entries = on_disk(root, project.manifest_file)
            before = _signature(entries)
            current = {name: _content(entry.path, name) for name, entry in entries.items()}
            if known is not None and current != known.files:
                raise ValueError(_conflict(known.files, current))
            _apply(root, project.manifest_file, current, content, before)
    except TimeoutError as exc:
        raise ValueError(tr("Hay otro guardado en curso en este proyecto. Espera a que termine y vuelve a guardar")) from exc
    except OSError as exc:
        raise OSError(tr("No se pudo guardar en {root}: {reason}", root=root, reason=exc)) from exc
    # Unchanged documents keep the same object, so queued versions do not multiply the memory.
    revision = Revision(root, project.manifest_file, {name: current[name] if current.get(name) == data else data
                                                      for name, data in content.items()})
    if known is not None:
        project.disk.revision = revision
    else:
        project.disk = ProjectDisk(revision)
    return revision


def _writing(root):
    return file_lock(root / LOCK_FILE, timeout=WAIT_SECONDS, transient=True)


def _conflict(known, current):
    changed = sorted(name for name in known.keys() | current.keys() if known.get(name) != current.get(name))
    shown = ", ".join(changed[:5]) + (" …" if len(changed) > 5 else "")
    return tr("Los archivos han cambiado fuera de Studio ({files}). Recarga el proyecto antes de guardar para evitar sobrescribirlos",
              files=shown)


def _digest(content):
    return None if content is None else hashlib.sha256(content).hexdigest()


def _apply(root, manifest_file, current, content, before=None):
    """Take the documents from ``current`` to ``content`` ({document: bytes}). The lock is held.

    Without an error the folder has the new revision; with one, the previous revision (or a
    published journal that the next opening finishes)."""
    changes = {name: (current.get(name), content.get(name)) for name in sorted(current.keys() | content.keys())
               if current.get(name) != content.get(name)}
    if not changes:
        return
    for name in changes:
        _inside(root, name)
    # Short: the copies hang from it, and many Windows still refuse paths of 260 characters.
    revision = uuid.uuid4().hex[:8]
    stage = root / (SAVE_PREFIX + revision)
    try:
        for name in changes:
            (root / name).parent.mkdir(exist_ok=True)
        stage.mkdir()
        for side, position in (("old", 0), ("new", 1)):
            for name, contents in changes.items():
                if contents[position] is not None:
                    copy = stage / side / name
                    copy.parent.mkdir(parents=True, exist_ok=True)
                    write_synced(copy, contents[position])
                    if name in current and os.name != "nt":
                        shutil.copymode(root / name, copy)
        journal = Journal(stage, COMMIT, revision, manifest_file,
                          {name: (_digest(old), _digest(new)) for name, (old, new) in changes.items()})
        write_synced(stage / "journal.tmp", journal.encoded())
        for directory in {path.parent for path in stage.rglob("*")} | {root}:
            sync_directory(directory)
        if before is not None and _signature(on_disk(root, manifest_file)) != before:
            raise ValueError(tr("Los archivos han cambiado fuera de Studio mientras se guardaba. Recarga el proyecto antes de guardar"))
        replace(stage / "journal.tmp", stage / COMMIT)
    except BaseException:
        _discard(stage)
        raise
    sync_directory(stage)
    try:
        _carry_out(journal)
    except (OSError, UnfinishedSave) as failure:
        _roll_back(journal, failure)
        raise
    _close(journal)


def _roll_back(journal, failure):
    """A document could not be replaced: put back the ones that were."""
    try:
        replace(journal.folder / COMMIT, journal.folder / ROLLBACK)
        sync_directory(journal.folder)
        back = Journal(journal.folder, ROLLBACK, journal.revision, journal.manifest_file, journal.changes)
        _carry_out(back)
    except (OSError, UnfinishedSave) as error:
        raise OSError(tr("Falló el guardado ({failure}) y tampoco se pudo deshacer ({error}). No se ha perdido nada: se terminará "
                         "al volver a abrir o guardar el proyecto. Copias recuperables en {folder}",
                         failure=failure, error=error, folder=journal.folder)) from failure
    _close(back)


def _inside(root, name):
    if not (root / name).resolve().is_relative_to(root):
        raise ValueError(tr("Archivo del proyecto fuera de su carpeta"))


# -- the journal ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class Journal:
    folder: Path
    phase: str               # COMMIT, ROLLBACK or OLD
    revision: str
    manifest_file: str
    changes: dict            # {document: (digest before, digest after)}; None: it does not exist

    def encoded(self):
        body = dict(version=JOURNAL_VERSION, revision=self.revision, manifest=self.manifest_file,
                    changes=[dict(document=name, before=old, after=new) for name, (old, new) in self.changes.items()])
        return (json.dumps(dict(body, digest=_body_digest(body)), ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    def wanted(self, name):
        return self.changes[name][0 if self.phase == ROLLBACK else 1]

    def copy(self, name):
        if self.phase == OLD:
            return self.folder / name
        return self.folder / ("old" if self.phase == ROLLBACK else "new") / name


def _body_digest(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _stages(root):
    try:
        with os.scandir(root) as entries:
            return sorted(Path(entry.path) for entry in entries
                          if entry.name.startswith(SAVE_PREFIX) and entry.is_dir(follow_symlinks=False))
    except (FileNotFoundError, NotADirectoryError):
        return []


def _journal(root):
    """The save published and not finished in this folder, or None."""
    found = [stage / phase for stage in _stages(root) for phase in (COMMIT, ROLLBACK) if (stage / phase).exists()]
    if not found:
        return next((save for save in map(_old_save, _stages(root)) if save), None)
    if len(found) > 1:
        raise _unfinished(found[0].parent, tr("hay más de un guardado a medias"))
    path = found[0]
    try:
        body = json.loads(path.read_bytes().decode("utf-8"))
        digest = body.pop("digest")
        changes = {item["document"]: (item["before"], item["after"]) for item in body["changes"]}
        valid = digest == _body_digest(body) and body["version"] == JOURNAL_VERSION and is_manifest(body["manifest"])
        # The journal may come with a project somebody else sent: it only reaches documents.
        valid = valid and all(is_managed(name, body["manifest"]) for name in changes)
        journal = Journal(path.parent, path.name, body["revision"], body["manifest"], changes)
    except FileNotFoundError:
        return None      # finished by its owner just now
    except (ValueError, KeyError, TypeError, AttributeError):
        valid = False
    if not valid:
        raise _unfinished(path.parent, tr("su diario {name} está dañado o es de otra versión", name=path.name))
    return journal


def _old_save(stage):
    """What versions without a journal left half done, or None if there is nothing to finish.

    They kept ``backup/<document>`` with the previous content and ``<document>`` with the new one,
    and moved the new ones into place in one go once all of them were written. A replaced
    document therefore keeps the time it was written in this folder. The save is finished only
    if every document agrees with that and nobody has worked on the project afterwards; in
    any other case the folder is an old remnant and is left alone."""
    if not (stage / "backup").is_dir():
        return None
    root = stage.parent
    try:
        manifest_file = locate(root)[1]
        entries = on_disk(root, manifest_file)
        inside = [stage, *stage.rglob("*")]
        end = max(path.stat().st_mtime_ns for path in inside)
        copies = {path.relative_to(stage).as_posix() for path in inside if path.is_file()}
        old = {name.removeprefix("backup/") for name in copies if name.startswith("backup/")}
        new = {name for name in copies if not name.startswith("backup/")}
        if (not all(is_managed(name, manifest_file) for name in old | new)
                or any(entry.stat().st_mtime_ns > end for entry in entries.values())):
            return None
        started, changes = False, {}
        for name in sorted(old | new):
            before = _digest((stage / "backup" / name).read_bytes()) if name in old else None
            after = _digest((stage / name).read_bytes()) if name in new else None
            present = _digest(_content(entries[name].path, name)) if name in entries else None
            if present != before:
                if name in new or (present and entries[name].stat().st_mtime_ns < (stage / "backup" / name).stat().st_mtime_ns):
                    return None
                started, after = True, present
            changes[name] = (before, after)
    except (OSError, ValueError):
        return None
    pending = any(name in new or name in entries and after is None for name, (_, after) in changes.items())
    return Journal(stage, OLD, stage.name, manifest_file, changes) if started and pending else None


def _unfinished(folder, reason):
    return UnfinishedSave(tr(
        "Un guardado quedó a medias y no se puede terminar sin riesgo: {reason}. No se ha modificado nada. Haz una copia de la "
        "carpeta del proyecto y consulta «Recuperar un guardado interrumpido» en la guía de Studio. Las versiones anterior (old) "
        "y nueva (new) de los archivos están en {folder}", reason=reason, folder=folder))


def _outcome(journal, root, files):
    """{document: content} the journal leads to, whatever point it was interrupted at.

    ``files`` is what the documents hold now. Raises UnfinishedSave when a copy is missing or a
    document has been edited since then; nothing is written here."""
    result = {}
    for name in journal.changes:
        _inside(root, name)
        present, wanted = _digest(files.get(name)), journal.wanted(name)
        if present == wanted:
            result[name] = files.get(name)
        elif present not in journal.changes[name]:
            raise _unfinished(journal.folder, tr("{name} se ha modificado o borrado después", name=name))
        elif wanted is None:
            result[name] = None
        else:
            try:
                content = journal.copy(name).read_bytes()
            except FileNotFoundError:
                content = None
            if _digest(content) != wanted:
                raise _unfinished(journal.folder, tr("falta la copia de {name} o está dañada", name=name))
            result[name] = content
    return result


def _carry_out(journal):
    """Give every document of the journal its final content. The lock is held; it can be repeated."""
    root = journal.folder.parent
    files = {name: _content(entry.path, name) for name, entry in on_disk(root, journal.manifest_file).items()
             if name in journal.changes}
    outcome = _outcome(journal, root, files)     # everything is checked before the first change
    pending = [name for name, content in outcome.items() if files.get(name) != content]
    # Removals first: in a rename that only changes the letter case, on Windows, the new name can
    # only be written once the old one is gone.
    for name in sorted(pending, key=lambda name: (outcome[name] is not None, name)):
        if outcome[name] is None:
            remove(root / name)
        else:
            (root / name).parent.mkdir(exist_ok=True)
            replace(journal.copy(name), root / name)
    for folder in {(root / name).parent for name in journal.changes}:
        sync_directory(folder)


def _close(journal):
    """Every document is in place: the journal goes first, and then its copies."""
    try:
        if journal.phase != OLD:
            remove(journal.folder / journal.phase)
    except OSError as exc:
        # The next opening or save finds nothing left to do and deletes it.
        log.warning("Could not delete the journal of a finished save: %s", exc)
        return
    sync_directory(journal.folder)
    _discard(journal.folder)


def _discard(stage):
    """Delete the folder of a save that no document depends on, never leaving a journal without copies."""
    try:
        (stage / COMMIT).unlink(missing_ok=True)
    except OSError:
        return
    shutil.rmtree(stage, ignore_errors=True)


# -- recovery ------------------------------------------------------------------------------------

def _recover(root):
    """Finish an interrupted save. False if this process cannot write in the folder."""
    try:
        with _writing(root):
            _finish(root)
        return True
    except TimeoutError:
        raise ValueError(tr("Hay otro guardado en curso en este proyecto. Espera a que termine y vuelve a abrirlo")) from None
    except OSError as exc:
        log.warning("Interrupted save not finished on disk (%s): opened from its copies", exc)
        return False


def _finish(root):
    """With the lock held nobody is saving: whatever there is belongs to a process that died."""
    journal = _journal(root)
    if journal:
        _carry_out(journal)
        _close(journal)
        log.info("Interrupted save %s finished (%s)", journal.revision, journal.phase)
    for stage in _stages(root):
        # Never published, or already finished: no document depends on it.
        if set(os.listdir(stage)) <= {"old", "new", "journal.tmp"}:
            _discard(stage)
