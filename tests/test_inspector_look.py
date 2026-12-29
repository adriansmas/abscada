"""Nothing is cut in the properties of any control, in Spanish and in English, in a small window.

The language is chosen when the application starts: each one is another process, which runs this file.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

ROOT = Path(__file__).resolve().parents[1]
BOX = dict(id="it", x=1200.5, y=1000.5, w=1100, h=600)


def cases():
    """(name, elements to select) of every kind of control, action and style."""
    from abscada.button_actions_editor import TITLES
    from abscada.gauges import STYLES
    from abscada.graphics import TOOL_NAMES
    own = dict(input=dict(tag="Level"), text=dict(tag="Level", decimals=2, unit="m³/h"), lamp=dict(tag="On"), bar=dict(tag="Level", min=-1000, max=1000),
               gauge=dict(tag="Level"), image=dict(source="assets/a_drawing_with_a_long_name.svg"), faceplate=dict(template="pump", bindings=dict(run="On", speed="Level")),
               trend=dict(view="v"), alarm_view=dict(view="v"), text_list=dict(tag="Level", texts=[dict(value="1", text="One")]), screen_container=dict(screen="other"),
               line=dict(points=[[0, 0], [1, 1]]), polyline=dict(points=[[0, 0], [1, 1]]), pipe=dict(points=[[0, 0], [1, 1]]))
    for kind in TOOL_NAMES:
        if kind not in ("button", "gauge"):
            yield kind, [dict(BOX, kind=kind, text="Text", **own.get(kind, {}))]
    for style in STYLES:
        yield "gauge " + style, [dict(BOX, kind="gauge", tag="Level", min=0, max=100, gauge_style=style)]
    needs = dict(set=dict(tag="Level", value=1.0), toggle=dict(tag="On"), momentary=dict(tag="On"), press_release=dict(tag="On"), screen=dict(target="other"),
                 popup=dict(target="other"), faceplate_popup=dict(template="pump", bindings=dict(run="On", speed="Level")), script=dict(script="a_script"),
                 language=dict(language="es"), sequence=dict(actions=[dict(action="set", tag="Level", value=1.0), dict(action="screen", target="other")]))
    for action in TITLES:
        yield "button " + action, [dict(BOX, kind="button", text="Text", action=action, **needs.get(action, {}))]
    yield "several", [dict(BOX, kind="text", text="A"), dict(BOX, id="it2", kind="button", text="B", action="toggle", tag="On")]
    yield "screen", []


def cut(panel):
    """The controls of ``panel`` whose text does not fit."""
    from PySide6.QtWidgets import QAbstractButton, QAbstractSpinBox, QComboBox, QLabel, QLineEdit, QWidget
    found = []
    def check(widget, text, room, needed):
        if text and room < needed:
            found.append(f"{type(widget).__name__} «{text}»: {room} < {needed}")
    for label in panel.findChildren(QLabel):
        if label.isVisible() and label.wordWrap():
            check(label, label.text(), label.height(), label.heightForWidth(label.width()))
        elif label.isVisible():
            check(label, label.text(), label.width(), label.sizeHint().width())
    for button in panel.findChildren(QAbstractButton):
        if button.isVisible():
            check(button, button.text(), button.width(), button.minimumSizeHint().width())
    for widget in panel.findChildren(QWidget):
        if widget.isVisible() and isinstance(widget, (QAbstractButton, QAbstractSpinBox, QComboBox, QLineEdit)) and not isinstance(widget.parent(), QAbstractSpinBox):
            if isinstance(widget, QAbstractButton) and not widget.text():
                continue      # only an icon
            check(widget, "its height", widget.height(), widget.fontMetrics().height() + 2)
    for field in panel.findChildren(QLineEdit):
        if field.isVisible() and not isinstance(field.parent(), QAbstractSpinBox):
            text = field.placeholderText() if not field.text() else ""
            check(field, text, field.width() - 16, field.fontMetrics().horizontalAdvance(text))
    for field in panel.findChildren(QAbstractSpinBox):
        if field.isVisible():
            check(field, field.text(), field.lineEdit().width(), field.fontMetrics().horizontalAdvance(field.text()) + 4)
    for field in panel.findChildren(QComboBox):
        if field.isVisible():
            check(field, field.currentText(), field.width() - 26, field.fontMetrics().horizontalAdvance(field.currentText()))
    return found


def main(folder, pictures=None):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    QSettings.setDefaultFormat(QSettings.Format.IniFormat); QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(Path(folder, "settings")))
    app = QApplication([])
    from abscada.project import Project
    from abscada.ui import Window
    root = Path(folder, "p"); (root / "assets").mkdir(parents=True)
    (root / "assets/a_drawing_with_a_long_name.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"/>')
    project = Project(root, dict(schema_version=1, name="I", startup_screen="main"), {},
                      [dict(name="Level", type="float", initial=0.0, writable=True), dict(name="On", type="bool", initial=False, writable=True)], [],
                      {"main": dict(width=1920, height=1080, elements=[]), "other": dict(width=800, height=600, elements=[])},
                      {"pump": dict(width=50, height=50, parameters={"run": "bool", "speed": "float"}, elements=[])})
    project.scripts["a_script"] = "pass\n"
    project.trends["v"] = dict(title="T", axes=[dict(id="y", title="Y")], curves=[])
    project.alarm_views["v"] = dict(title="A", categories=[], min_priority=1, mode="pending", allow_ack=True)
    project.save()
    window = Window(Project.load(root)); window.show()
    wrong = {}
    for size in ((1366, 740), (911, 434)):
        window.resize(*size)
        for name, elements in cases():
            window.project.screens["main"]["elements"] = elements
            window.history.reset(window.project); window.render_scene([element["id"] for element in elements])
            window.show_properties()
            app.processEvents(); app.processEvents()
            panel = window.inspector
            found = cut(panel.widget()) + ([f"{panel.horizontalScrollBar().maximum()} px more than the panel"] if panel.horizontalScrollBar().maximum() else [])
            if found:
                wrong[f"{name} {size[0]}"] = found
            if pictures:
                panel.widget().grab().save(str(Path(pictures, f"{size[0]} {name}.png")))
    print(json.dumps(wrong, ensure_ascii=False, indent=1))
    window.dirty = False; window.close()


@pytest.mark.parametrize("language", ["es", "en"])
def test_nothing_is_cut_in_the_properties_of_any_control(tmp_path, language):
    env = dict(os.environ, ABSCADA_LANG=language, PYTHONPATH=os.pathsep.join([str(ROOT / "src"), os.environ.get("PYTHONPATH", "")]), PYTHONIOENCODING="utf-8")
    done = subprocess.run([sys.executable, __file__, str(tmp_path)], env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {}


if __name__ == "__main__":
    main(*sys.argv[1:])
