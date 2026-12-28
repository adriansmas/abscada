"""Cyclic garbage is collected in the interface thread only.

Python runs its cycle collector in whatever thread happens to allocate. Runtime and Studio have
threads for communications, the archive, scripts and Git: if one of them collected a closed window
that was part of a cycle, Qt would destroy the widgets outside their thread and the program would
crash. Here the automatic collector is off and a timer of the interface thread does its work.
"""
import gc

from PySide6.QtCore import QTimer

PERIOD_MS = 1000
# Passes between collections of the middle and the oldest generation.
MIDDLE_EVERY, OLDEST_EVERY = 10, 60


class InterfaceCollector(QTimer):
    """Create it in the interface thread; it lives as long as ``parent`` (the application)."""

    def __init__(self, parent):
        super().__init__(parent)
        self.passes = 0
        gc.disable()
        self.timeout.connect(self.collect)
        self.start(PERIOD_MS)

    def collect(self):
        self.passes += 1
        generation = 2 if self.passes % OLDEST_EVERY == 0 else 1 if self.passes % MIDDLE_EVERY == 0 else 0
        gc.collect(generation)
