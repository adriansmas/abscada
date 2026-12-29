"""Texts of the screens are never cut, also with the wider letters of another system."""
from pathlib import Path

import pytest
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QFontMetricsF
from PySide6.QtWidgets import QApplication

from abscada import graphics, paint_objects
from abscada.paint_objects import font, wrapped_size
from abscada.project import Project


@pytest.fixture(autouse=True)
def app():
    yield QApplication.instance() or QApplication([])


def test_a_text_that_does_not_fit_gets_smaller_and_the_others_stay():
    family = QApplication.font().family()
    assert wrapped_size(family, 12, False, "Sí", 200, 20) == 12
    assert wrapped_size(family, 12, False, "Sí", 200, 8) == 12          # one line higher than its box: as always
    assert wrapped_size(family, 12, False, "uno dos tres cuatro", 60, 200) == 12      # it has more lines
    small = wrapped_size(family, 12, True, "SIN ALARMA", 60, 20)
    assert small < 12
    box = QFontMetricsF(font(family, small, True)).boundingRect(QRectF(0, 0, 60, 1000), Qt.TextFlag.TextWordWrap, "SIN ALARMA")
    assert box.width() <= 60 and box.height() <= 20
    assert wrapped_size(family, 12, True, "W" * 500, 40, 20) == 5       # there is no letter for that


def test_two_lines_that_are_close_together_are_still_two(monkeypatch):
    """With the letters of Windows, two lines measure a little less than twice one line."""
    class Metrics:
        def __init__(self, size):
            self.size = size

        def height(self):
            return self.size + 2

        def boundingRect(self, room, flags, text):
            wide = self.size * 6
            return QRectF(0, 0, wide, self.size + 2) if wide <= room.width() else QRectF(0, 0, wide / 2, 2 * self.size + 3)
    monkeypatch.setattr(paint_objects, "_metrics", lambda family, size, bold: Metrics(size))
    assert wrapped_size("of a test", 12, True, "SIN ALARMA", 60, 20) == 10


@pytest.mark.parametrize("example", ["hydro", "brewery", "beckhoff", "showcase"])
def test_no_text_of_the_examples_is_cut(example, monkeypatch):
    asked = []

    def noted(family, size, bold, text, width, height):
        fitted = wrapped_size(family, size, bold, text, width, height)
        if text and width > 0:
            asked.append((text, fitted, width, height, QFontMetricsF(font(family, fitted, bold))))
        return fitted
    monkeypatch.setattr(graphics, "wrapped_size", noted)
    project = Project.load(Path(__file__).parents[1] / "examples" / example)
    from abscada.runtime_window import RuntimeWindow
    window = RuntimeWindow(project)
    window.resize(1600, 900); window.show()
    try:
        for name in project.screens:
            window.select_screen(name)
            QApplication.processEvents(); window.grab()
    finally:
        window.close()
    assert asked
    for text, size, width, height, metrics in asked:
        box = metrics.boundingRect(QRectF(0, 0, width, 100000), Qt.TextFlag.TextWordWrap, text)
        assert box.width() <= width and (box.height() <= height or box.height() < 1.5 * metrics.height()), (text, size)
        assert size >= 7, text
