"""Limits of the numbers of an element: position, size, text. One source for the drawing tools, the
inspector, the handles and the validation of the project. No Qt."""
from .i18n import tr

MAX_COORDINATE = 10000           # of a position or a size, in pixels
SMALLEST = (1, 1)
# These show controls of their own that do not fit in less.
SMALLEST_VIEWER = (400, 280)
FONT_SIZE = (8, 72)              # pixels
DECIMALS = (0, 10)               # shown in a value
VIEWERS = {"trend", "alarm_view"}


def minimum_size(kind):
    """(width, height) of the smallest element of a kind that can be drawn."""
    return SMALLEST_VIEWER if kind in VIEWERS else SMALLEST


def check_size(kind, width, height):
    """Raise if a viewer does not fit in that size. The other elements of old projects may
    measure less than a pixel; Studio does not create them."""
    least = minimum_size(kind)
    if kind in VIEWERS and (width < least[0] or height < least[1]):
        raise ValueError(tr("El visor necesita al menos {width} × {height}", width=least[0], height=least[1]))
