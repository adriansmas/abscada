"""Test-only PLC server. Application transport is always real S7 TCP."""
import gc
import os
import socket
import sys
import threading
import traceback
from pathlib import Path
import pytest

# Messages are asserted in Spanish, the source language, whatever the developer's own setting.
os.environ["ABSCADA_LANG"] = "es"
from abscada.project import Project
from plc_simulators.s7 import create_server


# Python may collect garbage in any thread, and destroying a forgotten Qt window outside the
# main one crashes the process, often many tests later. Here only the main thread collects.
gc.disable()


@pytest.fixture(autouse=True)
def collect_on_the_main_thread():
    yield
    if gc.get_count()[0] > 20_000:
        gc.collect()


REPOSITORY = Path(__file__).resolve().parents[1]
# What Python and pytest keep there, and Git when somebody looks at the changes meanwhile.
_OWN = {".git", ".pytest_cache", "__pycache__", ".coverage", "htmlcov"}
_written = []


def _watch(event, args):
    """Every file this process opens to write, creates, renames or deletes inside the repository."""
    if event == "open":
        path, mode, flags = args
        paths = (path,) if flags & (os.O_WRONLY | os.O_RDWR) else ()
    elif event in ("os.remove", "os.mkdir", "os.rmdir", "os.rename"):
        folders = 2 if event == "os.rename" else 1      # the last arguments: descriptors of folders
        if any(folder != -1 for folder in args[-folders:]):
            return                                      # rmtree: the names are relative to them
        paths = args[:folders]
    elif event == "sqlite3.connect":
        paths = () if "mode=ro" in str(args[0]) else (str(args[0]).removeprefix("file:").partition("?")[0],)
    else:
        return
    for path in paths:
        if isinstance(path, (str, bytes, os.PathLike)) and path != ":memory:":
            path = os.path.abspath(os.fsdecode(path))
            if path.startswith(str(REPOSITORY) + os.sep) and not _OWN & set(Path(path).parts):
                _written.append(f"{event} {path}")


sys.addaudithook(_watch)


def _repository():
    """The files that are not source: somebody may be editing that while the tests run."""
    found, source = {}, {str(REPOSITORY / name) for name in ("src", "tests", "docs")}
    for folder, folders, files in os.walk(REPOSITORY):
        folders[:] = [name for name in folders if name not in _OWN and os.path.join(folder, name) not in source]
        for name in files:
            if name not in _OWN:
                status = os.stat(os.path.join(folder, name))
                found[os.path.join(folder, name)] = status.st_mtime_ns, status.st_size
        found[folder] = None
    return found


@pytest.fixture(scope="session", autouse=True)
def repository_left_as_it_was():
    """Also what a program started by a test does there, which this process does not see."""
    before = _repository()
    yield
    after = _repository()
    changed = sorted(path for path in before.keys() | after.keys() if before.get(path, "") != after.get(path, ""))
    if changed:
        pytest.fail("Las pruebas han dejado cambios en el repositorio:\n" + "\n".join(changed), pytrace=False)


@pytest.fixture(autouse=True)
def nothing_written_in_the_repository():
    """Tests that run at the same time would meet there. Work on a copy in tmp_path."""
    _written.clear()
    yield
    if _written:
        found, _written[:] = list(dict.fromkeys(_written)), []
        pytest.fail("La prueba ha escrito dentro del repositorio:\n" + "\n".join(found[:20]), pytrace=False)


@pytest.fixture(autouse=True)
def no_hidden_errors(monkeypatch):
    """An exception in a Qt slot, a timer or a thread fails the test: Qt only prints it, and with
    the handlers of the program installed it would open a dialog that nobody closes."""
    from abscada import app_logging
    errors = []

    def record(kind, value, trace, thread=None):
        errors.append("".join(traceback.format_exception(kind, value, trace)))
    monkeypatch.setattr(app_logging, "show_crash_dialog", record)
    # monkeypatch also puts the original handlers back after a test that runs the whole program.
    monkeypatch.setattr(sys, "excepthook", record)
    monkeypatch.setattr(threading, "excepthook", lambda args: record(args.exc_type, args.exc_value, args.exc_traceback))
    yield errors
    if errors:
        pytest.fail("Errores no controlados durante la prueba:\n" + "\n".join(errors), pytrace=False)


@pytest.fixture(autouse=True)
def no_unrecorded_edits(monkeypatch, no_hidden_errors):
    """Studio changes the project only through ``Window.change``, ``mutate`` or a live edit it
    records. A command that writes in the project on its own fails the test at the next step.
    A test that edits the model by hand must say so: ``window.history.reset(window.project)``."""
    if "abscada.ui" not in sys.modules:
        return
    from abscada.ui import Window

    def found(window, collections):
        no_hidden_errors.append("Cambios del proyecto fuera de Window.change: " + ", ".join(collections)
                                + "\n" + "".join(traceback.format_stack(limit=8)))
        window.history.reset(window.project)      # told once
    monkeypatch.setattr(Window, "unrecorded_edit", found)


@pytest.fixture(scope='session',autouse=True)
def isolated_studio_preferences(tmp_path_factory):
    from PySide6.QtCore import QSettings
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat,QSettings.Scope.UserScope,str(tmp_path_factory.mktemp('qt-preferences')))


@pytest.fixture
def plc_project(tmp_path):
    pytest.importorskip("snap7")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server, memory = create_server(port)
    project = Project.load(Path(__file__).resolve().parents[1] / "examples/demo"); project.root = tmp_path
    project.connections[0]["port"] = port
    try:
        yield project
    finally:
        server.stop()
        server.destroy()
