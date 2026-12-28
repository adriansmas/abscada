"""Limits of the position and size of an element. One source for the drawing tools, the
inspector, the handles and the validation of the project. No Qt."""
from .i18n import tr

MAX_COORDINATE = 10000           # of a position or a size, in pixels
SMALLEST = (1, 1)
# These show controls of their own that do not fit in less.
SMALLEST_VIEWER = (400, 280)
VIEWERS = {"trend", "alarm_view"}


def minimum_size(kind):
    """(width, height) of the smallest element of a kind that can be drawn."""
    return SMALLEST_VIEWER if kind in VIEWERS else SMALLEST


def check_size(kind, width, height):
    """Raise if an element cannot be that size. Fractions of a pixel in old projects are
    accepted; Studio does not create them."""
    if width <= 0 or height <= 0:
        raise ValueError(tr("El ancho y el alto deben ser mayores que cero"))
    least = minimum_size(kind)
    if kind in VIEWERS and (width < least[0] or height < least[1]):
        raise ValueError(tr("El visor necesita al menos {width} × {height}", width=least[0], height=least[1]))
