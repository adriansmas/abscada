"""The properties panel: every property of every control is shown, edited, saved and reopened."""
import copy
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QCheckBox, QComboBox, QLineEdit, QMessageBox

from abscada.graphic_properties import ColorField
from abscada.graphics import TOOL_NAMES
from abscada.project import Project
from abscada.ui import Window

LAMP = dict(id="lamp", kind="lamp", x=0, y=0, w=40, h=40, tag="$run")


class Panel:
    """The panel as the user handles it, by the name of each property."""
    def __init__(self, studio):
        self.studio = studio

    def widgets(self):
        panel = self.studio.inspector.element
        found = {name: part.widget for name, part in panel.properties.items() if name != "bindings"}
        return found | {("bindings", key): combo for key, combo in panel.properties["bindings"].combos.items()}

    def visible(self):
        return {key for key, widget in self.widgets().items() if widget.isVisible()}

    def __getitem__(self, key):
        """What the user reads."""
        widget = self.widgets()[key]
        if isinstance(widget, QComboBox):
            return widget.currentText()
        if isinstance(widget, QCheckBox):
            return widget.isChecked()
        return widget.value() if isinstance(widget, QAbstractSpinBox) else widget.text()

    def __setitem__(self, key, value):
        """Written or chosen as the user does it."""
        widget = self.widgets()[key]
        assert widget.isVisible() and widget.isEnabled(), key
        if isinstance(widget, QCheckBox):
            if widget.isChecked() != value:
                widget.click()
        elif isinstance(widget, QComboBox):
            index = widget.findText(value)
            if index < 0:
                assert widget.isEditable(), (key, value)
                widget.setEditText(value); QTest.keyClick(widget, Qt.Key.Key_Return)
            else:
                widget.setCurrentIndex(index); widget.activated.emit(index)
        else:
            line = widget.input if isinstance(widget, ColorField) else widget if isinstance(widget, QLineEdit) else widget.lineEdit()
            line.setFocus(); line.selectAll()
            QTest.keyClick(line, Qt.Key.Key_Delete)
            QTest.keyClicks(line, str(value).replace(".", line.locale().decimalPoint()) if isinstance(value, float) else str(value))
            QTest.keyClick(line, Qt.Key.Key_Return)
        QApplication.processEvents()


@pytest.fixture
def errors(monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))
    return shown


@pytest.fixture
def studio(tmp_path, errors):
    app = QApplication.instance() or QApplication([])
    variable = lambda name, kind, initial, writable=True: dict(name=name, type=kind, initial=initial, writable=writable)
    screen = lambda *elements: dict(width=1200, height=900, elements=list(elements))
    project = Project(
        tmp_path, dict(schema_version=1, name="Inspector", startup_screen="main", languages=["es", "en"], default_language="es"), {},
        [variable("Run", "bool", False), variable("Stop", "bool", False), variable("Level", "float", 0.0), variable("Count", "int", 0),
         variable("Name", "string", ""), variable("Seen", "float", 0.0, False), variable("Lit", "bool", False, False)], [],
        {"main": screen(), "second": screen(),
         "layout": screen(dict(id="zone", kind="screen_container", x=0, y=0, w=300, h=300, screen="second"))},
        {"pump": dict(width=100, height=60, parameters={"run": "bool"}, elements=[LAMP]),
         "motor": dict(width=100, height=60, parameters={"run": "bool", "speed": "float"},
                       elements=[LAMP, dict(id="speed", kind="text", x=0, y=0, w=40, h=20, text="", tag="$speed")])},
        scripts={"one": "a = 1\n", "two": "b = 2\n"})
    project.save()
    window = Window(Project.load(tmp_path))
    window.resize(1366, 900); window.show(); window.activateWindow(); app.processEvents()
    yield window
    window.drafts.discard(); window.dirty = False
    window.close(); app.processEvents()


def selected(studio):
    (item,) = studio.scene.selectedItems()
    return item.element


def place(studio, kind, **values):
    """A new control with only what it cannot do without, selected."""
    element = dict(id="it", kind=kind, x=20, y=30, w=400, h=300)
    if kind in {"line", "polyline", "pipe"}:
        element["points"] = [[0, 0], [1, 1]]
    if kind == "faceplate":
        element.update(template="motor", bindings={"run": "", "speed": ""})
    if kind == "screen_container":
        element["screen"] = ""
    if kind in {"trend", "alarm_view"}:
        studio.add_element(kind)
        return selected(studio)
    element.update(values)
    studio.change(lambda: studio.document()["elements"].append(element), selected_ids=[element["id"]])
    QApplication.processEvents()
    return selected(studio)


def reopened(studio):
    """The control in a Studio that opens the saved project, selected."""
    assert studio.save_project()
    identifier = selected(studio)["id"]
    again = Window(Project.load(studio.project.root))
    again.resize(1366, 900); again.show()
    again.render_scene([identifier]); QApplication.processEvents()
    return again


COMMON = {"id", "x", "y", "w", "h"}
TEXT = {"font_size", "bold", "text_align", "text_color", "border_color", "color"}
STROKE = {"stroke_color", "stroke_width", "stroke_style"}
# What each control offers.
SHOWN = {
    "text": TEXT | {"text", "tag", "unit", "decimals", "tooltip"},
    "input": TEXT | {"text", "tag", "unit", "decimals", "tooltip"},
    "text_list": TEXT | {"tag", "tooltip"},
    "lamp": {"tag", "tooltip"},
    "bar": {"tag", "tooltip", "min", "max"},
    "gauge": {"text", "tag", "unit", "decimals", "tooltip", "min", "max", "gauge_style", "warning", "alarm", "warning_from", "alarm_from", "color"},
    "image": {"tooltip"},
    "button": TEXT | {"text", "tag", "tooltip", "action"},
    "rectangle": STROKE | {"filled", "color"}, "ellipse": STROKE | {"filled", "color"},
    "line": STROKE | {"arrows"}, "polyline": STROKE | {"arrows"}, "pipe": STROKE | {"arrows"},
    "screen_container": {"container_screen"}, "faceplate": {("bindings", "run"), ("bindings", "speed")},
    "trend": set(), "alarm_view": set(),
}
# What a button shows besides its text and appearance, by action.
ACTIONS = {
    "toggle": {"tag"}, "momentary": {"tag"}, "set": {"tag", "value"}, "press_release": {"tag", "press_value", "release_value"},
    "screen": {"screen", "target_container"}, "popup": {"screen", "modal", "monitor", "mode", "on_top"},
    "faceplate_popup": {"template", "title", "modal", "monitor", "mode", "on_top", ("bindings", "run"), ("bindings", "speed")},
    "close_popup": set(), "script": {"script"}, "set_language": {"language"}, "sequence": set(),
}
TITLES = {
    "toggle": "Alternar marcha / paro", "set": "Escribir valor", "screen": "Abrir pantalla", "popup": "Abrir emergente",
    "faceplate_popup": "Abrir objeto de librería emergente", "close_popup": "Cerrar emergente", "script": "Ejecutar script",
    "set_language": "Cambiar idioma", "momentary": "Pulsador momentáneo (1 / 0)", "press_release": "Escribir al pulsar y soltar",
    "sequence": "Lista de acciones"}
# What is written in each property, and what the project keeps.
WRITTEN = dict(
    id=("otro", "otro"), x=(41.5, 41.5), y=(52.0, 52), w=(433.0, 433), h=(344.0, 344), text=("Pump", "Pump"), unit=("bar", "bar"),
    decimals=(4, 4), tooltip=("Help", "Help"), font_size=(33, 33), bold=(True, True), text_align=("Derecha", "right"),
    text_color=("#102030", "#102030"), border_color=("#405060", "#405060"), color=("#708090", "#708090"), min=(-5.5, -5.5), max=(250.0, 250),
    warning=("70,5", 70.5), alarm=("80", 80), stroke_color=("#aabbcc", "#aabbcc"), stroke_width=(7.5, 7.5), stroke_style=("Punteado", "dot"),
    arrows=("Ambos", "both"), filled=(False, False), container_screen=("second", "second"))
WRITTEN["gauge_style"] = None      # by position: see the test
TAGS = {"text": "Seen", "input": "Level", "text_list": "Count", "lamp": "Lit", "bar": "Seen", "gauge": "Count", "button": "Run"}


def test_every_control_is_checked_here():
    assert set(SHOWN) == set(TOOL_NAMES)


@pytest.mark.parametrize("kind", SHOWN)
def test_what_each_control_shows(studio, kind):
    place(studio, kind)
    assert Panel(studio).visible() == COMMON | SHOWN[kind]
    assert studio.inspector.horizontalScrollBar().maximum() == 0


@pytest.mark.parametrize("kind", SHOWN)
def test_every_property_is_edited_saved_and_reopened(studio, errors, kind):
    place(studio, kind)
    panel, expected = Panel(studio), {}
    for key in sorted(COMMON | SHOWN[kind], key=str):
        if key in {"action", "warning_from", "alarm_from", ("bindings", "run"), ("bindings", "speed")}:
            continue       # they have their own tests
        if key == "tag":
            written = stored = TAGS[kind]
        elif key == "gauge_style":
            combo = panel.widgets()[key]
            written, stored = combo.itemText(2), combo.itemData(2)
        else:
            written, stored = WRITTEN[key]
        panel[key] = written
        assert not errors, key
        name = "screen" if key == "container_screen" else key
        assert selected(studio)[name] == stored, key
        expected[name] = stored
        shown = panel[key]
        assert (shown == stored if isinstance(shown, float) else str(shown).replace(".", ",") == str(written)), key
    element = selected(studio)
    assert {key: element[key] for key in expected} == expected
    again = reopened(studio)
    shown = Panel(again)
    assert selected(again) == element
    assert {key: shown[key] for key in shown.visible()} == {key: panel[key] for key in panel.visible()}
    again.close()


@pytest.mark.parametrize("kind", SHOWN)
def test_each_edit_is_one_step_that_can_be_undone(studio, kind):
    before = copy.deepcopy(place(studio, kind))
    steps = len(studio.history.past)
    Panel(studio)["x"] = 77.0
    assert len(studio.history.past) == steps + 1 and selected(studio)["x"] == 77
    studio.undo()
    assert selected(studio) == before and Panel(studio)["x"] == 20 if kind not in {"trend", "alarm_view"} else True


def test_an_empty_property_is_taken_out(studio):
    place(studio, "gauge", tag="Level", tooltip="Help", color="#102030", warning=1, alarm=2)
    panel = Panel(studio)
    for key in ("tag", "tooltip", "color", "warning", "alarm"):
        panel[key] = ""
        assert key not in selected(studio), key


@pytest.mark.parametrize("kind,key,text,reason", [
    ("text", "color", "nada", "Color inválido"), ("text", "text_color", "nada", "Color inválido"), ("button", "border_color", "nada", "Color inválido"),
    ("gauge", "warning", "mucho", "Umbral inválido"), ("gauge", "alarm", "x", "Umbral inválido"), ("text", "tag", "None", "inexistente"),
    ("text", "id", "", "nombre"), ("rectangle", "stroke_color", "nada", "olor")])
def test_what_is_not_valid_is_refused_with_its_reason_and_stays(studio, errors, kind, key, text, reason):
    before = copy.deepcopy(place(studio, kind))
    panel = Panel(studio)
    panel[key] = text
    assert len(errors) == 1 and reason in errors[0]
    assert selected(studio) == before and panel[key] == text
    assert studio.document()["elements"][-1] == before and not studio.history.changes(studio.project)


@pytest.mark.parametrize("kind,key,low,high", [("text", "font_size", 8, 72), ("input", "decimals", 0, 10), ("gauge", "decimals", 0, 10), ("line", "stroke_width", 1, 100),
                                               ("text", "x", -10000, 10000), ("text", "w", 1, 10000), ("trend", "h", 280, 10000)])
def test_limits(studio, kind, key, low, high):
    place(studio, kind)
    widget = Panel(studio).widgets()[key]
    assert (widget.minimum(), widget.maximum()) == (low, high)


def test_only_compatible_variables_are_offered(studio):
    offered = lambda: [combo.itemText(i) for combo in [Panel(studio).widgets()["tag"]] for i in range(combo.count())]
    for kind, names in (("text", ["Run", "Stop", "Level", "Count", "Name", "Seen", "Lit"]), ("lamp", ["Run", "Stop", "Lit"]),
                        ("bar", ["Level", "Count", "Seen"]), ("input", ["Run", "Stop", "Level", "Count", "Name"])):
        place(studio, kind, id=kind)
        assert offered() == [""] + names, kind


def test_texts_are_edited_in_the_language_chosen(studio):
    place(studio, "text", text="Bomba")
    panel = Panel(studio)
    studio.editing_language_field.setCurrentText("en"); QApplication.processEvents()
    panel["text"] = "Pump"; panel["tooltip"] = "Help"
    assert selected(studio)["text"] == {"es": "Bomba", "en": "Pump"}
    studio.editing_language_field.setCurrentText("es"); QApplication.processEvents()
    assert panel["text"] == "Bomba"


def test_the_layout_of_a_container_offers_what_it_can_show(studio):
    place(studio, "screen_container")
    combo = Panel(studio).widgets()["container_screen"]
    assert [combo.itemText(i) for i in range(combo.count())] == ["(sin pantalla)", "second"]      # neither itself nor another layout


def test_the_parameters_of_an_object(studio):
    place(studio, "faceplate")
    panel = Panel(studio)
    combo = panel.widgets()[("bindings", "speed")]
    assert [combo.itemText(i) for i in range(combo.count())] == ["(sin asignar)", "Level", "Seen"]
    panel[("bindings", "run")] = "Run"; panel[("bindings", "speed")] = "Seen"
    assert selected(studio)["bindings"] == {"run": "Run", "speed": "Seen"} and "tag" not in selected(studio)
    again = reopened(studio)
    assert Panel(again)[("bindings", "run")] == "Run" and Panel(again)[("bindings", "speed")] == "Seen"
    again.close()
    panel[("bindings", "run")] = "(sin asignar)"
    assert selected(studio)["bindings"] == {"run": "", "speed": "Seen"}


# --- buttons ------------------------------------------------------------------------------------------

def button(studio, action, **values):
    place(studio, "button")
    panel = Panel(studio)
    if action != "toggle":
        panel["action"] = TITLES[action]
    for key, value in values.items():
        panel[key] = value
    return panel


@pytest.mark.parametrize("action", ACTIONS)
def test_what_each_action_shows(studio, errors, action):
    panel = button(studio, action)
    assert panel.visible() == COMMON | SHOWN["button"] - {"tag"} | ACTIONS[action] and not errors
    assert panel["action"] == TITLES[action]


@pytest.mark.parametrize("action,values,stored", [
    ("toggle", dict(tag="Run"), dict(tag="Run")),
    ("momentary", dict(tag="Stop"), dict(tag="Stop")),
    ("screen", dict(screen="second", target_container="zone"), dict(screen="second", target_container="zone")),
    ("popup", dict(screen="second", modal=True, monitor="Monitor 2", on_top=True), dict(screen="second", modal=True, window=dict(monitor=2, on_top=True))),
    ("faceplate_popup", dict(template="motor", title="Motor 1", modal=True, monitor="Monitor 3"),
     dict(template="motor", title="Motor 1", modal=True, window=dict(monitor=3), bindings=dict(run="", speed=""))),
    ("close_popup", {}, {}), ("script", dict(script="two"), dict(script="two")), ("set_language", dict(language="en"), dict(language="en")),
])
def test_each_action_is_edited_saved_and_reopened(studio, errors, action, values, stored):
    panel = button(studio, action, **values)
    element = selected(studio)
    assert not errors and element.get("action", "toggle") == action
    assert {key: element.get(key) for key in stored} == stored
    again = reopened(studio)
    shown = Panel(again)
    assert selected(again) == element
    assert {key: shown[key] for key in shown.visible()} == {key: panel[key] for key in panel.visible()}
    again.close()


def test_a_parameter_of_the_object_a_button_opens(studio):
    panel = button(studio, "faceplate_popup", template="pump")
    panel[("bindings", "run")] = "Lit"
    assert selected(studio)["bindings"] == {"run": "Lit"}
    panel["title"] = "One"; panel["title"] = ""
    assert "title" not in selected(studio)


def test_a_value_has_the_type_of_its_variable(studio, errors):
    panel = button(studio, "toggle", tag="Level")
    assert selected(studio)["action"] == "set" and selected(studio)["value"] == 0.0      # it cannot be toggled
    panel["value"] = "mal"
    assert "número" in errors.pop() and panel["value"] == "mal" and selected(studio)["value"] == 0.0
    panel["value"] = "2"
    assert selected(studio)["value"] == 2.0 and isinstance(selected(studio)["value"], float)
    panel = button_again(studio, "press_release", "Name")
    panel["press_value"] = "on"; panel["release_value"] = "off"
    assert (selected(studio)["press_value"], selected(studio)["release_value"]) == ("on", "off")


def button_again(studio, action, tag):
    studio.delete_element()
    return button(studio, action, tag=tag)


def test_a_list_of_actions_starts_with_the_one_it_had(studio):
    button(studio, "script", script="two")
    panel = Panel(studio)
    panel["action"] = TITLES["sequence"]
    element = selected(studio)
    assert element["actions"] == [dict(action="script", script="two")] and "script" not in element
    panel["action"] = TITLES["close_popup"]
    assert "actions" not in selected(studio)


# --- an edit writes what the user has changed, and only that --------------------------------------------

@pytest.mark.parametrize("kind", SHOWN)
def test_changing_a_property_changes_nothing_else(studio, kind):
    before = copy.deepcopy(place(studio, kind))
    Panel(studio)["x"] = 77.0
    assert selected(studio) == dict(before, x=77)


def test_what_is_shown_is_what_is_drawn(studio):
    """What an element does not say is shown as it is painted, not with the default of another control."""
    place(studio, "gauge", id="g"); assert Panel(studio)["decimals"] == 1
    place(studio, "input", id="i"); assert Panel(studio)["decimals"] == 2
    place(studio, "button", id="b"); assert Panel(studio)["border_color"] == "#9bc9c4"
    place(studio, "text", id="t", color="#102030"); assert Panel(studio)["text_color"] == "#f8fafc"


# What the project keeps of each action, besides the action.
KEPT = {"toggle": set(), "momentary": set(), "set": {"value"}, "press_release": {"press_value", "release_value"}, "screen": {"screen"},
        "popup": {"screen"}, "faceplate_popup": {"template", "bindings"}, "close_popup": set(), "script": {"script"},
        "set_language": {"language"}, "sequence": {"actions"}}


@pytest.mark.parametrize("first", KEPT)
def test_an_action_leaves_nothing_behind_when_it_is_replaced(studio, errors, first):
    place(studio, "button")
    panel = Panel(studio)
    alone = set(selected(studio)) | {"action"}
    for second in KEPT:
        for action in (first, second):
            if panel["action"] != TITLES[action]:
                panel["action"] = TITLES[action]
            assert set(selected(studio)) - {"action"} == alone - {"action"} | KEPT[action], (first, second)
    assert not errors


@pytest.mark.parametrize("action,first,then", [
    ("set", dict(value=0.0), dict(value=False)), ("press_release", dict(press_value=1.0, release_value=0.0), dict(press_value=True, release_value=False))])
def test_the_variable_can_be_chosen_after_the_action_and_changed(studio, errors, action, first, then):
    panel = button(studio, action, tag="Level")
    values = lambda expected: {key: selected(studio)[key] for key in expected}
    assert not errors and values(first) == first
    panel["tag"] = "Run"
    assert not errors and selected(studio)["tag"] == "Run"
    assert all(type(value) is bool for value in values(then).values())
    panel["tag"] = "None"
    assert len(errors) == 1 and selected(studio)["tag"] == "Run"


def test_a_value_that_suits_the_new_variable_is_kept(studio):
    panel = button(studio, "set", tag="Level", value="7")
    panel["tag"] = "Count"
    assert selected(studio)["value"] == 7 and isinstance(selected(studio)["value"], int)


# --- one definition -----------------------------------------------------------------------------------

def test_the_definition_is_the_only_list_of_properties(studio):
    from abscada.dynamics import KNOWN_PROPERTIES
    from abscada.element_properties import definition, properties
    parts = properties(definition())
    assert len({part.name for part in parts}) == len(parts)
    assert {part.inside or part.key for part in parts} <= KNOWN_PROPERTIES
    assert {part.name for part in parts if part.common} == {part.name for part in studio.inspector.common.properties}


def test_several_elements_show_the_properties_they_share(studio):
    place(studio, "text", id="a", font_size=20); place(studio, "button", id="b", font_size=20); place(studio, "lamp", id="c")
    common, shown = studio.inspector.common, lambda: {part.name for part in studio.inspector.common.properties if part.widget.isVisible()}
    studio.render_scene(["a", "b"]); QApplication.processEvents()
    assert shown() == {"w", "h", "font_size", "text_color", "border_color", "color"} and common["font_size"].value() == 20
    assert common["border_color"].text() == ""      # each one has its own
    common["color"].input.setText("nada"); common.apply_now()
    assert all("color" not in item.element for item in studio.scene.selectedItems())
    common["color"].input.setText("#123456"); common.apply_now()
    assert all(item.element["color"] == "#123456" and "border_color" not in item.element for item in studio.scene.selectedItems())
    studio.render_scene(["a", "c"]); QApplication.processEvents()
    assert shown() == {"w", "h"}
