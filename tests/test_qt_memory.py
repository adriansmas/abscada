"""Closed windows are never destroyed by the thread that happens to collect garbage."""
import gc
import threading

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication, QWidget
from abscada import qt_memory


def test_only_the_interface_thread_destroys_windows(monkeypatch):
    app = QApplication.instance() or QApplication([])
    destroyed = []

    class Closed(QWidget):
        def __init__(self):
            super().__init__()
            self.cycle = self

        def __del__(self):
            destroyed.append(threading.current_thread())

    monkeypatch.setattr(qt_memory, "PERIOD_MS", 0)
    enabled = gc.isenabled()
    gc.enable()
    parent = QObject()
    try:
        collector = qt_memory.InterfaceCollector(parent)
        assert not gc.isenabled()
        Closed()
        # As busy as a communications thread: with the automatic collector this destroys the window.
        worker = threading.Thread(target=lambda: [[[]] for _ in range(200_000)])
        worker.start(); worker.join()
        assert destroyed == []
        while collector.passes < qt_memory.OLDEST_EVERY:
            app.processEvents()
        assert destroyed == [threading.main_thread()]
    finally:
        parent.deleteLater()
        (gc.enable if enabled else gc.disable)()


def test_the_program_installs_it(monkeypatch):
    import inspect
    from abscada import __main__
    assert "InterfaceCollector(app)" in inspect.getsource(__main__.main)
