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
