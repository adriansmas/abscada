"""A JSON file with credentials that several programs change at once. No GUI dependencies.

Studio, Runtime and their threads write the accounts and the passwords of a project one change at a
time. Whoever reads, changes and writes without holding the lock all along loses what somebody else
wrote in between, so there is no way to write here other than ``change``.
"""
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from .durable import file_lock, replace, sync, sync_directory


def write_private(path, data):
    """Whole or not at all, and readable only by this account (mkstemp creates it so)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.stem}-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            sync(stream)
        replace(temporary, path)
        sync_directory(path.parent)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


class LockedJson:
    """``legacy``: where an older version kept it, and ``migrate(content)``, which returns the content
    to keep here and, if any, what has to stay there."""

    def __init__(self, path, empty, legacy=None, migrate=None):
        self.path = Path(path)
        self._empty, self._legacy, self._migrate = empty, legacy, migrate
        self._lock_path = self.path.with_name(f".{self.path.stem}.lock")

    def read(self):
        if self._to_migrate():
            with file_lock(self._lock_path):
                self._move_legacy()
        return self._content()

    @contextmanager
    def change(self):
        """The content, to modify it in the block; it is written at the end unless the block fails."""
        with file_lock(self._lock_path):
            self._move_legacy()
            data = self._content()
            yield data
            write_private(self.path, data)

    def _content(self):
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else self._empty()

    def _to_migrate(self):
        return self._legacy is not None and not self.path.exists() and self._legacy.exists()

    def _move_legacy(self):
        if not self._to_migrate():
            return
        moved, kept = self._migrate(json.loads(self._legacy.read_text(encoding="utf-8")))
        if moved:
            write_private(self.path, moved)
        if kept:
            write_private(self._legacy, kept)
        else:
            self._legacy.unlink()
