"""The drawing area of a trend: axes, curves, invalid stretches and holes, zoom and cursor.

It knows nothing about archives, variables or languages. ``segments`` turns the rows of a curve
into what is drawn; ``TrendPlot`` places axes and labels from the real size of their texts, so
every figure that is shown is shown whole, and draws only valid data.
"""
import bisect
from dataclasses import dataclass, field
import math
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QFontMetricsF, QPainter, QPainterPath
from PySide6.QtWidgets import QSizePolicy, QWidget
from .local_time import local_time
from .paint_objects import brush, color, pen

DAY = 86400
TIME_STEPS = [m * f for m in (0.001, 0.01, 0.1) for f in (1, 2, 5)] + [
    1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200,
    DAY, 2 * DAY, 7 * DAY, 14 * DAY, 30 * DAY, 90 * DAY, 180 * DAY, 365 * DAY]
LOST_COLOR = "#b3541e"


@dataclass
class Axis:
    id: str
    title: str
    right: bool = False
    visible: bool = True
    low: float = 0.0
    high: float = 100.0
    whole: bool = False      # only whole values: its curves are bool


@dataclass
class Curve:
    axis: str
    color: str
    width: float = 2
    segments: list = field(default_factory=list)   # lists of (time, value), all of them valid
    invalid: list = field(default_factory=list)    # (from, to): no valid data
    lost: list = field(default_factory=list)       # (from, to): there were changes nobody kept


def segments(rows, stepped=False, start=None, until=None):
    """``(segments, invalid, lost)`` of the ordered ``rows`` of a variable.

    Only good numeric values become points. ``stepped``: each value holds until the next row,
    as in a list of changes. ``until``: the last row still holds then. ``start``: nothing
    is drawn before it; a row from before gives the value the curve starts with. A row with
    ``lost`` comes after a hole: what happened between the previous one and it is not known."""
    result, invalid, lost = [], [], []
    points, invalid_since, previous = [], None, None
    for row in rows:
        at = row["recorded_at"] if start is None else max(row["recorded_at"], start)
        if row.get("lost") and previous is not None:
            if points:
                result.append(points); points = []
            if invalid_since is not None:
                invalid.append((invalid_since, previous)); invalid_since = None
            lost.append((previous, at))
        elif stepped and points:
            points.append((at, points[-1][1]))
        previous = at
        value = row["numeric"]
        if row["quality"] != "good" or value is None:
            if points:
                result.append(points); points = []
            if invalid_since is None:
                invalid_since = at
            continue
        if invalid_since is not None:
            invalid.append((invalid_since, at)); invalid_since = None
        points.append((at, value))
    if points:
        if until is not None and until > points[-1][0]:
            points.append((until, points[-1][1]))
        result.append(points)
    if invalid_since is not None:
        invalid.append((invalid_since, previous if until is None else max(until, previous)))
    return result, invalid, lost


def reduce_points(points, start, seconds_per_pixel, columns):
    """The first, lowest, highest and last of the ``(time, value)`` points of each pixel column,
    in their order: the drawing is the same and no spike is lost."""
    if len(points) <= 4 * columns:
        return points
    result, column, bucket = [], None, []

    def flush():
        if len(bucket) <= 4:
            result.extend(bucket)
            return
        values = [value for _, value in bucket]
        keep = {0, len(bucket) - 1, values.index(min(values)), values.index(max(values))}
        result.extend(bucket[i] for i in sorted(keep))
    for point in points:
        here = int((point[0] - start) / seconds_per_pixel)
        if here != column:
            if bucket:
                flush()
            column, bucket = here, []
        bucket.append(point)
    flush()
    return result


def value_ticks(low, high, pixels, spacing, whole=False):
    """``[(value, text)]`` at round values, at least ``spacing`` pixels apart."""
    span = high - low
    if not (span > 0 and math.isfinite(span)) or pixels <= 0:
        return []
    least = span * spacing / pixels
    power = 10.0 ** math.floor(math.log10(least))
    step = next(f * power for f in (1, 2, 2.5, 5, 10) if f * power >= least * (1 - 1e-9))
    if whole:
        step = max(1, round(step))
    first = math.ceil(low / step - 1e-9)
    values = [i * step for i in range(first, math.floor(high / step + 1e-9) + 1)]
    biggest = max(abs(low), abs(high))
    if biggest >= 1e7 or step < 1e-5:
        # Enough figures to tell two neighbours apart.
        digits = max(0, math.floor(math.log10(biggest)) - math.floor(math.log10(step)) + 1)
        return [(value, f"{value:.{min(digits, 15)}e}") for value in values]
    decimals = next(d for d in range(7) if abs(step * 10**d - round(step * 10**d)) < 1e-6 * step * 10**d)
    return [(value, f"{value + 0.0:.{decimals}f}") for value in values]


def time_ticks(start, end, pixels, width_of):
    """``[(time, text)]`` at round local times, with room for their texts."""
    span = end - start
    if span <= 0 or pixels <= 0:
        return []
    offset = local_time(start).utcoffset().total_seconds()
    for step in TIME_STEPS + [365 * DAY * 2**n for n in range(1, 12)]:
        cut = 0
        if step < 1:
            form = "%H:%M:%S.%f"
            cut = 6 - (1 if step > 0.09 else 2 if step > 0.009 else 3)
        elif step < 60:
            form = "%H:%M:%S"
        elif step < DAY:
            form = "%d/%m %H:%M" if span >= DAY else "%H:%M"
        else:
            form = "%d/%m/%Y" if span >= 300 * DAY else "%d/%m"

        def text(at, form=form, cut=cut):
            result = local_time(at).strftime(form)
            return result[:-cut] if cut else result
        if step / span * pixels >= width_of(text(start)) + 14:
            first = math.ceil((start + offset) / step - 1e-9)
            last = math.floor((end + offset) / step + 1e-9)
            return [(i * step - offset, text(i * step - offset + step * 1e-6)) for i in range(first, last + 1)]
    return []


class TrendPlot(QWidget):
    hovered = Signal(object)         # time under the pointer, or None when it leaves
    selected = Signal(object)        # (from, to, lowest, highest): part chosen with the mouse; heights as fractions
    reset = Signal()                 # right click

    def __init__(self, axes):
        super().__init__()
        self.axes = axes
        self.curves = []
        self.start, self.end = 0.0, 1.0   # until there is something to show: no times are written
        self.title = ""
        self.notice = ""             # centred over an empty plot, or the note of an example
        self.more_axes = "+{count}"  # text for the axes that do not fit
        self.lost_text = ""
        self.pointer = self.press = self.drag = None
        self._placed = None
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(60, 60)

    def show_curves(self, start, end, curves):
        self.start, self.end, self.curves = start, end, curves
        self.changed()

    def changed(self):
        self._placed = None
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._placed = None

    def changeEvent(self, event):
        super().changeEvent(event)
        self._placed = None

    # -- geometry ----------------------------------------------------------
    def place(self):
        """Where everything goes. The height only depends on the font, and the marks of the
        axes on the height; each axis then takes the width of its longest figure."""
        if self._placed is None:
            self._placed = self._place()
        return self._placed

    def _place(self):
        metrics = QFontMetricsF(self.font())
        line = metrics.height()
        top = (line + 4 if self.title else 0) + line / 2
        bottom = self.height() - line - 6
        height = max(1.0, bottom - top)
        left, right, shown, hidden = 2.0, self.width() - 2.0, [], []
        for axis in self.axes:
            if not axis.visible:
                continue
            ticks = value_ticks(axis.low, axis.high, height, line * 1.5, axis.whole)
            figures = max((metrics.horizontalAdvance(text) for _, text in ticks), default=0)
            width = figures + 6 + line + 3
            # The curves always keep more than half of the width.
            if shown and (right - left - width) < self.width() * 0.55:
                hidden.append(axis)
                continue
            if axis.right:
                right -= width
            else:
                left += width
            shown.append((axis, ticks, right if axis.right else left, figures))
        more = self.more_axes.format(count=len(hidden)) if hidden else ""
        # Half of the last time label fits beyond the plot.
        right = min(right, self.width() - metrics.horizontalAdvance("00:00:00") / 2 - 2)
        area = QRectF(left, top, max(1.0, right - left), height)
        labels = []
        for axis, ticks, edge, figures in shown:
            if axis.right:
                edge += area.right() - right
            for value, text in ticks:
                y = bottom - (value - axis.low) / (axis.high - axis.low) * height
                x = edge + 6 if axis.right else edge - 6 - figures
                labels.append((axis, y, QRectF(x, y - line / 2, figures, line), text))
        times = []
        for at, text in time_ticks(self.start, self.end, area.width(), metrics.horizontalAdvance) if self.start else ():
            x = self.x(at, area)
            width = metrics.horizontalAdvance(text)
            box = QRectF(min(max(0.0, x - width / 2), self.width() - width), bottom + 4, width, line)
            times.append((x, box, text))
        ranges = {axis.id: axis for axis in self.axes}
        drawn = [self._place_curve(curve, ranges[curve.axis], area) for curve in self.curves]
        return dict(area=area, axes=shown, labels=labels, times=times, line=line, metrics=metrics, more=more, curves=drawn)

    def x(self, at, area):
        return area.left() + (at - self.start) / (self.end - self.start) * area.width()

    def seconds(self, pixels):
        return pixels * (self.end - self.start) / self.place()["area"].width()

    def _place_curve(self, curve, axis, area):
        """Its path and marks in pixels. The points go straight into a path: see paint_objects."""
        columns = max(1, int(area.width()))
        scale_x, scale_y = area.width() / (self.end - self.start), area.height() / (axis.high - axis.low)
        left, bottom, start, low = area.left(), area.bottom(), self.start, axis.low
        # Far outside of the plot the raster engine loses precision.
        limit = 10 * area.height()
        path, dots, count = QPainterPath(), [], 0
        for points in curve.segments:
            points = reduce_points(points, start, 1 / scale_x, columns)
            count += len(points)
            first = True
            for at, value in points:
                x = left + (at - start) * scale_x
                y = min(max(bottom - (value - low) * scale_y, -limit), limit)
                if first:
                    path.moveTo(x, y); first = False
                else:
                    path.lineTo(x, y)
            if len(points) == 1 or (points[-1][0] - points[0][0]) * scale_x < 1.5:
                dots.append((x, y))     # one reading alone, or next to it: a line would not be seen
        return dict(curve=curve, path=path, dots=dots, points=count,
                    invalid=self._spans(curve.invalid, area), lost=self._spans(curve.lost, area))

    def _spans(self, periods, area):
        """``(x, width)`` of each period, never thinner than what can be seen; the ones that
        touch are joined, so there are never more than the plot has columns."""
        result = []
        for since, until in periods:
            if until < self.start or since > self.end:
                continue
            a = max(area.left(), self.x(since, area)); b = min(area.right(), self.x(until, area))
            if b - a < 4:
                a = max(area.left(), min((a + b) / 2 - 2, area.right() - 4)); b = a + 4
            if result and a <= result[-1][1] + 1:
                result[-1][1] = max(b, result[-1][1])
            else:
                result.append([a, b])
        return [(round(a), max(1, round(b - a))) for a, b in result]

    # -- painting ----------------------------------------------------------
    def paintEvent(self, event):
        p = self.place()
        area, line = p["area"], p["line"]
        left, top, width, height = area.left(), area.top(), area.width(), area.height()
        bottom, right = area.bottom(), area.right()
        painter = QPainter(self)
        painter.fillRect(self.rect(), color("#ffffff"))
        painter.setPen(color("#23374b"))
        if self.title:
            text = p["metrics"].elidedText(self.title, Qt.TextElideMode.ElideRight, self.width() - 8)
            painter.drawText(QRectF(4, 1, self.width() - 8, line), Qt.AlignmentFlag.AlignCenter, text)
        for axis, ticks, edge, figures in p["axes"]:
            self._paint_title(painter, p, axis, edge, figures)
        grid = p["axes"][0][0] if p["axes"] else None
        for axis, y, box, text in p["labels"]:
            if axis is grid:
                painter.setPen(pen("#e3e9f0")); painter.drawLine(round(left), round(y), round(right), round(y))
            painter.setPen(color("#506176"))
            edge = round(box.left() - 5) if axis.right else round(box.right() + 2)
            painter.drawLine(edge, round(y), edge + 4, round(y))
            painter.setPen(color("#334155"))
            painter.drawText(box, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextDontClip, text)
        for x, box, text in p["times"]:
            painter.setPen(pen("#e3e9f0")); painter.drawLine(round(x), round(top), round(x), round(bottom))
            painter.setPen(color("#334155"))
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextDontClip, text)
        if p["more"]:
            painter.setPen(color("#506176"))
            painter.drawText(QRectF(0, 1, self.width() - 6, line), Qt.AlignmentFlag.AlignRight, p["more"])
        painter.setPen(pen("#aab6c4")); painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(area)

        painter.save()
        painter.setClipRect(area.adjusted(-1, -1, 1, 1))
        hatch = brush(LOST_COLOR, Qt.BrushStyle.BDiagPattern)
        for drawn in p["curves"]:
            for x, wide in drawn["lost"]:
                painter.fillRect(x, round(top), wide, round(height), hatch)
                painter.setPen(pen(LOST_COLOR))
                painter.drawLine(x, round(top), x, round(bottom)); painter.drawLine(x + wide, round(top), x + wide, round(bottom))
                if p["metrics"].horizontalAdvance(self.lost_text) + 8 < wide:
                    box = QRectF(x + wide / 2 - p["metrics"].horizontalAdvance(self.lost_text) / 2 - 3, top + 3, p["metrics"].horizontalAdvance(self.lost_text) + 6, line)
                    painter.fillRect(box, color("#ffffff"))
                    painter.drawText(box, Qt.AlignmentFlag.AlignCenter, self.lost_text)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for drawn in p["curves"]:
            curve = drawn["curve"]
            painter.setPen(pen(curve.color, curve.width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap, Qt.PenJoinStyle.BevelJoin))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(drawn["path"])
            painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(color(curve.color))
            size = max(5, curve.width + 3)
            for x, y in drawn["dots"]:
                painter.drawEllipse(round(x - size / 2), round(y - size / 2), round(size), round(size))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        # Without valid data: a hatched band at the foot, one row for each curve that has any.
        row = 0
        for drawn in p["curves"]:
            if not drawn["invalid"]:
                continue
            y = round(bottom) - 7 - 8 * row
            row += 1
            if y < top:
                break
            for x, wide in drawn["invalid"]:
                painter.fillRect(x, y, wide, 7, color("#ffffff"))
                painter.fillRect(x, y, wide, 7, brush(drawn["curve"].color, Qt.BrushStyle.Dense4Pattern))
                painter.setPen(pen(drawn["curve"].color)); painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(x, y, wide - 1, 6)
        painter.restore()

        if self.notice:
            painter.setPen(color("#738197"))
            painter.drawText(area.adjusted(6, 4, -6, -4), Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap, self.notice)
        if self.drag is not None:
            painter.setPen(pen("#218cba", 1, Qt.PenStyle.DashLine)); painter.setBrush(color("#30218cba"))
            painter.drawRect(QRectF(self.press, self.drag).normalized().intersected(area))
        elif self.pointer is not None and self.start <= self.pointer <= self.end:
            x = round(self.x(self.pointer, area))
            painter.setPen(pen("#506176", 1, Qt.PenStyle.DashLine)); painter.drawLine(x, round(top), x, round(bottom))
        painter.end()

    def _paint_title(self, painter, p, axis, edge, figures):
        """Title of an axis, turned, on its outer side."""
        area, line = p["area"], p["line"]
        text = p["metrics"].elidedText(axis.title, Qt.TextElideMode.ElideRight, area.height() + line)
        x = edge + 6 + figures + 2 if axis.right else edge - 6 - figures - line - 1
        painter.save()
        painter.setPen(color("#506176"))
        painter.translate(x + line / 2, area.center().y())
        painter.rotate(90 if axis.right else -90)
        half = area.height() / 2 + line
        painter.drawText(QRectF(-half, -line / 2, 2 * half, line), Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()

    # -- pointer -----------------------------------------------------------
    def time_at(self, x):
        area = self.place()["area"]
        return self.start + (min(max(x, area.left()), area.right()) - area.left()) / area.width() * (self.end - self.start)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self.reset.emit()
        elif event.button() == Qt.MouseButton.LeftButton and self.place()["area"].contains(event.position()):
            self.press = event.position()
        event.accept()

    def mouseMoveEvent(self, event):
        if self.press is not None:
            self.drag = event.position() if (event.position() - self.press).manhattanLength() > 5 else None
        self.pointer = self.time_at(event.position().x()) if self.place()["area"].contains(event.position()) else None
        self.hovered.emit(self.pointer)
        self.update()

    def mouseReleaseEvent(self, event):
        press, drag, self.press, self.drag = self.press, self.drag, None, None
        self.update()
        if event.button() != Qt.MouseButton.LeftButton or press is None or drag is None:
            return
        area = self.place()["area"]
        a, b = sorted((self.time_at(press.x()), self.time_at(drag.x())))
        low, high = sorted(min(max((area.bottom() - y) / area.height(), 0.0), 1.0) for y in (press.y(), drag.y()))
        if b > a:
            # Almost flat: only a stretch of time was chosen.
            self.selected.emit((a, b, low, high) if (high - low) * area.height() > 12 else (a, b, 0.0, 1.0))

    def leaveEvent(self, event):
        self.pointer = None
        self.hovered.emit(None)
        self.update()


def row_at(rows, at, stepped, near=0.0, holds=False):
    """The row that tells the value at a time: the last one before it in a list of changes, the
    nearest one among periodic samples. None where there is none: in a hole, and before the first
    or after the last sample, unless it ``holds`` until now. ``near``: seconds that the
    pointer may be off, so that a reading alone can be pointed at."""
    index = bisect.bisect_right(rows, at, key=lambda row: row["recorded_at"])
    before, after = rows[index - 1] if index else None, rows[index] if index < len(rows) else None
    if before is not None and after is not None and not after.get("lost"):
        return before if stepped or at - before["recorded_at"] <= after["recorded_at"] - at else after
    if before is not None and (at - before["recorded_at"] <= near or holds and after is None):
        return before
    return after if after is not None and after["recorded_at"] - at <= near else None
