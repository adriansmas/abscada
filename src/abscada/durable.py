"""Writes that survive a power cut, and a lock shared by processes. No GUI dependencies."""
import os
import time
from contextlib import contextmanager
from pathlib import Path
from .i18n import tr

# Windows refuses to replace or delete a file while another program (an antivirus, a backup,
# a reader) has it open; those programs let go of it in a moment.
_SHARING_SECONDS = 2


def sync(stream):
    """Data of an open file on disk before it is renamed over the original: otherwise the
    rename can reach the disk first and leave an empty or zero-filled file after a cut."""
    stream.flush()
    os.fsync(stream.fileno())


def write_synced(path, data):
    with open(path, "wb") as stream:
        stream.write(data)
        sync(stream)


def sync_directory(path):
    """The rename itself on disk (POSIX); Windows commits renames with the file system."""
    if os.name == "nt":
        return
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _patiently(action, *arguments):
    """``action``, repeated for a moment on Windows while another program holds the file."""
    deadline = time.monotonic() + _SHARING_SECONDS
    while True:
        try:
            return action(*arguments)
        except PermissionError:
            if os.name != "nt" or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def read(path):
    return _patiently(Path(path).read_bytes)


def replace(source, target):
    _patiently(os.replace, source, target)


def remove(path):
    _patiently(os.unlink, path)


def _try_lock(stream):
    try:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except (BlockingIOError, PermissionError):
        return False


def _still_there(stream, path):
    """The locked file is the one with that name: its last owner may have deleted it while this
    process waited. Windows does not delete a file that somebody has open."""
    if os.name == "nt":
        return True
    try:
        return os.path.samestat(os.fstat(stream.fileno()), os.stat(path))
    except FileNotFoundError:
        return False


@contextmanager
def file_lock(path, timeout=10, transient=False):
    """Exclusive lock between processes, and between threads, while the block runs.

    The operating system holds it and releases it when its process dies, so a file left
    behind by a crash never blocks anybody. A ``transient`` lock deletes its file at the end.
    Raises TimeoutError when another owner keeps it longer than ``timeout`` seconds."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    while True:
        stream = _patiently(lambda: open(path, "a+b", buffering=0))
        try:
            if _try_lock(stream) and _still_there(stream, path):
                break
        except BaseException:
            stream.close()
            raise
        stream.close()
        if time.monotonic() >= deadline:
            raise TimeoutError(tr("Otro programa mantiene bloqueado {path}", path=path))
        time.sleep(0.02)
    try:
        yield
    finally:
        if transient and os.name != "nt":
            _discard(path)   # while it is still ours: nobody else can have locked it
        stream.close()
        if transient and os.name == "nt":
            _discard(path)


def _discard(path):
    try:
        os.unlink(path)
    except OSError:
        pass
