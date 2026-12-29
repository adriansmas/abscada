"""Local Git history of the project, one version per save. No GUI dependencies.

A version is made from a ``Snapshot``: the bytes of one save, not whatever the folder holds when
Git gets to it. It is committed through an index of its own, so neither the working files nor what
the user has staged take part, and nothing in the repository (hooks, signatures, filters) can
change it, prevent it or run because of it. Which documents belong to the project, and
therefore which removals are recorded, comes from ``project_documents``.
"""
import json
import logging
import os
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from .git_repository import GitError, GitRepository, IndexLocked
from .i18n import tr
from .project_documents import is_managed, is_manifest
from .project_files import WORKING_FILES
from .project_storage import Revision

log = logging.getLogger("abscada.versions")

# Versioned with the documents although a save does not write them: images, accounts and trusted
# certificates. The passwords of the connections and the private key never are.
_FOLDERS = ("assets", "pki/trusted")
_FILES = ("users.json", ".gitignore")
_IGNORED = (*("/" + name for name in WORKING_FILES), "/runtime/", "/secrets.json", "/pki/own/", "/pki/rejected/", "__pycache__/", "*.pyc")
_AUTHOR = ("abSCADA", "abscada@localhost")
_SHORT = 10
# Another Git program (an editor asking for the status) uses the index only for a moment.
_INDEX_SECONDS = 3
_UNFINISHED = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply")


@dataclass(frozen=True)
class Snapshot:
    revision: Revision
    others: dict          # {file: (signature, content)}; content is None if an earlier snapshot has it
    manifests: frozenset  # main files of projects in the folder
    message: str


def _signature(status):
    return status.st_mtime_ns, status.st_ctime_ns, status.st_size, status.st_ino


def _others(root, known):
    found = [root / name for name in _FILES]
    for folder in _FOLDERS:
        found += sorted((root / folder).rglob("*"))
    result = {}
    for path in found:
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[name] = (None, None)     # a version keeps whatever it had
        elif path.is_file():
            signature = _signature(path.stat())
            result[name] = (signature, None if known.get(name) == signature else path.read_bytes())
    return result


def _mode(entry):
    """That of the last version, if it was also a file: links and submodules are something else."""
    return entry[0] if entry and entry[0].startswith("100") else "100644"


class ProjectGit:
    """The versions of a project. The commands and what they may obey are in ``git_repository``."""
    def __init__(self, project):
        self.project = project
        self.root = Path(project.root).resolve()

    def enabled(self):
        return (self.root / ".git").exists()

    def prepare(self):
        """Create the repository, still without versions."""
        if not self.enabled():
            GitRepository(self.root).create()
        self._ignore()

    def initialize(self):
        self.prepare()
        self.commit(tr('Proyecto inicial'))

    def _ignore(self):
        path = self.root / ".gitignore"
        content = path.read_bytes() if path.exists() else b""
        present = {line.strip() for line in content.decode("utf-8", "replace").splitlines()}
        missing = [line for line in _IGNORED if line not in present]
        if missing:
            separator = b"\n" if content and not content.endswith(b"\n") else b""
            path.write_bytes(content + separator + "".join(line + "\n" for line in missing).encode("utf-8"))

    def snapshot(self, message=None, known=None):
        """What the version of the last save holds. ``known``: {file: signature} of the images and
        accounts an earlier snapshot already carries."""
        disk = self.project.disk
        if disk is None or disk.revision.root != self.root:
            raise ValueError(tr("Guarda el proyecto antes de crear una versión"))
        # Older versions did not ignore all of them, nor the passwords and the private key.
        self._ignore()
        manifests = frozenset(entry.name for entry in os.scandir(self.root) if is_manifest(entry.name))
        return Snapshot(disk.revision, _others(self.root, known or {}), manifests, (message or "").strip() or tr('Guardar proyecto'))

    def commit(self, message=None):
        """Version of the last save, now. Its short identifier, or None if nothing changed."""
        return self.record(self.snapshot(message))[0] if self.enabled() else None

    def record(self, snapshot):
        """(short identifier or None if nothing changed, notice for the user or "")."""
        with GitRepository(self.root) as repository:
            if any((repository.folder / name).exists() for name in _UNFINISHED):
                raise ValueError(tr("El repositorio tiene una fusión o un cambio de base a medias; termínalo o cancélalo en Git"))
            parent = repository.head()
            tracked = repository.files(parent)
            files, kept = self._files(snapshot, tracked)
            for name in repository.ignored(files.keys() - tracked.keys()):
                del files[name]
            entries = {name: (_mode(tracked.get(name)), repository.identifier(content)) for name, content in files.items()}
            changes = {name: entry for name, entry in entries.items() if tracked.get(name) != entry}
            # A document in the last version that is not in this one is recorded as removed.
            changes.update((name, None) for name in tracked.keys() - files.keys() - kept if self._ours(name, snapshot))
            index, revision = _PendingIndex(repository.folder), None
            if changes:
                repository.store([files[name] for name, entry in changes.items() if entry])
                when = datetime.fromtimestamp(snapshot.revision.time).astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
                # Written down before: if the program dies in between, the next version finishes it.
                index.add(changes)
                commit = repository.commit(parent, changes, snapshot.message, _AUTHOR, when)
                revision = commit[:_SHORT]
                tracked = {name: entry for name, entry in {**tracked, **changes}.items() if entry}
                try:
                    repository.pack(commit)
                except (GitError, OSError) as exc:
                    log.warning("Objects of %s not packed: %s", self.root, exc)
            return revision, self._move_index(repository, index, tracked)

    @staticmethod
    def _move_index(repository, pending, tracked):
        """Move the index of the user to the version, only for the files that changed. The version
        exists already: if the index is in use, that is a notice and not a failure."""
        names = pending.names()
        if not names:
            return ""
        deadline = time.monotonic() + _INDEX_SECONDS
        while True:
            try:
                repository.update_user_index({name: tracked.get(name) for name in names})
                pending.clear()
                return ""
            except IndexLocked as exc:
                if time.monotonic() < deadline:
                    time.sleep(0.1)
                    continue
                reason = str(exc)
            except (GitError, OSError) as exc:
                reason = str(exc)
            return tr("el área de preparación de Git no se ha actualizado y mostrará cambios que no son tuyos hasta la próxima "
                      "versión: {reason}", reason=reason)

    def _files(self, snapshot, tracked):
        """({file: content} to record, files that stay as the last version has them)."""
        files, kept = dict(snapshot.revision.files), set()
        for name, (signature, content) in snapshot.others.items():
            if content is None and name not in tracked and signature is not None:
                # An earlier snapshot had it, but somebody has moved the history since.
                path = self.root / name
                if path.is_file() and _signature(path.stat()) == signature:
                    content = path.read_bytes()
            if content is None:
                kept.add(name)
            else:
                files[name] = content
        return files, kept

    def _ours(self, name, snapshot):
        """A versioned file that belongs to the project: if the save does not have it, it was removed."""
        if is_manifest(name):
            return name == snapshot.revision.manifest_file or name not in snapshot.manifests
        return (is_managed(name, snapshot.revision.manifest_file) or name in _FILES
                or name.startswith(tuple(folder + "/" for folder in _FOLDERS)))

    def history(self):
        """The last versions, one per line."""
        return self._show("log", "-30", "--date=local", "--format=%h  %ad  %s")

    def last_changes(self):
        """What the last version changed."""
        return self._show("show", "--format=medium")

    def _show(self, *command):
        if not self.enabled():
            return tr('Control de versiones desactivado')
        with GitRepository(self.root) as repository:
            head = repository.head()
            return repository.git(*command, head).decode("utf-8", "replace") if head else tr("Todavía no hay versiones")


class _PendingIndex:
    """Files whose entry in the index of the user is still that of an earlier version. It lives in
    the repository, because the program may end before the index can be updated."""
    def __init__(self, folder):
        self.path = folder / "abscada-index.json"

    def names(self):
        try:
            found = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return set()
        return {name for name in found if isinstance(name, str)} if isinstance(found, list) else set()

    def add(self, names):
        self.path.write_text(json.dumps(sorted(self.names().union(names))), encoding="utf-8")

    def clear(self):
        self.path.unlink(missing_ok=True)


@dataclass(frozen=True)
class Outcome:
    """What happened with the version of one save."""
    snapshot: Snapshot
    revision: str | None     # None: nothing changed, or an error
    error: str = ""
    notice: str = ""         # the version exists, but something around it needs attention
    waiting: int = 0         # saves of that project still without a version


class VersionQueue:
    """The versions of the saves, one after another and in order, outside the interface thread.

    A version that fails stays first in line with its own content and is tried again before the
    next one of the same project, so no save is missing from the history or out of place."""
    def __init__(self):
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="abscada-git")
        self._lock = threading.Lock()
        self._waiting = []       # [(git, snapshot)]
        self._outcomes = deque()
        self._known = {}         # {root: {file: signature}} already in a snapshot of the queue
        self._work = None

    def add(self, project, message=None):
        """Queue the last save of ``project``; False if it has no repository."""
        git = ProjectGit(project)
        if not git.enabled():
            return False
        snapshot = git.snapshot(message, self._known.get(git.root))
        self._known[git.root] = {name: signature for name, (signature, _) in snapshot.others.items()}
        with self._lock:
            self._waiting.append((git, snapshot))
        self._work = self._pool.submit(self._run)
        return True

    def retry(self):
        """Try again the versions that failed."""
        if self.waiting and not self.busy:
            self._work = self._pool.submit(self._run)

    @property
    def waiting(self):
        with self._lock:
            return len(self._waiting)

    @property
    def busy(self):
        return self._work is not None and not self._work.done()

    def outcomes(self):
        """Results nobody has collected yet, in order."""
        while self._outcomes:
            yield self._outcomes.popleft()

    def _run(self):
        with self._lock:
            pending = list(self._waiting)
        stopped = set()
        for entry in pending:
            git, snapshot = entry
            if git.root in stopped:
                continue
            try:
                (revision, notice), error = git.record(snapshot), ""
            except Exception as exc:
                revision, notice, error = None, "", str(exc)
                stopped.add(git.root)
                log.warning("Version of %s not created: %s", git.root, exc)
            with self._lock:
                if not error:
                    self._waiting.remove(entry)
                waiting = sum(other.root == git.root for other, _ in self._waiting)
            self._outcomes.append(Outcome(snapshot, revision, error, notice, waiting))
