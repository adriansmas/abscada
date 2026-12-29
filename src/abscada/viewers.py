"""The alarm and trend controls of a screen: in operation, and their picture in Studio.

``alarm_viewer`` and ``trend_viewer`` are the controls; ``viewer_tools`` is what they share.
"""
from collections import OrderedDict
import json
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QPainter, QPixmap
from .alarm_viewer import AlarmViewer
from .project_languages import default_language
from .trend_viewer import TrendViewer, curve_types
from .viewer_tools import COMMANDS, READERS, Viewer  # noqa: F401  (part of this module's interface)

KINDS = {"trend", "alarm_view"}
PICTURES = 64
_pictures = OrderedDict()


def create(project, element, runtime=None, example=None):
    if element["kind"] == "trend":
        return TrendViewer(project, project.trends[element["view"]], runtime, example=example)
    return AlarmViewer(project, runtime, project.alarm_views[element["view"]], example=example)


def picture(project, element, width, height, scale, language):
    """The control as it will be in operation at that size, with example data: the same widgets,
    not a drawing that resembles them. Kept until something it shows changes."""
    views = project.trends if element["kind"] == "trend" else project.alarm_views
    config = views.get(element.get("view"))
    if config is None:
        return None
    width, height = max(1, round(width)), max(1, round(height))
    scale = min(4.0, max(0.25, round(scale, 2)))
    if element["kind"] == "trend":
        needs = curve_types(project, config)
    else:
        needs = project.alarms
    key = (element["kind"], width, height, scale, language, default_language(project),
           json.dumps([config, needs], sort_keys=True, default=str))
    if key in _pictures:
        _pictures.move_to_end(key)
        return _pictures[key]
    widget = create(project, element, example=language)
    widget.setMinimumSize(0, 0)
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    widget.resize(width, height)
    widget.show()          # lays it out as when it is shown, without a window appearing
    widget.layout().activate()
    result = QPixmap(round(width * scale), round(height * scale))
    result.setDevicePixelRatio(scale)
    result.fill(Qt.GlobalColor.white)
    painter = QPainter(result)
    widget.render(painter, QPoint(0, 0))
    painter.end()
    widget.close()
    widget.deleteLater()
    _pictures[key] = result
    while len(_pictures) > PICTURES:
        _pictures.popitem(last=False)
    return result
