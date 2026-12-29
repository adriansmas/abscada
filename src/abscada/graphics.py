"""Rendering shared by a design-only canvas and an operational canvas."""
from __future__ import annotations
import copy
import logging
import math
import shiboken6
from PySide6.QtCore import Qt, QRectF, QPointF, QTimer, QEvent, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QIcon, QImage, QFont, QPainterPath, QPainterPathStroker, QTransform
from PySide6.QtWidgets import QGraphicsObject, QGraphicsItem, QGraphicsView, QGraphicsScene, QGraphicsProxyWidget, QLabel, QLineEdit

from .text_lists import display_text
from .paint_objects import color as shared_color, font as shared_font, is_dark, pen as shared_pen, rectangle, text_width, wrapped_size
from .drawing import PATH_KINDS, SHAPE_KINDS, stroke_width, world_points, set_points
from .geometry import minimum_size
from .vector_graphics import element_path, paint_vector, DrawingInteraction
from .i18n import tr, tr_existing, using_language

log = logging.getLogger("abscada.images")

TOOL_NAMES = {"text": tr("Texto"), "lamp": tr("Piloto"), "button": tr("Botón"),
           "input": tr("Entrada"), "bar": tr("Barra"), "gauge": tr("Indicador"), "image": tr("Imagen"), "faceplate": tr("Objeto de librería"),
           "trend": tr("Tendencia"), "alarm_view": tr("Alarmas"), "line": tr("Línea"), "polyline": tr("Polilínea"),
           "pipe": tr("Tubería"), "rectangle": tr("Rectángulo"), "ellipse": tr("Elipse"), "text_list": tr("Lista de textos"), "screen_container": tr("Contenedor de pantalla")}


def tool_icon(kind):
    pixmap = QPixmap(40, 40)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor("#387b91"), 2))
    painter.setBrush(QColor("#e1eff4"))
    if kind in PATH_KINDS:
        painter.setPen(QPen(QColor("#387b91"), 6 if kind == "pipe" else 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawPolyline([QPointF(5,30),QPointF(20,30),QPointF(20,10),QPointF(35,10)] if kind != "line" else [QPointF(5,30),QPointF(35,10)])
    elif kind == "rectangle":
        painter.drawRect(5,8,30,24)
    elif kind == "ellipse":
        painter.drawEllipse(5,8,30,24)
    elif kind == "lamp":
        painter.drawEllipse(10, 10, 20, 20)
    elif kind == "bar":
        painter.drawRoundedRect(12, 4, 16, 32, 3, 3)
        painter.fillRect(15, 20, 10, 13, QColor("#387b91"))
    elif kind == "gauge":
        painter.drawEllipse(4, 4, 32, 32)
        painter.setPen(QPen(QColor("#c0392b"), 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(20, 22, 29, 12)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#387b91"))
        painter.drawEllipse(17, 19, 6, 6)
    elif kind == "faceplate":
        painter.drawRoundedRect(4, 7, 32, 26, 3, 3)
        painter.drawEllipse(9, 13, 7, 7)
        painter.drawLine(21, 15, 30, 15)
        painter.drawLine(10, 26, 30, 26)
    elif kind == "image":
        painter.drawRoundedRect(4, 7, 32, 26, 2, 2)
        painter.drawEllipse(9, 12, 5, 5)
        painter.drawLine(8, 28, 19, 19)
        painter.drawLine(19, 19, 31, 28)
    elif kind in {"text", "text_list"}:
        painter.setFont(QFont("Segoe UI", 22, QFont.Weight.DemiBold))
        painter.drawText(QRectF(0, 0, 40, 40), Qt.AlignmentFlag.AlignCenter, "T")
    else:
        painter.drawRoundedRect(3, 10, 34, 20, 4, 4)
        painter.drawLine(10, 20, 28, 20)
        if kind == "input":
            painter.drawLine(27, 14, 27, 26)
    painter.end()
    return QIcon(pixmap)


_SVG = {}
_PIXMAPS = {}
_REFUSED = {}
_STATS = {}
# A file edited while the program runs is noticed within this time, without a file system
# call at every repaint.
STAT_SECONDS = 2.0


def _version(path):
    """(path, modification time) of an image, asked to the disk at most every STAT_SECONDS."""
    import time
    key = str(path)
    now = time.monotonic()
    known = _STATS.get(key)
    if known is None or now - known[0] >= STAT_SECONDS:
        try:
            known = (now, path.stat().st_mtime_ns)
        except OSError:
            known = (now, None)
        _STATS[key] = known
    return None if known[1] is None else (key, known[1])


def _drawable(key, path):
    """False if the image cannot be read or would stop the interface; ``image_problem`` says why."""
    from .image_limits import read_image
    try:
        read_image(path)
        return True
    except (ValueError, OSError) as exc:
        _REFUSED[key] = str(exc)
        log.warning("%s", exc)
        return False


def image_problem(path):
    """Why an image already asked for is not drawn, or ""."""
    return _REFUSED.get(_version(path), "")


def svg_renderer(path):
    """Cached QSvgRenderer per file and modification time; None if the SVG is invalid."""
    from PySide6.QtSvg import QSvgRenderer
    key = _version(path)
    if key is None:
        return None
    if key not in _SVG:
        renderer = QSvgRenderer()
        if hasattr(renderer, "setAspectRatioMode"):  # Qt 6.7+: symbols keep their proportions
            renderer.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
        _SVG[key] = renderer if _drawable(key, path) and renderer.load(str(path)) else None
    return _SVG[key]


def pixmap(path):
    """Cached QPixmap per file and modification time (PNG, JPG...)."""
    key = _version(path)
    if key is None:
        return QPixmap()
    if key not in _PIXMAPS:
        _PIXMAPS[key] = QPixmap(str(path)) if _drawable(key, path) else QPixmap()
    return _PIXMAPS[key]


def dependencies(element):
    """Every variable an element shows or depends on: its tag and those of its conditions,
    motions, unit, decimals and the guards of the objects that contain it."""
    found = set()
    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "tag" and isinstance(item, str) and item:
                    found.add(item)
                else:
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    walk(element)
    return found


def index_items(host, items):
    """Who to refresh when variables change: ``host.dependents`` {variable: [items]},
    ``host.animated`` (blinking or turning) and ``host.items_shown`` (all of them)."""
    host.dependents, host.animated, host.items_shown = {}, [], list(items)
    for item in host.items_shown:
        for name in item.dependencies:
            host.dependents.setdefault(name, []).append(item)
        if item.is_animated:
            host.animated.append(item)


def draw_element(painter, e, host, rect=None):
    rect = rect or rectangle(0, 0, e["w"], e["h"])
    from .dynamics import effective
    e=effective(e,host.samples,host.design_mode)
    angle, fill, offset, scale = e.get("_angle"), e.get("_fill"), e.get("_offset"), e.get("_scale")
    if not angle and fill is None and not offset and not scale:
        _paint(painter, e, host, rect)
        return
    painter.save()
    if offset:
        painter.translate(*offset)
    if scale:
        sx, sy, anchor = scale
        fixed = {"center": rect.center(), "top": QPointF(rect.center().x(), rect.top()), "bottom": QPointF(rect.center().x(), rect.bottom()),
                 "left": QPointF(rect.left(), rect.center().y()), "right": QPointF(rect.right(), rect.center().y())}[anchor]
        painter.translate(fixed); painter.scale(sx, sy); painter.translate(-fixed)
    if angle:
        center = rect.center()
        painter.translate(center); painter.rotate(angle); painter.translate(-center)
    if fill is None:
        _paint(painter, e, host, rect)
    else:
        paint_filled(painter, e, host, rect, *fill)
    painter.restore()


def paint_filled(painter, e, host, rect, ratio, color, direction):
    """The element with a level painted over its own visible pixels (the outline of an image)."""
    w, h = rect.width(), rect.height()
    level = {"up": QRectF(rect.left(), rect.bottom()-h*ratio, w, h*ratio), "down": QRectF(rect.left(), rect.top(), w, h*ratio),
             "right": QRectF(rect.left(), rect.top(), w*ratio, h), "left": QRectF(rect.right()-w*ratio, rect.top(), w*ratio, h)}[direction]
    if e["kind"] in {"rectangle", "ellipse"}:
        # A plain shape: its outline is known, no off-screen layer is needed.
        _paint(painter, e, host, rect)
        shape = QPainterPath()
        shape.addEllipse(rect) if e["kind"] == "ellipse" else shape.addRect(rect)
        painter.save()
        painter.setClipPath(shape, Qt.ClipOperation.IntersectClip)
        painter.fillRect(level, QColor(color))
        painter.restore()
        return
    transform = painter.worldTransform()
    scale = max(math.hypot(transform.m11(), transform.m12()), math.hypot(transform.m21(), transform.m22()), 0.01)
    device = painter.device()
    scale *= device.devicePixelRatioF() if device is not None and hasattr(device, "devicePixelRatioF") else 1
    # Outlines are centred on the edge of the element: the layer keeps room for them.
    margin = e.get("stroke_width", 2) + 2
    area = rect.adjusted(-margin, -margin, margin, margin)
    width, height = max(1, math.ceil(area.width()*scale)), max(1, math.ceil(area.height()*scale))
    layer = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    layer.fill(Qt.GlobalColor.transparent)
    layer.setDevicePixelRatio(scale)
    canvas = QPainter(layer)
    canvas.setRenderHint(QPainter.RenderHint.Antialiasing)
    canvas.setFont(painter.font())
    canvas.translate(-area.topLeft())
    _paint(canvas, e, host, rect)
    canvas.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
    canvas.fillRect(level, QColor(color))
    canvas.end()
    painter.drawImage(area, layer)


def painted_texts(e, code, default):
    """The element with the texts it paints in ``code``. Only its own texts: rebuilding the
    whole element (dynamics, conditions...) at every repaint was most of the drawing time."""
    from .project_languages import resolve, TEXT_KEYS
    changed = {key: resolve(e[key], code, default) for key in TEXT_KEYS if isinstance(e.get(key), dict)}
    if isinstance(e.get("texts"), list) and any(isinstance(t, dict) and isinstance(t.get("text"), dict) for t in e["texts"]):
        changed["texts"] = [dict(t, text=resolve(t["text"], code, default)) if isinstance(t, dict) and isinstance(t.get("text"), dict) else t
                            for t in e["texts"]]
    return dict(e, **changed) if changed else e


def text_color(e):
    """The one of the element or, without it, one that can be read on its background."""
    return e.get("text_color") or ("#f8fafc" if is_dark(e.get("color", "#f1f5f9")) else "#273b53")


def border_color(e):
    return e.get("border_color") or ("#9bc9c4" if e["kind"] == "button" else "#ccd7e3")


def _paint(painter, e, host, rect):
    """Paint an element whose dynamics are already applied (see ``dynamics.effective``)."""
    from .project_languages import default_language, resolve
    code = getattr(host, 'editing_language', None) if host.design_mode else getattr(getattr(host, 'runtime', None), 'language', None)
    code = code or default_language(host.project)
    e = painted_texts(e, code, default_language(host.project))
    kind = e["kind"]
    if kind in PATH_KINDS | SHAPE_KINDS:
        paint_vector(painter, e, rect)
        return
    design = host.design_mode
    sample = None if design else host.samples.get(e.get("tag"))
    value = sample.value if sample else None
    good = sample is None or sample.quality == "good"
    background = e.get("color", "#f1f5f9")
    foreground = shared_color(text_color(e))
    painter.setPen(shared_pen(border_color(e)))
    painter.setBrush(shared_color(background))
    family, size, bold = host.font().family(), int(e.get("font_size", 15)), e.get("bold", False)
    painter.setFont(shared_font(family, size, bold))
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    if kind == "screen_container":
        if design:
            document = host.project.screens.get(e.get("screen"))
            painter.fillRect(rect, QColor(document.get("background", "#ffffff") if document else "#ffffff"))
            if document:
                painter.save()
                painter.setClipRect(rect)
                scale = min(rect.width()/document['width'], rect.height()/document['height'])
                painter.translate((rect.width()-document['width']*scale)/2, (rect.height()-document['height']*scale)/2)
                painter.scale(scale, scale)
                for child in host.project.elements(e['screen']):
                    if child['kind'] == 'screen_container':
                        continue
                    painter.save(); painter.translate(child['x'], child['y'])
                    draw_element(painter, child, host); painter.restore()
                painter.restore()
            painter.setPen(QPen(QColor('#387b91'), 1, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush); painter.drawRect(rect)
        return
    if kind == "faceplate":
        template = host.project.faceplates.get(e.get("template"))
        # Symbols without a background (most library objects) are drawn as themselves, without a frame.
        if not template or "background" in template:
            painter.setBrush(QColor(template.get("background", "#f8fafc") if template else "#f8fafc"))
            painter.drawRoundedRect(rect, 8, 8)
        if template:
            painter.save()
            painter.scale(rect.width() / template["width"], rect.height() / template["height"])
            from .structures import substitute
            for source in template["elements"]:
                child = dict(source)   # only its tag changes; nested values are read, not written
                if child.get("tag", "").startswith("$"):
                    try: child["tag"] = substitute(child["tag"], e.get("bindings", {}))
                    except KeyError: child["tag"] = ""
                painter.save()
                painter.translate(child["x"], child["y"])
                draw_element(painter, child, host)
                painter.restore()
            painter.restore()
        return
    if kind in {"trend", "alarm_view"}:
        if not design and not getattr(host, "preview_mode", False):
            return   # in operation the control itself is there (see ElementItem)
        from .viewers import picture
        shown = painter.worldTransform()
        scale = math.hypot(shown.m11(), shown.m12())
        device = painter.device()
        if device is not None and hasattr(device, "devicePixelRatioF"):
            scale *= device.devicePixelRatioF()
        image = picture(host.project, e, w, h, scale, code)
        if image is not None:
            painter.drawPixmap(rect, image, rectangle(0, 0, image.width(), image.height()))
        return
    if kind == "lamp":
        color = "#97a9ba" if design else e.get("lamp_color", "#e5a339")
        painter.setPen(shared_pen(color, darker=115))
        painter.setBrush(shared_color(color))
        diameter = min(w, h) - 10
        painter.drawEllipse(rectangle((w-diameter)/2, (h-diameter)/2, diameter, diameter))
        painter.setBrush(shared_color("#5affffff"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(rectangle(w/2 - diameter/4, h/2 - diameter/3, diameter/3, diameter/4))
        if not design and not good:
            painter.setPen(shared_color('#17273d')); painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, '!')
        return
    if kind == "gauge":
        from .gauges import paint_gauge, with_limits
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_gauge(painter, with_limits(e, host.project), rect, value, good, design)
        return
    if kind == "bar":
        painter.setBrush(shared_color("#f0f4f8"))
        painter.drawRoundedRect(rectangle(x+1, y+1, w-2, h-2), 8, 8)
        try:
            ratio = 0.4 if design else max(0, min(1, (float(value) - e.get("min", 0)) / (e.get("max", 100) - e.get("min", 0))))
        except (TypeError, ValueError, ZeroDivisionError):
            ratio = 0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(shared_color("#bfccd9" if design else e.get('color', "#3da9bf" if good else "#e5a339")))
        painter.drawRoundedRect(rectangle(x+6, y+h-6-(h-12)*ratio, w-12, (h-12)*ratio), 4, 4)
        return
    if kind == "image":
        image, problem = QPixmap(), ""
        try:
            source = e.get("source", "")
            path = host.project.asset(source) if source else None
            if path is not None and path.suffix.lower() == ".svg":
                renderer = svg_renderer(path)
                if renderer is not None:
                    renderer.render(painter, rect)  # vector: sharp at any size and zoom
                    return
            elif path is not None:
                image = pixmap(path)
            problem = image_problem(path) if path is not None else ""
        except ValueError:
            pass
        if not image.isNull():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(rect, image, QRectF(image.rect()))
            return
        painter.setBrush(QColor("#f3f6fa"))
        painter.drawRoundedRect(rect, 5, 5)
        painter.setPen(QColor("#8092a7"))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, problem or tr("Imagen"))
        return
    if kind == "button":
        painter.setBrush(shared_color(e.get("color", "#e6f3f1")))
        painter.setPen(shared_pen(border_color(e)))
        painter.drawRoundedRect(rectangle(x+1, y+1, w-2, h-2), 6, 6)
    elif kind == "input":
        painter.setBrush(shared_color(e.get("color", "#ffffff")))
        painter.drawRoundedRect(rectangle(x+1, y+1, w-2, h-2), 5, 5)
    elif "color" in e or e.get("tag"):
        painter.drawRoundedRect(rect, 5, 5)
    text = display_text(e, sample, design=design) if kind == "text_list" and not e.get('_text_override') else e.get("text", tr_existing(TOOL_NAMES[kind]))
    if e.get("tag") and kind in ("text", "input"):
        if design:
            display = "—"
        elif sample:
            display = f"{value:.{int(e.get('decimals', 2))}f}" if isinstance(value, float) else str(value)
        else:
            display = "—"
        text = f"{text}  {display} {e.get('unit', '')}".strip()

    painter.setPen(foreground if good or 'text_color' in e else shared_color("#b57519"))
    alignment = {"left": Qt.AlignmentFlag.AlignLeft, "center": Qt.AlignmentFlag.AlignHCenter,
                 "right": Qt.AlignmentFlag.AlignRight}[e.get("text_align", "center")]
    room = w - 16
    if not design and not good:
        painter.drawText(rectangle(x+w-18, 1, 16, 16), Qt.AlignmentFlag.AlignCenter, '!')
        room -= 14
    # Keep values on one line; scale to fit instead of inserting status words.
    if (e.get('tag') and kind in {'text', 'input'}) or kind == 'button':
        needed = text_width(family, size, bold, text)
        if needed > room > 0:
            painter.setFont(shared_font(family, max(5, int(size*room/needed)), bold))
        flags = alignment | Qt.AlignmentFlag.AlignVCenter
    else:
        flags = alignment | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap
        fitted = wrapped_size(family, size, bold, text, room, h)
        if fitted != size:
            painter.setFont(shared_font(family, fitted, bold))
    painter.drawText(rectangle(x+8, y+3, room, h-6), flags, text)


class CanvasScene(QGraphicsScene):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.grid = host.design_mode
        self.setBackgroundBrush(QColor("#e9edf3" if host.design_mode else "#ffffff"))

    def drawBackground(self, painter, rect):
        super().drawBackground(painter, rect)
        bounds = self.sceneRect()
        if self.host.design_mode:
            document = self.host.document()
        elif getattr(self.host, "shown_document", None) is not None:
            document = self.host.shown_document   # kept by the runtime window while it shows it
        elif hasattr(self.host, "screen_document"):
            document = self.host.screen_document()
        else:
            document = self.host.project.screens[self.host.document_name]
        painter.fillRect(bounds, QColor(document.get("background", "#ffffff")))
        if self.grid and document.get("show_grid", True):
            rect = rect.intersected(bounds)
            painter.setPen(QPen(QColor("#e3e9f0"), 1))
            points = []
            step = document.get("grid_size", 10)
            step *= max(1, math.ceil(6/max(.001, step*abs(painter.worldTransform().m11()))))
            for x in range(int(rect.left()) // step * step, int(rect.right()) + step, step):
                for y in range(int(rect.top()) // step * step, int(rect.bottom()) + step, step):
                    points.append(QPointF(x, y))
            painter.drawPoints(points)
            painter.setPen(QPen(QColor("#cbd5e1"), 1))
            painter.drawRect(bounds)


class CanvasView(DrawingInteraction, QGraphicsView):
    def __init__(self, scene, host):
        super().__init__(scene)
        self.host = host
        self.auto_fit = True
        # Runtime only (Ajustes del proyecto → Operación): fit, stretch or none.
        self.scale_mode = "fit"
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setAcceptDrops(host.design_mode)
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag if host.design_mode else QGraphicsView.DragMode.NoDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)

    def contextMenuEvent(self, event):
        # Design only: right click on an element (or on the empty sheet) offers its commands.
        if not self.host.design_mode or self.drawing_tool:
            super().contextMenuEvent(event)
            return
        item = self.itemAt(event.pos())
        while item is not None and not hasattr(item, "element"):
            item = item.parentItem()
        if item is not None and not item.isSelected():
            self.scene().clearSelection()
            item.setSelected(True)
        self.host.canvas_menu(event.globalPos())
        event.accept()

    def fit_canvas(self):
        self.auto_fit = True
        pad = 24 if self.host.design_mode else 0
        mode = "fit" if self.host.design_mode else self.scale_mode
        if mode == "none":
            if not self.host.design_mode:
                policy = Qt.ScrollBarPolicy.ScrollBarAsNeeded
                self.setHorizontalScrollBarPolicy(policy); self.setVerticalScrollBarPolicy(policy)
            self.resetTransform()
        elif self.host.design_mode:
            self.fitInView(self.scene().sceneRect().adjusted(-pad, -pad, pad, pad), Qt.AspectRatioMode.KeepAspectRatio)
        else:
            # Operation: the page fills the window edge to edge. fitInView keeps a 2 px
            # margin and may leave scroll bars, which look like a badly scaled screen.
            policy = Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            self.setHorizontalScrollBarPolicy(policy); self.setVerticalScrollBarPolicy(policy)
            bounds = self.scene().sceneRect()
            sx = self.viewport().width() / bounds.width()
            sy = self.viewport().height() / bounds.height()
            if mode != "stretch":
                sx = sy = min(sx, sy)
            self.setTransform(QTransform.fromScale(sx, sy))
            self.centerOn(bounds.center())
        self.update_zoom_label()

    def update_zoom_label(self):
        if not self.host.design_mode or not hasattr(self.host,"zoom_field"):
            return
        field = self.host.zoom_field; field.blockSignals(True)
        percent = f"{round(self.transform().m11()*100)}%"
        if self.auto_fit:
            field.setItemText(0,tr("Encajar ({percent})", percent=percent)); field.setCurrentIndex(0)
        else:
            index = field.findText(percent)
            if index < 0:
                if field.count()>6:
                    field.setItemText(6,percent)
                else:
                    field.addItem(percent)
                index=6
            field.setCurrentIndex(index)
        field.blockSignals(False)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.auto_fit and self.scene() and not self.scene().sceneRect().isEmpty():
            self.fit_canvas()

    def wheelEvent(self, event):
        if self.host.design_mode and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.auto_fit = False
            factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
            if 0.15 <= self.transform().m11() * factor <= 4:
                self.scale(factor, factor)
                self.update_zoom_label()
            event.accept()
        else:
            super().wheelEvent(event)

    def accepts(self, mime):
        # Toolbox kinds, and library objects dragged from the «Librerías» tree.
        return self.host.design_mode and (mime.hasFormat("application/x-abscada-element")
                                          or mime.hasFormat("application/x-abscada-template"))

    def dragEnterEvent(self, event):
        if self.accepts(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if self.accepts(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        mime = event.mimeData()
        if self.host.design_mode and mime.hasFormat("application/x-abscada-template"):
            name = bytes(mime.data("application/x-abscada-template")).decode("utf-8")
            position = self.mapToScene(event.position().toPoint())
            event.setDropAction(Qt.DropAction.CopyAction); event.accept()
            # After the drop has finished: the insertion may open a dialog to link parameters.
            QTimer.singleShot(0, lambda: self.host.insert_library_object(name, position))
        elif self.host.design_mode and mime.hasFormat("application/x-abscada-element"):
            kind = bytes(mime.data("application/x-abscada-element")).decode()
            position = self.mapToScene(event.position().toPoint())
            self.host.add_element(kind, position)
            event.acceptProposedAction()
        else:
            super().dropEvent(event)


class InlineEntry(QLineEdit):
    """Box shown over an input while its value is typed: Enter writes, Esc or leaving cancels."""
    finished = Signal(object)   # the text, or None when cancelled

    def __init__(self, text, element):
        super().__init__(text)
        self._done = False
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet(f"QLineEdit {{ background: white; color: #1c3b59; border: 2px solid #147d75; border-radius: 4px;"
                           f" font-size: {int(element.get('font_size', 15))}px; padding: 0 4px; selection-background-color: #147d75; }}")

    def _finish(self, value):
        if not self._done:
            self._done = True
            self.finished.emit(value)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._finish(self.text())
        elif event.key() == Qt.Key.Key_Escape:
            self._finish(None)
        else:
            super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._finish(None)


class ElementItem(QGraphicsObject):
    def __init__(self, host, element):
        super().__init__()
        self.host, self.element = host, element
        self.fixed_bounds = self.bounds()
        self.resizing = False
        self.node_index = None
        self.selection_only = False
        self.dragged = False
        self.pressed = False
        self.setPos(element["x"], element["y"])
        if host.design_mode:
            self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable |
                          QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
            self.setAcceptHoverEvents(True)
        else:
            self.setCursor(Qt.CursorShape.PointingHandCursor if element["kind"] in {"button", "input"} else Qt.CursorShape.ArrowCursor)
            if element["kind"] == "screen_container":
                # Its screen is drawn as children of this item, clipped to it.
                self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemClipsChildrenToShape, True)
                from .screen_container import ScreenContainer
                host.containers[element['id']] = ScreenContainer(host, element, self)
            if element["kind"] in {"trend", "alarm_view"} and not getattr(host,"preview_mode",False):
                from .viewers import create
                self.proxy = QGraphicsProxyWidget(self)
                widget = create(host.project, element, host.runtime)
                self.proxy.setWidget(widget)
                widget.setMinimumSize(0, 0)
                # Laid out at its own size: the view scales it uniformly with the rest of the screen.
                self.proxy.resize(element["w"], element["h"])
        self.setToolTip(element.get("tag", element["id"]))
        from .dynamics import animated
        self.dependencies = set() if host.design_mode else dependencies(element)
        self.is_animated = not host.design_mode and animated(element)
        if host.design_mode:
            self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, not element.get('editor_locked',False))
            if element.get('editor_hidden'): self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        else:
            self.refresh_state()
            if not self.dependencies and not self.is_animated and element["kind"] not in {"screen_container", "trend", "alarm_view"}:
                # Fixed drawing (frames, labels, pipes...): painted once per zoom, then copied.
                self.setCacheMode(QGraphicsItem.CacheMode.DeviceCoordinateCache)

    def refresh_state(self):
        if self.host.design_mode: return
        from .dynamics import permitted
        visible=permitted(self.element,self.host.samples,'visible')
        enabled=permitted(self.element,self.host.samples,'enabled')
        sample=self.host.samples.get(self.element.get('tag'))
        # What was started is stopped without a valid value; the other controls are checked on release.
        lost = self.element.get('action') in {'momentary','press_release'} and sample and sample.quality!='good'
        if self.pressed and (not visible or not enabled or lost): self.cancel_press()
        self.setVisible(visible)
        self.setEnabled(enabled)
        self.setOpacity(1 if enabled or self.element.get("dynamics",{}).get("disabled") else .55)
        sample=self.host.samples.get(self.element.get('tag'))
        from .project_languages import resolve, default_language
        code = getattr(getattr(self.host, 'runtime', None), 'language', default_language(self.host.project))
        detail=resolve(self.element.get('tooltip', self.element.get('tag',self.element['id'])), code, default_language(self.host.project))
        if sample and sample.quality!='good': detail+=tr(' · Último valor; calidad ')+{'bad':tr('Mala'),'uncertain':tr('Incierta')}.get(sample.quality,sample.quality)
        if not enabled: detail+=' · '+resolve(self.element.get('dynamics',{}).get('disabled_reason',tr('No se cumple el permiso de operación')), code, default_language(self.host.project))
        self.setToolTip(detail)
        self.update()

    def cancel_press(self):
        if self.pressed and self.element.get('action') in {'momentary','press_release'}:
            self.host.actuate(self.element,phase='release')
        self.pressed=False

    def sceneEvent(self,event):
        if event.type()==QEvent.Type.UngrabMouse and not self.host.design_mode: self.cancel_press()
        return super().sceneEvent(event)

    def boundingRect(self):
        # In operation nothing moves or resizes the element, and Qt asks for this many times
        # in each repaint.
        return self.bounds() if self.host.design_mode else self.fixed_bounds

    def bounds(self):
        pad = max(8, self.element.get("stroke_width", stroke_width(self.element["kind"]))*2)
        w, h = self.element["w"], self.element["h"]
        dynamics = {} if self.host.design_mode else self.element.get("dynamics", {})
        if {"rotation", "spin"} & set(dynamics):
            # A turning element sweeps the circle around its centre.
            pad += (math.hypot(w, h) - min(w, h)) / 2
        if "scale" in dynamics:
            factor = max(1, dynamics["scale"].get("from", 1), dynamics["scale"].get("to", 2))
            pad += max(w, h) * (factor - 1)
        bounds = QRectF(-pad, -pad, w+2*pad, h+2*pad)
        if "move" in dynamics:
            # Everywhere it can travel: from its place to its place plus (x, y).
            bounds = bounds.united(bounds.translated(dynamics["move"].get("x", 0), dynamics["move"].get("y", 0)))
        return bounds

    def shape(self):
        if self.element["kind"] in PATH_KINDS:
            stroker = QPainterPathStroker(); stroker.setWidth(max(12,self.element.get("stroke_width", stroke_width(self.element["kind"]))))
            path = stroker.createStroke(element_path(self.element))
            if self.isSelected():
                for x,y in self.element["points"]:
                    path.addEllipse(QPointF(x*self.element["w"],y*self.element["h"]),8,8)
            return path
        path = QPainterPath(); path.setFillRule(Qt.FillRule.WindingFill); rect = QRectF(0,0,self.element["w"],self.element["h"])
        path.addEllipse(rect) if self.element["kind"] == "ellipse" else path.addRect(rect)
        if self.element["kind"] in SHAPE_KINDS and not self.element.get("filled",True):
            stroker = QPainterPathStroker(); stroker.setWidth(max(10,self.element.get("stroke_width",2)))
            path = stroker.createStroke(path)
        if self.isSelected():
            for point in self.resize_handles().values():
                path.addRect(QRectF(point.x()-6,point.y()-6,12,12))
        return path

    def resize_handles(self):
        w,h = self.element["w"],self.element["h"]
        return {"nw":QPointF(0,0),"n":QPointF(w/2,0),"ne":QPointF(w,0),"e":QPointF(w,h/2),
            "se":QPointF(w,h),"s":QPointF(w/2,h),"sw":QPointF(0,h),"w":QPointF(0,h/2)}

    def resize_at(self, position):
        if self.element["kind"] in PATH_KINDS:
            return None
        return next((key for key,point in self.resize_handles().items() if (point-position).manhattanLength() <= 12),None)

    def node_at(self, position):
        if self.element["kind"] not in PATH_KINDS:
            return None
        for i,(x,y) in enumerate(self.element["points"]):
            if (position-QPointF(x*self.element["w"],y*self.element["h"])).manhattanLength() <= 12:
                return i
        return None

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        runtime = None if self.host.design_mode else getattr(self.host, "runtime", None)
        if runtime is not None:
            with using_language(runtime.language):
                draw_element(painter, self.element, self.host)
        elif not self.host.design_mode or not self.element.get("editor_hidden"):
            draw_element(painter, self.element, self.host)
        if self.isSelected():
            rect = QRectF(0, 0, self.element["w"], self.element["h"])
            painter.setPen(QPen(QColor("#218cba"), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(rect)
            painter.setBrush(QColor("#218cba"))
            points = [QPointF(x*self.element["w"],y*self.element["h"]) for x,y in self.element["points"]] if self.element["kind"] in PATH_KINDS else self.resize_handles().values()
            for point in points:
                painter.drawRect(QRectF(point.x()-3, point.y()-3, 6, 6))

    def hoverMoveEvent(self, event):
        handle = self.resize_at(event.pos()) if self.isSelected() and len(self.scene().selectedItems())==1 else None
        cursor = {"nw":Qt.CursorShape.SizeFDiagCursor,"se":Qt.CursorShape.SizeFDiagCursor,
            "ne":Qt.CursorShape.SizeBDiagCursor,"sw":Qt.CursorShape.SizeBDiagCursor,
            "n":Qt.CursorShape.SizeVerCursor,"s":Qt.CursorShape.SizeVerCursor,
            "e":Qt.CursorShape.SizeHorCursor,"w":Qt.CursorShape.SizeHorCursor}.get(handle,Qt.CursorShape.SizeAllCursor)
        self.setCursor(cursor)
        super().hoverMoveEvent(event)

    def mousePressEvent(self, event):
        if not self.host.design_mode:
            if self.element["kind"] in {"button", "input"} and event.button() == Qt.MouseButton.LeftButton:
                self.pressed = True
                if self.element.get('action') in {'momentary','press_release'}: self.host.actuate(self.element,phase='press')
                event.accept()
            else:
                event.ignore()
            return
        if self.host.design_mode:
            if self.element.get('editor_locked'):
                self.setSelected(True); event.accept(); return
            self.host.begin_interaction()
            self.selection_only = not self.isSelected()
            group=self.element.get('group')
            if group and self.isSelected() and not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                for item in self.scene().items():
                    if hasattr(item,'element') and item.element.get('group')==group:item.setSelected(True)
            self.dragged = False
            self.node_index = self.node_at(event.pos()) if self.isSelected() and len(self.scene().selectedItems())==1 else None
            if self.node_index is not None:
                self.node_origin = world_points(self.element)
            self.resizing = self.resize_at(event.pos()) if self.isSelected() and len(self.scene().selectedItems())==1 else None
            if self.resizing:
                self.resize_origin = copy.deepcopy(self.element)
                self.resize_start = event.scenePos()
        if self.selection_only:
            if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.scene().clearSelection()
            self.setSelected(True)
            group=self.element.get('group')
            if group:
                for item in self.scene().items():
                    if hasattr(item,'element') and item.element.get('group')==group: item.setSelected(True)
            event.accept()
        elif self.resizing or self.node_index is not None:
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.host.design_mode and self.element.get('editor_locked'): event.accept(); return
        if self.selection_only:
            event.accept()
            return
        self.dragged = True
        if self.node_index is not None:
            points = copy.deepcopy(self.node_origin)
            point = self.host.snap_position(event.scenePos()); index = self.node_index
            if self.element["kind"] == "pipe":
                for adjacent in (index-1,index+1):
                    if 0 <= adjacent < len(points):
                        if points[adjacent][0] == points[index][0]:
                            points[adjacent][0] = point.x()
                        elif points[adjacent][1] == points[index][1]:
                            points[adjacent][1] = point.y()
            points[index] = [point.x(),point.y()]
            if any(p != points[0] for p in points):
                self.prepareGeometryChange(); set_points(self.element,points)
                self.setPos(self.element["x"],self.element["y"]); self.update()
            event.accept()
        elif self.resizing:
            self.prepareGeometryChange()
            original = self.resize_origin
            delta = event.scenePos()-self.resize_start
            left,top,right,bottom = original["x"],original["y"],original["x"]+original["w"],original["y"]+original["h"]
            minimum = minimum_size(self.element["kind"])
            if "w" in self.resizing: left = min(right-minimum[0],left+delta.x())
            if "e" in self.resizing: right = max(left+minimum[0],right+delta.x())
            if "n" in self.resizing: top = min(bottom-minimum[1],top+delta.y())
            if "s" in self.resizing: bottom = max(top+minimum[1],bottom+delta.y())
            self.element.update(x=round(left,1),y=round(top,1),w=round(right-left,1),h=round(bottom-top,1))
            self.setPos(self.element["x"],self.element["y"])
            self.update(); event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.host.design_mode:
            if not self.resizing and self.node_index is None and not self.selection_only:
                super().mouseReleaseEvent(event)
            moved=self.scene().selectedItems() if self.dragged and not self.resizing and self.node_index is None else []
            offset=QPointF()
            if moved and self.host.snap_action.isChecked():
                offset=self.host.snap_position(self.pos())-self.pos()
            for item in moved:
                if item.element.get('editor_locked'): continue
                x, y = item.x()+offset.x(), item.y()+offset.y()
                item.setPos(x, y)
                item.element.update(x=round(x, 1), y=round(y, 1))
            self.resizing = False
            self.node_index = None
            self.selection_only = False
            self.host.end_interaction()
        else:
            pressed, self.pressed = self.pressed, False
            super().mouseReleaseEvent(event)
            if pressed and self.element.get('action') in {'momentary','press_release'}:
                self.host.actuate(self.element,phase='release'); return
            if pressed and self.element["kind"] == "button" and event.button() == Qt.MouseButton.LeftButton and QRectF(0,0,self.element['w'],self.element['h']).contains(event.pos()):
                self.host.actuate(self.element)
            elif pressed and self.element["kind"] == "input" and event.button() == Qt.MouseButton.LeftButton and QRectF(0,0,self.element['w'],self.element['h']).contains(event.pos()):
                self.host.actuate(self.element, entry=True, editor=self.begin_edit)

    def begin_edit(self, text, commit, notice=""):
        """Type the value of an input right on it (no dialog). ``notice`` shows beside the box."""
        self.end_edit()
        entry = InlineEntry(text, self.element)
        entry.resize(int(self.element["w"]), int(self.element["h"]))
        proxy = QGraphicsProxyWidget(self)
        proxy.setWidget(entry)
        proxy.setZValue(1000)
        self.entry_proxy = proxy
        if notice:
            label = QLabel(notice)
            label.setObjectName("entryNotice")
            label.setStyleSheet("background: #b3261e; color: white; padding: 3px 6px; font-size: 13px;")
            note = QGraphicsProxyWidget(proxy)   # goes with the box
            note.setWidget(label)
            label.adjustSize()
            # Below the box and inside the screen, or above when there is no room.
            limits = proxy.mapRectFromScene(self.scene().sceneRect())
            x = max(limits.left(), min(0, limits.right() - label.width()))
            y = entry.height() + 2
            if y + label.height() > limits.bottom():
                y = -label.height() - 2
            note.setPos(x, y)
        def done(typed):
            QTimer.singleShot(0, self.end_edit)
            if typed is not None:
                QTimer.singleShot(0, lambda: commit(typed))
        entry.finished.connect(done)
        entry.selectAll()
        proxy.setFocus()
        entry.setFocus()

    def end_edit(self):
        proxy = getattr(self, "entry_proxy", None)
        self.entry_proxy = None
        if proxy is not None and shiboken6.isValid(proxy):
            proxy.deleteLater()   # the proxy owns the entry box and removes it with itself

    def mouseDoubleClickEvent(self, event):
        if not self.host.design_mode and self.element["kind"] == "input":
            event.accept()   # the first click already opened the entry box
        elif self.host.design_mode:
            if self.element["kind"] == "faceplate":
                host, template = self.host, self.element["template"]
                # Rebuild the scene after this item's mouse event has returned.
                QTimer.singleShot(0, lambda: host.open_faceplate_template(template))
            elif self.element["kind"] in {"trend", "alarm_view"}:
                QTimer.singleShot(0, self.host.configure_viewer)
            else:
                self.host.inspector.element.focus_main(self.element)
        else:
            super().mouseDoubleClickEvent(event)
