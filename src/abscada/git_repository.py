"""Git on a folder that somebody else may have prepared. No GUI dependencies.

The configuration of a repository can name programs (hooks, filters, signatures, ``core.fsmonitor``,
pagers, aliases...) and it travels with the folder, so opening and saving a project of a third
party must not obey it. Instead of forbidding those settings one by one, the work is done from an
empty repository of our own, in a temporary folder, that only borrows the objects of the real one:
its configuration, its hooks and its attributes are never read.

Only the references cannot be handled from outside: ``_references`` runs in the real repository the
few commands that read and move them, none of which runs anything but hooks, and those are off.
"""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from .app_paths import find_program
from .i18n import tr

_TIMEOUT = 120
# Variables that say where Git is and which configuration of the *user* to read. Any other GIT_*
# (a repository, an index, a pager, an ssh command) is left out.
_KEPT = {"GIT_EXEC_PATH", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM"}
# As Git itself (gc.auto): loose objects from which they are worth packing.
_LOOSE_OBJECTS = 6700


class GitError(ValueError):
    pass


class IndexLocked(GitError):
    """Another program is using the index of the user, or left it locked when it died."""


def _text(data):
    return data.decode("utf-8", "surrogateescape")


def _bytes(text):
    return text.encode("utf-8", "surrogateescape")


class GitRepository:
    """The repository of ``root`` while the ``with`` block runs."""

    def __init__(self, root):
        self.root = Path(root)
        self._program = find_program("git")
        if self._program is None:
            raise GitError(tr("No se encuentra Git: instálalo o añádelo al PATH"))

    # ------------------------------------------------------------------ the commands
    def _run(self, args, *, input=b"", environment=None, personal=False, folder=None):
        """``personal``: read the configuration of the user, for what is theirs to decide."""
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_") or key.upper() in _KEPT}
        if not personal:
            env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        # No questions, no network: not even to fetch the objects a partial clone lacks.
        env.update(GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1", GIT_ATTR_NOSYSTEM="1")
        env.update(environment or {})
        try:
            return subprocess.run([self._program, "--no-pager", "-c", "core.fsmonitor=false", *args], cwd=folder or self._folder,
                                  env=env, capture_output=True, input=input, timeout=_TIMEOUT,
                                  creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        except subprocess.TimeoutExpired:
            raise GitError(tr("Git no ha respondido a tiempo")) from None

    @staticmethod
    def _output(result):
        if result.returncode:
            raise GitError(_text(result.stderr).strip() or tr("Error de Git"))
        return result.stdout

    def create(self):
        """A new repository in ``root``. The name of the first branch is the choice of the user;
        their template is not used: its hooks would not run in the versions of abSCADA."""
        self._output(self._run(["init", "-q", "--template="], personal=True, folder=self.root,
                               environment={"GIT_CEILING_DIRECTORIES": str(self.root.parent)}))

    def __enter__(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="abscada-git-", ignore_cleanup_errors=True)
        try:
            self._open()
        except BaseException:
            self._temporary.cleanup()
            raise
        return self

    def __exit__(self, *_):
        self._temporary.cleanup()

    def _open(self):
        self._folder, self._overrides = Path(self._temporary.name), {}
        # The path is explicit: a damaged .git must not lead to the repository of a parent folder.
        self._overrides = self._hooks_off()
        self.folder, self._common, self.format = _text(self._output(self._references(
            "rev-parse", "--absolute-git-dir", "--git-common-dir", "--show-object-format"))).splitlines()
        self.folder = Path(self.folder)
        # --git-common-dir may be relative to the folder of the command.
        self._common = self._folder / self._common
        self.no_object = "0" * hashlib.new(self.format, usedforsecurity=False).digest_size * 2
        self._own = self._folder / "own"
        self._output(self._run(["-c", "init.defaultBranch=main", "init", "-q", "--bare", "--template=",
                                *([] if self.format == "sha1" else [f"--object-format={self.format}"]), str(self._own)]))
        for source in (self._common / "shallow", *self.folder.glob("sharedindex.*")):
            if source.is_file():
                shutil.copyfile(source, self._own / source.name)
        self._index = self._folder / "index"

    def _hooks_off(self):
        """Hooks can be files, or commands declared in the configuration as hook.<name>.command.
        The first are looked for in an empty folder; the second can only be disabled by name."""
        listed = self._output(self._references("config", "--list", "--name-only", "-z"))
        settings = {"core.hooksPath": str(self._folder / "no-hooks")}
        for key in _text(listed).split("\0"):
            section, _, rest = key.partition(".")
            if section == "hook" and "." in rest:
                settings[f"hook.{rest.rpartition('.')[0]}.enabled"] = "false"
        return {"GIT_CONFIG_COUNT": str(len(settings)),
                **{f"GIT_CONFIG_{part}_{number}": value for number, setting in enumerate(settings.items())
                   for part, value in zip(("KEY", "VALUE"), setting)}}

    def _references(self, *args, environment=None):
        return self._run(args, environment={"GIT_DIR": str(self.root / ".git"), **self._overrides, **(environment or {})})

    def git(self, *args, input=b"", index=None, **options):
        """A command over the objects of the repository, from the empty one."""
        return self._output(self._git(*args, input=input, index=index, **options))

    def _git(self, *args, input=b"", index=None, environment=None, **options):
        return self._run(args, input=input, environment={
            "GIT_DIR": str(self._own), "GIT_OBJECT_DIRECTORY": str(self._common / "objects"),
            "GIT_INDEX_FILE": str(index or self._index), **(environment or {})}, **options)

    # ------------------------------------------------------------------ reading
    def head(self):
        """The current commit, or None before the first one."""
        return _text(self._references("rev-parse", "--verify", "-q", "HEAD").stdout).strip() or None

    def files(self, commit):
        """{file: (mode, object)} of a commit."""
        found = {}
        for line in _text(self.git("ls-tree", "-r", "-z", commit)).split("\0") if commit else ():
            if line:
                entry, _, name = line.partition("\t")
                mode, _, identifier = entry.split(" ")
                found[name] = mode, identifier
        return found

    def ignored(self, names):
        """The names the user keeps out of Git, also with the rules of their own configuration."""
        if not names:
            return set()
        exclude = self._common / "info" / "exclude"
        if exclude.is_file():
            (self._own / "info").mkdir(exist_ok=True)
            shutil.copyfile(exclude, self._own / "info" / "exclude")
        result = self._git("check-ignore", "-z", "--stdin", input=_bytes("\0".join("./" + name for name in sorted(names))),
                           index=self.folder / "index", environment={"GIT_WORK_TREE": str(self.root)}, folder=self.root, personal=True)
        if result.returncode not in (0, 1):
            self._output(result)
        return {name.removeprefix("./") for name in _text(result.stdout).split("\0") if name}

    # ------------------------------------------------------------------ writing
    def identifier(self, content):
        """The name Git gives to that content."""
        return hashlib.new(self.format, b"blob %d\0" % len(content) + content, usedforsecurity=False).hexdigest()

    def store(self, contents):
        """Keep each content exactly as it is, without the filters or line endings of a checkout."""
        folder = self._folder / "contents"
        folder.mkdir()
        for number, content in enumerate(contents):
            (folder / str(number)).write_bytes(content)
        self.git("hash-object", "-w", "--no-filters", "--stdin-paths", folder=folder,
                 input=b"".join(b"%d\n" % number for number in range(len(contents))))

    def _entries(self, entries):
        """Changes for ``update-index``: {file: (mode, object), or None to remove it}. Removals go
        first, for a file that gives way to a folder with its name."""
        ordered = sorted(entries.items(), key=lambda item: (item[1] is not None, item[0]))
        return _bytes("".join("{} {}\t{}\0".format(*(entry or ("0", self.no_object)), name) for name, entry in ordered))

    def commit(self, parent, entries, message, author, when):
        """The commit that follows ``parent`` with those changes, as the last of the branch."""
        if parent:
            self.git("read-tree", parent)
        self.git("update-index", "-z", "--index-info", input=self._entries(entries))
        tree = _text(self.git("write-tree")).strip()
        name, email = author
        identity = {f"GIT_{who}_{what}": value for who in ("AUTHOR", "COMMITTER")
                    for what, value in (("NAME", name), ("EMAIL", email), ("DATE", when))}
        commit = _text(self.git("commit-tree", tree, *(["-p", parent] if parent else []), "-F", "-",
                                input=_bytes(message + "\n"), environment=identity)).strip()
        # Fails if somebody has moved the branch meanwhile: nothing of theirs is lost.
        self._output(self._references("update-ref", "-m", "commit: " + message.splitlines()[0], "HEAD", commit,
                                      parent or self.no_object, environment=identity))
        return commit

    def update_user_index(self, entries):
        """The index of the user, only for those files. Raises IndexLocked."""
        index = self.folder / "index"
        result = self._git("-c", "core.splitIndex=false", "update-index", "-z", "--index-info", input=self._entries(entries), index=index)
        if result.returncode and b"index.lock" in result.stderr:
            raise IndexLocked(tr("Otro programa de Git tiene bloqueado {path}", path=index.with_name("index.lock")))
        self._output(result)

    def pack(self, commit):
        """Git porcelain packs the loose objects now and then; these commands do not. Nothing is
        deleted that is not already in a pack."""
        objects = self._common / "objects"
        sample = objects / "17"       # what Git looks at: one folder of the 256
        if not sample.is_dir() or sum(1 for _ in sample.iterdir()) * 256 <= _LOOSE_OBJECTS:
            return
        self.git("pack-objects", "-q", "--revs", "--unpacked", str(objects / "pack" / "pack"), input=_bytes(commit + "\n"))
        self.git("prune-packed", "-q")
