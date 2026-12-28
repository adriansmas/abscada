"""Local Git history of the project, one version per save. No GUI dependencies.

A version is made from a ``Snapshot``: the bytes of one save, not whatever the folder holds when
Git gets to it. It is committed through an index and a folder of its own, so neither the working
files nor what the user has staged take part. Which documents belong to the project, and
therefore which removals are recorded, comes from ``project_documents``.
"""
import logging
import os
import subprocess
import sys
import tempfile
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from .i18n import tr
from .project_documents import is_managed, is_manifest
from .project_files import WORKING_FILES
from .project_storage import Revision

log = logging.getLogger("abscada.versions")

# Versioned with the documents although a save does not write them: images, accounts and trusted
# certificates. The passwords of the connections and the private key never are.
_FOLDERS = ("assets", "pki/trusted")
_FILES = ("users.json", ".gitignore")
_IGNORED = ("/runtime/", "/secrets.json", "/pki/own/", "/pki/rejected/", "__pycache__/", "*.pyc")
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


class ProjectGit:
    def __init__(self, project):
        self.project = project
        self.root = Path(project.root).resolve()

    def _git(self, *args, input=None, env=None, cwd=None):
        environment = {key: value for key, value in os.environ.items() if key not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
        environment.update(env or {}, GIT_TERMINAL_PROMPT="0")
        if args[0] != "check-ignore":     # it only takes paths, and refuses the option
            args = ("--literal-pathspecs", *args)
        return subprocess.run(["git", *args], cwd=cwd or self.root, env=environment, capture_output=True, text=True,
                              encoding="utf-8", errors="surrogateescape", input=input, timeout=120,
                              creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)

    def run(self, *args, **options):
        result = self._git(*args, **options)
        if result.returncode:
            raise ValueError(result.stderr.strip() or result.stdout.strip() or tr('Error de Git'))
        return result.stdout

    def enabled(self):
        return (self.root / ".git").exists()

    def prepare(self):
        """Create the repository, still without versions."""
        if not self.enabled():
            self.run("init")
        self._ignore(*_IGNORED)

    def initialize(self):
        self.prepare()
        self.commit(tr('Proyecto inicial'))

    def _ignore(self, *lines):
        path = self.root / ".gitignore"
        content = path.read_bytes() if path.exists() else b""
        present = {line.strip() for line in content.decode("utf-8", "replace").splitlines()}
        missing = [line for line in lines if line not in present]
        if missing:
            separator = b"\n" if content and not content.endswith(b"\n") else b""
            path.write_bytes(content + separator + "".join(line + "\n" for line in missing).encode("utf-8"))

    def snapshot(self, message=None, known=None):
        """What the version of the last save holds. ``known``: {file: signature} of the images and
        accounts an earlier snapshot already carries."""
        disk = self.project.disk
        if disk is None or disk.revision.root != self.root:
            raise ValueError(tr("Guarda el proyecto antes de crear una versión"))
        # Projects whose repository was created by an older version did not ignore all of them.
        self._ignore(*("/" + name for name in WORKING_FILES))
        manifests = frozenset(entry.name for entry in os.scandir(self.root) if is_manifest(entry.name))
        return Snapshot(disk.revision, _others(self.root, known or {}), manifests, message or tr('Guardar proyecto'))

    def commit(self, message=None):
        """Version of the last save, now. Its short identifier, or None if nothing changed."""
        return self.record(self.snapshot(message)) if self.enabled() else None

    def record(self, snapshot):
        folder = Path(self.run("rev-parse", "--absolute-git-dir").strip())
        if any((folder / name).exists() for name in _UNFINISHED):
            raise ValueError(tr("El repositorio tiene una fusión o un cambio de base a medias; termínalo o cancélalo en Git"))
        with tempfile.TemporaryDirectory(prefix="abscada-git-") as temporary:
            tree, own = Path(temporary) / "tree", {"GIT_INDEX_FILE": str(Path(temporary) / "index")}
            tree.mkdir()
            head = self._git("rev-parse", "--verify", "-q", "HEAD^{tree}").stdout.strip()
            if head:
                self.run("read-tree", "HEAD", env=own)
            tracked = {name for name in self.run("ls-files", "-z", env=own).split("\0") if name}
            files, kept = self._files(snapshot, tracked)
            for name in self._excluded(files.keys() - tracked):
                del files[name]
            for name, content in files.items():
                (tree / name).parent.mkdir(parents=True, exist_ok=True)
                (tree / name).write_bytes(content)
            gone = {name for name in tracked - files.keys() - kept if self._ours(name, snapshot)}
            paths = "\0".join(sorted(files.keys() | gone))
            listed = ("--pathspec-from-file=-", "--pathspec-file-nul")
            # A document in the index that is not in this folder is recorded as removed.
            self.run("--git-dir", str(folder), "--work-tree", str(tree), "add", "-A", "-f", *listed, input=paths, env=own, cwd=tree)
            revision = None
            if self.run("write-tree", env=own).strip() != head:
                when = datetime.fromtimestamp(snapshot.revision.time).astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
                self.run("-c", "user.name=abSCADA", "-c", "user.email=abscada@localhost", "commit", "-q", "-m", snapshot.message,
                         env=dict(own, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when))
                revision = self.run("rev-parse", "--short", "HEAD").strip()
            # The user's own index: only the files of the project move to the new version.
            self.run("reset", "-q", "HEAD", *listed, input=paths)
        return revision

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

    def _excluded(self, names):
        """The ones the user keeps out of Git."""
        if not names:
            return []
        result = self._git("check-ignore", "-z", "--stdin", input="\0".join("./" + name for name in sorted(names)))
        if result.returncode not in (0, 1):
            raise ValueError(result.stderr.strip() or tr('Error de Git'))
        return [name.removeprefix("./") for name in result.stdout.split("\0") if name]

    def history(self):
        if not self.enabled(): return tr('Control de versiones desactivado')
        return self.run('log','-30','--date=local','--format=%h  %ad  %s')


@dataclass(frozen=True)
class Outcome:
    """What happened with the version of one save."""
    snapshot: Snapshot
    revision: str | None     # None: nothing changed, or an error
    error: str = ""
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
                revision, error = git.record(snapshot), ""
            except Exception as exc:
                revision, error = None, str(exc)
                stopped.add(git.root)
                log.warning("Version of %s not created: %s", git.root, exc)
            with self._lock:
                if not error:
                    self._waiting.remove(entry)
                waiting = sum(other.root == git.root for other, _ in self._waiting)
            self._outcomes.append(Outcome(snapshot, revision, error, waiting))
