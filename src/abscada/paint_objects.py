"""Colours, pens, fonts and rectangles for painting, built once and shared.

PySide6 lets go of the interpreter lock each time one of these objects is built, and a thread
busy with communications may take it for several milliseconds. A screen with 100 texts built
over a thousand of them at each refresh: 18 ms of painting became more than one second with two
connections decoding data at full speed. Painting with objects that already exist never waits.

They are shared: never modify what these functions return, ask for another one.
"""
from functools import lru_cache
from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QPen


@lru_cache(4096)
def color(name, darker=0, lighter=0):
    value = QColor(name)
    if darker:
        value = value.darker(darker)
    return value.lighter(lighter) if lighter else value


@lru_cache(4096)
def pen(name, width=1, style=Qt.PenStyle.SolidLine, cap=Qt.PenCapStyle.SquareCap, join=Qt.PenJoinStyle.BevelJoin, darker=0, lighter=0):
    return QPen(color(name, darker, lighter), width, style, cap, join)


@lru_cache(1024)
def brush(name, style):
    return QBrush(color(name), style)


@lru_cache(4096)
def rectangle(x, y, w, h):
    return QRectF(x, y, w, h)


@lru_cache(4096)
def is_dark(name):
    return color(name).lightness() < 110


@lru_cache(1024)
def _font(family, pixels, bold):
    result = QFont(family)
    result.setPixelSize(pixels)
    result.setBold(bold)
    return result


def font(family, pixels, bold=False):
    return _font(family, max(1, int(pixels)), bool(bold))


@lru_cache(1024)
def _metrics(family, pixels, bold):
    return QFontMetricsF(font(family, pixels, bold))


@lru_cache(16384)
def text_width(family, pixels, bold, text):
    return _metrics(family, max(1, int(pixels)), bool(bold)).horizontalAdvance(text)


@lru_cache(4096)
def wrapped_size(family, size, bold, text, width, height):
    """The size of letter, ``size`` or less, with which ``text`` is not cut when it goes on in the next
    lines: the letters of another system are wider. A single line higher than its box stays as it is."""
    if width <= 0 or not text:
        return size
    for smaller in range(int(size), 5, -1):
        metrics = _metrics(family, smaller, bool(bold))
        needed = metrics.boundingRect(QRectF(0, 0, width, 100000), Qt.TextFlag.TextWordWrap, text)
        if needed.width() <= width and (needed.height() <= height or needed.height() < 1.5 * metrics.height()):
            return size if smaller == int(size) else smaller
    return min(size, 5)
