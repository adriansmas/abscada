"""Analog indicators: dial, semicircular panel meter and thermometer.

The geometry helpers have no Qt dependency so they can be validated and tested
alone; paint_gauge draws with a QPainter supplied by graphics.py.
"""
from functools import lru_cache
import math
from .geometry import DECIMALS
from .i18n import tr

STYLES = {"dial": tr("Esfera 240°"), "semi": tr("Semicírculo 180°"), "thermometer": tr("Termómetro")}
SWEEP = {"dial": 240.0, "semi": 180.0}
WARNING_COLOR = "#e5a339"
ALARM_COLOR = "#d64545"
FACE_COLOR = "#ffffff"
INK = "#273b53"


def nice_step(span, target_ticks=5):
    """Major tick spacing of 1, 2, 2.5 or 5 × 10^n giving about target_ticks intervals."""
    raw = span / max(1, target_ticks)
    magnitude = 10 ** math.floor(math.log10(raw))
    for factor in (1, 2, 2.5, 5, 10):
        if raw <= factor * magnitude:
            return factor * magnitude
    return 10 * magnitude


def ticks(low, high, target_ticks=5):
    step = nice_step(high - low, target_ticks)
    first = math.ceil(low / step - 1e-9) * step
    values, value = [], first
    while value <= high + step * 1e-6:
        values.append(round(value, 10))
        value += step
    return values, step


def fraction(value, low, high):
    try:
        return max(0.0, min(1.0, (float(value) - low) / (high - low)))
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0


def angle(style, frac):
    """Needle angle in degrees, Qt convention (0° = 3 o'clock, counter-clockwise positive)."""
    sweep = SWEEP[style]
    start = 90 + sweep / 2  # e.g. 210° for a 240° dial: lower-left
    return start - sweep * frac


def label(value, step):
    decimals = 0 if float(step).is_integer() else min(2, len(f"{step:g}".split(".")[-1]))
    return f"{value:.{decimals}f}"


def validate(element):
    style = element.get("gauge_style", "dial")
    if style not in STYLES:
        raise ValueError(tr("Estilo de indicador desconocido"))
    low, high = element.get("min", 0), element.get("max", 100)
    for key in ("min", "max", "warning", "alarm"):
        if key in element and (isinstance(element[key], bool) or not isinstance(element[key], (int, float))
                               or not math.isfinite(element[key])):
            raise ValueError(tr("{key}: se esperaba un número", key=key))
    if high <= low:
        raise ValueError(tr("El máximo del indicador debe ser mayor que el mínimo"))
    if "warning" in element and "alarm" in element and element["alarm"] < element["warning"]:
        raise ValueError(tr("El umbral de alarma no puede ser menor que el de aviso"))
    if not isinstance(element.get("decimals", 1), int) or not DECIMALS[0] <= element.get("decimals", 1) <= DECIMALS[1]:
        raise ValueError(tr("decimals debe estar entre 0 y 10"))


def linkable(project, tag):
    """The alarms whose threshold can be a limit of an indicator of ``tag``: it marks from a value up."""
    return [alarm for alarm in project.alarms["items"] if alarm.get("tag") == tag and alarm.get("condition") == "high"]


def with_limits(element, project):
    """The indicator with ``limits`` turned into the current ``warning`` and ``alarm`` values.

    ``limits`` = ``{"warning": alarm id, "alarm": alarm id}`` (either or both) links a band to the
    threshold of an alarm. Without it the numbers of the element are independent of the alarms."""
    limits = element.get("limits")
    if not limits:
        return element
    thresholds = {alarm["id"]: alarm.get("threshold", 0) for alarm in project.alarms["items"] if alarm["id"] in limits.values()}
    return {**element, **{band: thresholds[alarm] for band, alarm in limits.items() if alarm in thresholds}}


def validate_limits(element, project):
    limits = element.get("limits")
    if limits is None:
        return
    if not isinstance(limits, dict) or not set(limits) <= {"warning", "alarm"} or not all(isinstance(value, str) for value in limits.values()):
        raise ValueError(tr("limits debe indicar una alarma para warning, para alarm o para las dos"))
    possible = {alarm["id"] for alarm in linkable(project, element.get("tag", ""))}
    known = {alarm["id"] for alarm in project.alarms["items"]}
    for band, alarm in limits.items():
        if band in element:
            raise ValueError(tr("{band}: escribe un número o vincula una alarma, no las dos cosas", band=band))
        name = tr("El límite de aviso") if band == "warning" else tr("El límite de alarma")
        if alarm not in known:
            raise ValueError(tr("{limit} sale de la alarma «{alarm}», que no existe: elige otra o ponle un valor propio", limit=name, alarm=alarm))
        if alarm not in possible:
            raise ValueError(tr("{limit} sale de la alarma «{alarm}», que debe ser «Mayor o igual» y de la variable del indicador: elige otra o ponle un valor propio",
                                limit=name, alarm=alarm))
    validate(with_limits(element, project))


# --------------------------------------------------------------------------
# Painting (Qt imported lazily so the helpers above stay Qt-free)
#
# The face with its scale, zones, labels and caption is the same at every value: it is drawn
# once, kept as a picture and replayed. Only the pointer and the reading are drawn each time.
# --------------------------------------------------------------------------
def paint_gauge(painter, e, rect, value, good, design):
    from PySide6.QtCore import Qt
    from .paint_objects import color, font, pen, rectangle

    style = e.get("gauge_style", "dial")
    low, high = float(e.get("min", 0)), float(e.get("max", 100))
    frac = 0.4 if design else fraction(value, low, high)
    pointer = e.get("color", "#c0392b") if (good or design) else "#97a9ba"
    reading = "—"
    if not design and good and value is not None:
        try:
            reading = f"{float(value):.{int(e.get('decimals', 1))}f}"
        except (TypeError, ValueError):
            pass
    reading = f"{reading} {e.get('unit', '')}".strip()
    reading_color = color(INK if good or design else "#b57519")
    family = painter.font().family()
    width, height, caption = rect.width(), rect.height(), e.get("text", "")
    painter.save()
    painter.translate(rect.x(), rect.y())
    painter.drawPicture(0, 0, _face(style, width, height, low, high, e.get("warning"), e.get("alarm"), caption, family))
    if style == "thermometer":
        g = Thermometer(width, height, caption)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color(pointer))
        side = g.bulb - 6
        painter.drawEllipse(rectangle(g.cx - side / 2, g.bulb_y - side / 2, side, side))
        inner, y = g.tube_w * 0.5, g.y(frac)
        painter.drawRect(rectangle(g.cx - inner / 2, y, inner, g.bulb_y - y))
        painter.setPen(reading_color)
        painter.setFont(font(family, max(6, g.reading_h * 0.8), True))
        painter.drawText(rectangle(0, height - g.reading_h - 2, width, g.reading_h), Qt.AlignmentFlag.AlignCenter, reading)
        painter.restore()
        return
    radius, cx, cy = _round_geometry(style, width, height)
    painter.setPen(reading_color)
    if style == "semi":
        # Caption on the left and reading on the right of the strip below the pivot.
        strip_h = height - cy - 10
        painter.setFont(font(family, max(6, min(strip_h * 0.62, radius * 0.15)), True))
        side = Qt.AlignmentFlag.AlignRight if caption else Qt.AlignmentFlag.AlignHCenter
        painter.drawText(rectangle(12, cy + 6, width - 24, strip_h), side | Qt.AlignmentFlag.AlignVCenter, reading)
    else:
        # Caption just under the hub, reading below it: the needle never crosses either.
        painter.setFont(font(family, max(6, radius * 0.19), True))
        painter.drawText(rectangle(cx - radius * 0.62, cy + radius * 0.32, radius * 1.24, radius * 0.25), Qt.AlignmentFlag.AlignCenter, reading)
    if not design and not good:
        painter.setPen(color("#b57519"))
        painter.setFont(font(family, max(6, radius * 0.2), True))
        painter.drawText(rectangle(width - radius * 0.35, 0, radius * 0.35, radius * 0.3), Qt.AlignmentFlag.AlignCenter, "!")
    # Needle and hub
    painter.translate(cx, cy)
    hub = radius * 0.08
    painter.rotate(-angle(style, frac))
    painter.setPen(pen(pointer, max(1.5, radius * 0.035), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawLine(_segment(-radius * 0.14, radius * 0.84))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color("#34495e"))
    painter.drawEllipse(rectangle(-hub, -hub, 2 * hub, 2 * hub))
    painter.restore()


@lru_cache(256)
def _segment(start, end):
    from PySide6.QtCore import QLineF
    return QLineF(start, 0, end, 0)


def _round_geometry(style, width, height):
    """Radius and centre. A semicircle only needs a bit more than half its height, and leaves a
    strip under the pivot for caption and reading."""
    if style == "semi":
        radius = min(width / 2 - 10, height - max(18.0, height * 0.2) - 14)
        return radius, width / 2, 8 + radius
    radius = min(width, height) / 2 - 4
    return radius, width / 2, 4 + radius


class Thermometer:
    def __init__(self, width, height, caption):
        self.reading_h = max(14.0, height * 0.1)
        self.caption_h = self.reading_h if caption else 0.0
        self.bulb = min(width * 0.32, (height - self.caption_h - self.reading_h) * 0.18)
        self.tube_w = self.bulb * 0.48
        self.cx = width * 0.38
        self.tube_top = self.caption_h + 4 + self.tube_w / 2
        self.bulb_y = height - self.reading_h - self.bulb / 2 - 4
        self.tube_bottom = self.bulb_y - self.bulb * 0.35

    def y(self, frac):
        length = self.tube_bottom - self.tube_top - self.tube_w * 0.3
        return self.tube_bottom - self.tube_w * 0.3 - length * frac


def _scale(low, high):
    """``(value, is_major)`` of every tick, four minor ones between each two with label."""
    marks, step = ticks(low, high)
    minor = step / 5
    value = math.ceil(low / minor - 1e-9) * minor
    while value <= high + minor * 1e-6:
        yield value, any(abs(value - m) < minor * 1e-3 for m in marks), step
        value += minor


@lru_cache(512)
def _face(style, width, height, low, high, warning, alarm, caption, family):
    from PySide6.QtGui import QPainter, QPicture

    zones = [(warning, high if alarm is None else alarm, WARNING_COLOR)] if warning is not None else []
    if alarm is not None:
        zones.append((alarm, high, ALARM_COLOR))
    zones = [(fraction(a, low, high), fraction(b, low, high), color) for a, b, color in zones]
    picture = QPicture()
    painter = QPainter(picture)
    paint = _thermometer_face if style == "thermometer" else _round_face
    paint(painter, style, width, height, low, high, [zone for zone in zones if zone[1] > zone[0]], caption, family)
    painter.end()
    return picture


def _round_face(painter, style, width, height, low, high, zones, caption, family):
    from PySide6.QtCore import QPointF, QRectF, Qt
    from .paint_objects import color, font, pen

    sweep = SWEEP[style]
    radius, cx, cy = _round_geometry(style, width, height)
    face = QRectF(cx - radius, cy - radius, 2 * radius, 2 * radius)
    painter.setPen(pen("#9fb0c0", max(1.0, radius * 0.03)))
    painter.setBrush(color(FACE_COLOR))
    if style == "semi":
        painter.drawRoundedRect(QRectF(1, 1, width - 2, height - 2), 8, 8)
    else:
        painter.drawEllipse(face)

    start = 90 + sweep / 2
    arc_rect = face.adjusted(radius * 0.12, radius * 0.12, -radius * 0.12, -radius * 0.12)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for a, b, zone_color in zones:
        painter.setPen(pen(zone_color, radius * 0.09, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
        painter.drawArc(arc_rect, int((start - sweep * a) * 16), int(-sweep * (b - a) * 16))

    painter.setPen(pen(INK, max(1.0, radius * 0.018)))
    painter.drawArc(arc_rect, int(start * 16), int(-sweep * 16))
    painter.setFont(font(family, max(6, radius * 0.13)))
    for value, major, step in _scale(low, high):
        theta = math.radians(angle(style, fraction(value, low, high)))
        outer = radius * 0.88
        inner = radius * (0.72 if major else 0.80)
        painter.setPen(pen(INK, max(1.0, radius * (0.022 if major else 0.012))))
        painter.drawLine(QPointF(cx + outer * math.cos(theta), cy - outer * math.sin(theta)),
                         QPointF(cx + inner * math.cos(theta), cy - inner * math.sin(theta)))
        if major:
            text_r = radius * 0.56
            box = QRectF(cx + text_r * math.cos(theta) - radius * 0.22, cy - text_r * math.sin(theta) - radius * 0.09,
                         radius * 0.44, radius * 0.18)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, label(value, step))
    if caption:
        painter.setPen(color("#63768b"))
        if style == "semi":
            strip = QRectF(12, cy + 6, width - 24, height - cy - 10)
            painter.setFont(font(family, max(6, min(strip.height() * 0.62, radius * 0.15) * 0.7)))
            painter.drawText(strip, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, caption)
        else:
            painter.setFont(font(family, max(6, radius * 0.12)))
            painter.drawText(QRectF(cx - radius * 0.62, cy + radius * 0.13, radius * 1.24, radius * 0.17), Qt.AlignmentFlag.AlignCenter, caption)


def _thermometer_face(painter, style, width, height, low, high, zones, caption, family):
    from PySide6.QtCore import QPointF, QRectF, Qt
    from .paint_objects import color, font, pen

    g = Thermometer(width, height, caption)
    painter.setPen(pen("#9fb0c0", 1.5))
    painter.setBrush(color(FACE_COLOR))
    painter.drawRoundedRect(QRectF(g.cx - g.tube_w / 2, g.tube_top - g.tube_w / 2, g.tube_w, g.tube_bottom - g.tube_top + g.tube_w), g.tube_w / 2, g.tube_w / 2)
    painter.drawEllipse(QPointF(g.cx, g.bulb_y), g.bulb / 2, g.bulb / 2)
    painter.setPen(Qt.PenStyle.NoPen)
    for a, b, zone_color in zones:
        painter.setBrush(color(zone_color))
        painter.drawRect(QRectF(g.cx - g.tube_w / 2 - g.tube_w * 0.45, g.y(b), g.tube_w * 0.25, g.y(a) - g.y(b)))
    painter.setFont(font(family, max(6, min(width * 0.11, height * 0.05))))
    for value, major, step in _scale(low, high):
        y = g.y(fraction(value, low, high))
        x = g.cx + g.tube_w / 2 + 3
        painter.setPen(pen(INK, 1.5 if major else 1))
        painter.drawLine(QPointF(x, y), QPointF(x + g.tube_w * (0.6 if major else 0.3), y))
        if major:
            painter.drawText(QRectF(x + g.tube_w * 0.7, y - 8, width - x - g.tube_w * 0.7, 16),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label(value, step))
    if caption:
        painter.setPen(color("#63768b"))
        painter.setFont(font(family, max(6, g.caption_h * 0.75)))
        painter.drawText(QRectF(0, 0, width, g.caption_h), Qt.AlignmentFlag.AlignCenter, caption)
