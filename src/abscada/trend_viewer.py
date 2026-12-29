"""Trend control of the operation screens: live changes from the Runtime or archived samples."""
import bisect
from datetime import datetime
import math
import time
from PySide6.QtCore import QDateTime, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QLabel, QMenu, QMessageBox, QPushButton, QScrollArea,
    QToolButton, QVBoxLayout, QWidget)
from .flow_layout import FlowLayout
from .i18n import tr
from .paint_objects import color
from .project_languages import default_language, localized
from .runtime_language_ui import runtime_ui
from .storage import ProjectSampleReader, encode_value
from .structures import path_kind
from .trend_plot import Axis, Curve, TrendPlot, row_at, segments
from .viewer_tools import READERS, ElidedLabel, Viewer, ask_csv_path, date_edit, quality_text, seconds_of, stamp, utc, write_csv

# Changes kept of each variable, whatever the length of the window.
LIVE_ROWS = 50_000
EXPORT_ROWS = 100_000
# With less height than this for the curves, besides the title and the times, their list is
# folded until asked for.
CURVES_HEIGHT = 85


def curve_types(project, config):
    """``{tag: type}`` of the variables of a trend, without expanding all the ones of the project."""
    roots = {variable["name"]: variable["type"] for variable in project.variables}
    return {curve["tag"]: path_kind(project.types, roots, curve["tag"]) for curve in config["curves"]}


class LiveRows:
    """The last changes of a variable, oldest first."""
    def __init__(self):
        self.rows = []

    def add(self, tag, sample, lost):
        value = sample.value
        # Never backwards, even if the clock of the computer is put back.
        at = max(sample.timestamp, self.rows[-1]["recorded_at"]) if self.rows else sample.timestamp
        self.rows.append(dict(tag=tag, recorded_at=at, source_at=sample.timestamp, value=encode_value(value),
                              numeric=float(value) if isinstance(value, (int, float)) else None, quality=sample.quality, lost=lost))
        if len(self.rows) > LIVE_ROWS * 1.1:
            del self.rows[:-LIVE_ROWS]

    def _before(self, at):
        """Index of the row that tells the value at that time (0 if there is none)."""
        return max(0, bisect.bisect_right(self.rows, at, key=lambda row: row["recorded_at"]) - 1)

    def forget(self, before):
        first = self._before(before)
        if first > 1000 or first > len(self.rows) // 2:
            del self.rows[:first]

    def between(self, start, end):
        """The changes from start to end, and the previous one: it tells the value at the start."""
        rows = self.rows[self._before(start):self._before(end) + 1]
        return rows if rows and rows[0]["recorded_at"] <= end else []


@runtime_ui
class TrendViewer(Viewer):
    def __init__(self, project, config, runtime=None, example=None):
        super().__init__(project, runtime, example)
        self.source_config = config
        self.config = config = localized(config, self.language(), default_language(project))
        self.tags = list(dict.fromkeys(curve["tag"] for curve in config["curves"]))
        self.is_bool = {tag: kind == "bool" for tag, kind in curve_types(project, config).items()}
        self.reader = ProjectSampleReader(project)
        self.feed, self.live_rows = None, {tag: LiveRows() for tag in self.tags}
        if runtime:
            self.feed = runtime.subscribe(self.tags)
            self.destroyed.connect(self.feed.close)
        self.old = set()             # variables whose good value has not been read again for too long
        self.lost = 0                # changes that did not fit since the trend was opened
        self.data, self.range = {}, None
        self.future, self.export_future, self.generation = None, None, 0
        self.next_query = self.next_draw = 0.0
        self.changed = True
        self.summary, self.message_until = "—", 0.0   # a message stays in the foot until then
        self.before_zoom = None      # what «Quitar zoom» goes back to
        self.displayed_language = self.language()
        self.build()
        self.source.currentIndexChanged.connect(self.reload)
        self.live.toggled.connect(self.follow)
        self.follow()
        if example:
            self.show_example()
        self.begin()

    # -- controls ----------------------------------------------------------
    def build(self):
        config = self.config
        layout = QVBoxLayout(self); layout.setContentsMargins(5, 4, 5, 3); layout.setSpacing(3)
        toolbar = FlowLayout(spacing=4)
        self.source = QComboBox()
        self.source.addItem(tr("Tiempo real"), "live"); self.source.addItem(tr("Histórico"), "history")
        online = bool(self.runtime or self.example)
        self.source.setCurrentIndex(0 if online else 1)
        self.source.setEnabled(online)
        self.live = QCheckBox(tr("Seguir")); self.live.setChecked(True)
        self.live.setToolTip(tr("Marcado, la ventana avanza con el tiempo. Sin marcar, eliges desde cuándo y hasta cuándo"))
        self.unzoom = QPushButton(tr("Quitar zoom")); self.unzoom.clicked.connect(self.reset_zoom); self.unzoom.hide()
        self.curves_button = QToolButton(); self.curves_button.setText(tr("Curvas")); self.curves_button.setCheckable(True)
        self.curves_button.setToolTip(tr("Mostrar u ocultar la lista de curvas"))
        self.curves_button.setChecked(True); self.curves_button.clicked.connect(self.toggle_curves)
        self.panel_wanted = None     # chosen by the operator; None: as it fits
        self.axes_button = QToolButton(); self.axes_button.setText(tr("Ejes ▾"))
        self.axes_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        export = QPushButton(tr("CSV")); export.clicked.connect(self.export_csv)
        for widget in (self.source, self.live, self.curves_button, self.axes_button, export, self.unzoom):
            toolbar.addWidget(widget)
        layout.addLayout(toolbar)

        now = time.time()
        self.start, self.end = date_edit(now - config.get("window_seconds", 600)), date_edit(now)
        self.query = QPushButton(tr("Consultar")); self.query.clicked.connect(self.reload)
        self.dates = QWidget(); row = FlowLayout(spacing=4); self.dates.setLayout(row)
        for widget in (QLabel(tr("Desde")), self.start, QLabel(tr("Hasta")), self.end, self.query):
            row.addWidget(widget)
        layout.addWidget(self.dates)

        self.axes = {axis["id"]: Axis(axis["id"], axis.get("title", axis["id"]), axis.get("side", "left") == "right", axis.get("visible", True),
                                      axis.get("min", 0), axis.get("max", 100)) for axis in config["axes"]}
        for axis in self.axes.values():
            kinds = [self.is_bool[curve["tag"]] for curve in config["curves"] if curve["axis"] == axis.id]
            axis.whole = bool(kinds) and all(kinds)
        self.axis_zoom = {}
        self.plot = TrendPlot(list(self.axes.values()))
        self.plot.title = config["title"]
        self.plot.hovered.connect(self.cursor); self.plot.selected.connect(self.zoom); self.plot.reset.connect(self.reset_zoom)
        layout.addWidget(self.plot, 1)

        menu = QMenu(self.axes_button); self.axis_actions = {}
        for axis in self.axes.values():
            action = menu.addAction(axis.title); action.setCheckable(True); action.setChecked(axis.visible)
            action.toggled.connect(lambda visible, axis=axis: self.show_axis(axis, visible))
            self.axis_actions[axis.id] = action
        self.axes_button.setMenu(menu)
        self.axes_button.setVisible(len(self.axes) > 1 or not all(axis.visible for axis in self.axes.values()))

        # Any number of curves: they wrap onto new rows and, past what the viewer can spare, scroll.
        self.curve_visible = {}
        flow = FlowLayout(spacing=8)
        for curve in config["curves"]:
            check = QCheckBox(curve.get("title", curve["tag"]))
            check.setIcon(self.swatch(curve)); check.setIconSize(QSize(18, 12))
            check.setToolTip(curve["tag"]); check.setChecked(curve.get("visible", True))
            check.toggled.connect(self.draw)
            self.curve_visible[curve["id"]] = check
            flow.addWidget(check)
        self.curve_list = QWidget(); self.curve_list.setLayout(flow)
        self.panel = QScrollArea(); self.panel.setWidget(self.curve_list); self.panel.setWidgetResizable(True)
        self.panel.setFrameShape(QFrame.Shape.NoFrame)
        self.panel.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.panel)
        self.readout = ElidedLabel("—"); layout.addWidget(self.readout)

    @staticmethod
    def swatch(curve):
        """The line of the curve, to tell it in the list without colouring its text."""
        pixmap = QPixmap(36, 24); pixmap.setDevicePixelRatio(2)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        width = max(2, min(8, round(curve.get("width", 2))))
        painter.fillRect(0, 6 - width // 2, 18, width, color(curve.get("color", "#147d75")))
        painter.end()
        return QIcon(pixmap)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_panel()

    def showEvent(self, event):
        super().showEvent(event)
        self.fit_panel()

    def fit_panel(self):
        """Give the list of curves the height it needs, up to a quarter of the viewer. If that
        leaves no room for the plot, it is folded unless the operator asked for it."""
        if not self.config["curves"]:
            self.panel.hide(); self.curves_button.hide()
            return
        width = self.width() - 10
        natural = self.curve_list.layout().heightForWidth(width)
        row = max(check.sizeHint().height() for check in self.curve_visible.values())
        height = natural if natural <= max(row, self.height() * 0.25) else max(row, int(self.height() * 0.25))
        self.panel.setFixedHeight(height + 2)
        margins = self.layout().contentsMargins()
        others = [self.layout().itemAt(0).heightForWidth(width), self.readout.sizeHint().height(), height + 2]
        if not self.dates.isHidden():
            others.append(self.dates.layout().heightForWidth(width))
        room = self.height() - margins.top() - margins.bottom() - sum(others) - self.layout().spacing() * len(others)
        needed = CURVES_HEIGHT + 3.5 * self.plot.fontMetrics().height()
        shown = room >= needed if self.panel_wanted is None else self.panel_wanted
        self.panel.setVisible(shown); self.curves_button.setChecked(shown)

    def toggle_curves(self, shown):
        self.panel_wanted = shown
        self.fit_panel()

    def show_axis(self, axis, visible):
        axis.visible = visible
        self.plot.changed()

    def follow(self, *args):
        """Following shows no dates: they are the ones of the plot. Otherwise they are chosen."""
        self.dates.setVisible(not self.live.isChecked())
        self.fit_panel()
        self.reload()

    def reload(self, *args):
        self.generation += 1
        self.next_query = self.next_draw = 0.0
        self.changed = True

    def is_live(self):
        return self.source.currentData() == "live"

    # -- zoom --------------------------------------------------------------
    def zoom(self, area):
        start, end, low, high = area
        if self.before_zoom is None:
            self.before_zoom = (self.live.isChecked(), seconds_of(self.start), seconds_of(self.end))
        if (low, high) != (0.0, 1.0):
            for axis in self.axes.values():
                span = axis.high - axis.low
                self.axis_zoom[axis.id] = (axis.low + low * span, axis.low + high * span)
        self.set_dates(start, end)
        self.unzoom.show()
        self.live.setChecked(False)
        self.follow()

    def reset_zoom(self, *args):
        if self.before_zoom is None:
            return
        follow, start, end = self.before_zoom
        self.before_zoom = None
        self.axis_zoom.clear()
        self.set_dates(start, end)
        self.unzoom.hide()
        self.live.setChecked(follow)
        self.follow()

    def set_dates(self, start, end):
        self.start.setDateTime(QDateTime.fromMSecsSinceEpoch(int(start * 1000)))
        self.end.setDateTime(QDateTime.fromMSecsSinceEpoch(int(end * 1000)))

    # -- data --------------------------------------------------------------
    def poll(self):
        if self.closed:
            return
        self.translate()
        self.finish_export()
        self.take_changes()
        now = time.time()
        following = self.live.isChecked()
        start, end = (now - self.config.get("window_seconds", 600), now) if following else (seconds_of(self.start), seconds_of(self.end))
        for rows in self.live_rows.values():
            # Never what the plot still shows, even if it stopped following a long time ago.
            rows.forget(min(start, now - self.config.get("window_seconds", 600)))
        self.finish_query()
        if start >= end:
            self.readout.setText(tr("El inicio debe ser anterior al final"))
            return
        if not self.isVisible():
            return
        if self.is_live():
            if time.monotonic() >= self.next_draw and (self.changed or following):
                self.data = {tag: rows.between(start, end) for tag, rows in self.live_rows.items()}
                self.range, self.changed = (start, end), False
                self.draw()
        elif self.future is None and time.monotonic() >= self.next_query:
            generation, tags, reader = self.generation, self.tags, self.reader
            self.future = READERS.submit(lambda: (generation, start, end, {tag: reader.samples(tag, start, end) for tag in tags}))
            self.next_query = time.monotonic() + 1 if following else float("inf")

    def take_changes(self):
        if self.feed is None:
            return
        read = self.feed.read()
        self.lost += read.lost
        for index, (_, name, sample) in enumerate(read.items):
            self.live_rows[name].add(name, sample, read.gap is not None and index >= read.gap)
            self.changed = True
        for tag in self.tags:
            self.take_age(tag)

    def take_age(self, tag):
        """A device that goes silent changes nothing, so nobody tells: its last value is good only
        until it was last read. When it answers again with the same value, nobody tells either."""
        reading = self.runtime.reading(tag)
        rows = self.live_rows[tag]
        if reading["cause"] == "stale":
            if tag not in self.old:
                self.old.add(tag)
                rows.add(tag, self.runtime.sample(tag)._replace(quality="stale", timestamp=reading["last_good"]), False)
                self.changed = True
        elif tag in self.old:
            self.old.discard(tag)
            if rows.rows[-1]["quality"] == "stale" and reading["quality"] == "good":
                rows.add(tag, self.runtime.sample(tag)._replace(timestamp=reading["last_good"] or time.time()), False)
                self.changed = True

    def finish_query(self):
        if self.future is None or not self.future.done():
            return
        future, self.future = self.future, None
        try:
            generation, start, end, data = future.result()
        except Exception as exc:
            self.readout.setText(str(exc))
            return
        if generation == self.generation:
            self.data, self.range = data, (start, end)
            self.draw()

    def translate(self):
        code = self.language()
        if self.displayed_language != code:
            self.config = config = localized(self.source_config, code, default_language(self.project))
            self.plot.title = config["title"]
            for axis in config["axes"]:
                self.axes[axis["id"]].title = axis.get("title", axis["id"])
                self.axis_actions[axis["id"]].setText(self.axes[axis["id"]].title)
            for curve in config["curves"]:
                self.curve_visible[curve["id"]].setText(curve.get("title", curve["tag"]))
            self.fit_panel()
            self.draw()
        self.displayed_language = code

    def release(self):
        if self.feed is not None:
            self.feed.close()

    # -- drawing -----------------------------------------------------------
    def shown_curves(self):
        return [curve for curve in self.config["curves"] if self.curve_visible[curve["id"]].isChecked()]

    def draw(self, *args):
        if self.range is None:
            return
        began = time.monotonic()
        start, end = self.range
        live = self.is_live()
        # Live rows are changes, so each value holds until the next, and the last one until now.
        holds = min(end, time.time()) if live else None
        curves, parts, points, cuts = [], {}, 0, 0
        for curve in self.shown_curves():
            tag = curve["tag"]
            if tag not in parts:
                rows = self.data.get(tag, [])
                parts[tag] = segments(rows, live or self.is_bool[tag], start, holds)
                points += len(rows)
                cuts += len(parts[tag][1])
            good, invalid, lost = parts[tag]
            curves.append(Curve(curve["axis"], curve.get("color", "#147d75"), curve.get("width", 2), good, invalid, lost))
        self.set_scales(curves)
        self.plot.more_axes = tr("+{count} ejes")
        self.plot.lost_text = tr("Faltan cambios") if live else tr("Sin registro")
        self.plot.show_curves(start, end, curves)
        if self.live.isChecked():
            self.set_dates(start, end)
        texts = [tr("{count} puntos", count=points)]
        if cuts:
            texts.append(tr("Tramos sin dato válido: {count}", count=cuts))
        if self.lost and live:
            texts.append(tr("Cambios perdidos: {count}", count=self.lost))
        same_day = datetime.fromtimestamp(start).date() == datetime.fromtimestamp(end).date()
        texts.append(f"{stamp(start)[:-4]} — {stamp(end)[11 if same_day else 0:-4]}")
        self.summary = " · ".join(texts)
        if self.plot.pointer is None and time.monotonic() >= self.message_until:
            self.readout.setText(self.summary)
        # Twice a second, and never more than a tenth of the time of the interface.
        self.next_draw = began + max(0.5, 10 * (time.monotonic() - began))

    def set_scales(self, curves):
        for config in self.config["axes"]:
            axis = self.axes[config["id"]]
            axis.low, axis.high = config.get("min", 0), config.get("max", 100)
            values = [value for curve in curves if curve.axis == axis.id for part in curve.segments for _, value in part]
            if axis.id in self.axis_zoom:
                axis.low, axis.high = self.axis_zoom[axis.id]
            elif config.get("auto", True) and values:
                low, high = min(values), max(values)
                biggest = max(abs(low), abs(high))
                room = max((high - low) * 0.08, biggest * 0.01, 0 if high > low and biggest else 0.1)
                axis.low, axis.high = low - room, high + room

    def cursor(self, at):
        """Value of each curve under the pointer."""
        if at is None or self.range is None:
            self.readout.setText(self.summary)
            return
        texts = [stamp(at)]
        for curve in self.shown_curves():
            tag = curve["tag"]
            rows = self.data.get(tag, [])
            row = row_at(rows, at, self.is_live() or self.is_bool[tag], self.plot.seconds(4), self.is_live())
            if row is None:
                if rows:
                    texts.append(f"{curve.get('title', tag)}: " + (tr("faltan cambios") if self.is_live() else tr("sin registro")))
            else:
                good = row["quality"] == "good"
                texts.append(f"{curve.get('title', tag)}: {row['value']}" + ("" if good else f" ({tr('sin dato válido')}: {quality_text(row['quality'])})"))
        self.readout.setText("  ·  ".join(texts))

    def show_example(self):
        """Curves that go over the whole scale of their axis, for the picture in Studio."""
        end = datetime(2026, 1, 1, 12).timestamp()
        start = end - self.config.get("window_seconds", 600)
        curves = []
        for number, curve in enumerate(self.shown_curves()):
            axis = self.axes[curve["axis"]]
            times = [start + (end - start) * i / 60 for i in range(61)]
            wave = [0.5 + 0.38 * math.sin(i / 9 + number * 1.3) for i in range(61)]
            if self.is_bool[curve["tag"]]:
                axis.low, axis.high = (-0.1, 1.1) if axis.whole else (axis.low, axis.high)
                rows = [dict(recorded_at=t, numeric=float(w > 0.5), quality="good") for t, w in zip(times, wave)]
                part = segments(rows, True)[0]
            else:
                part = [[(t, axis.low + w * (axis.high - axis.low)) for t, w in zip(times, wave)]]
            curves.append(Curve(axis.id, curve.get("color", "#147d75"), curve.get("width", 2), part))
        self.plot.more_axes = tr("+{count} ejes")
        self.plot.notice = tr("Datos de ejemplo") if curves else tr("Sin curvas: usa «Configurar…» para añadirlas")
        self.plot.show_curves(start, end, curves)
        self.readout.setText(tr("{count} puntos", count=61 * len(curves)))

    # -- export ------------------------------------------------------------
    def export_csv(self):
        if self.range is None or self.export_future:
            return
        path = ask_csv_path(self, "tendencia.csv")
        if not path:
            return
        start, end = self.range
        tags = list(dict.fromkeys(curve["tag"] for curve in self.shown_curves()))
        live = self.is_live()
        shown = [dict(row) for tag in tags for row in self.data.get(tag, [])] if live else None
        reader = self.reader

        def export():
            """Live: the rows of the plot. History: the archived ones it was reduced from."""
            rows = shown if live else [row for tag in tags for row in reader.raw_samples(tag, start, end)]
            if len(rows) > EXPORT_ROWS:
                raise ValueError(tr("La exportación supera 100000 registros; acota el intervalo"))
            rows.sort(key=lambda row: (row["recorded_at"], row["tag"]))
            columns = ["tag", "recorded_at", "source_at", "value", "quality"]
            hole = "changes_lost_before" if live else "not_recorded_before"
            for row in rows:
                row["recorded_at"], row["source_at"] = utc(row["recorded_at"]), utc(row["source_at"])
                row[hole] = "yes" if row.get("lost") else ""
            write_csv(path, rows, columns + [hole])
            return len(rows)
        self.export_future = READERS.submit(export)

    def finish_export(self):
        if self.export_future is None or not self.export_future.done():
            return
        future, self.export_future = self.export_future, None
        try:
            self.readout.setText(tr("CSV exportado: {count} registros", count=future.result()))
            self.message_until = time.monotonic() + 5
        except Exception as exc:
            QMessageBox.warning(self, tr("Exportación"), str(exc))
