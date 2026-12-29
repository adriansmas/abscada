"""What Studio remembers of the variables gives the same answers as checking everything again."""
import copy
import random
from pathlib import Path
import pytest
from abscada import checked_variables, variable_links
from abscada.checked_variables import CheckedVariables
from abscada.project import Project

ROOT = Path(__file__).resolve().parents[1]


def answer(check):
    try:
        return check()
    except ValueError as exc:
        return str(exc), exc.document, exc.item


@pytest.mark.parametrize("seed", range(6))
def test_the_answers_are_those_of_a_check_from_scratch(seed):
    """Random edits, right and wrong, of variables, types and connections, taken back or not."""
    rnd = random.Random(seed)
    project = Project.load(ROOT / "examples/hydro")
    checked, refused = CheckedVariables(), 0
    linked = [v for v in project.variables if v.get("bindings") or v.get("binding")]
    kind = next(v["type"] for v in linked if v["type"] in project.types)
    for step in range(60):
        before = copy.deepcopy((project.variables, project.types, project.connections))
        variable = rnd.choice(project.variables)
        links = variable.get("bindings") or ({"": variable["binding"]} if "binding" in variable else {})
        rnd.choice([
            lambda: variable.update(writable=rnd.choice([True, False, 1, "si"])),
            lambda: variable.update(initial=rnd.choice([True, 1, 1.0, "x", {}])),
            lambda: variable.update(type=rnd.choice(["bool", "float", "Nada", 3])),
            lambda: variable.update(name=rnd.choice(["Nueva", "con.punto", "", project.variables[0]["name"]])),
            lambda: variable.pop(rnd.choice(["type", "initial", "name", "writable"]), None),
            lambda: project.variables.remove(variable),
            lambda: project.variables.append(copy.deepcopy(variable)),
            lambda: project.variables.append(dict(name=f"V{step}", type="float", initial=0.0, writable=False)),
            lambda: links and rnd.choice(list(links.values())).update(address=rnd.choice(["%DB1.DBD4", "mal", "%DB1.DBX0.0"])),
            lambda: links and rnd.choice(list(links.values())).update(connection=rnd.choice(["otra", project.connections[0]["id"]])),
            lambda: project.types[kind].update({f"campo{step}": "int"}),
            lambda: project.connections[0].update(id=rnd.choice(["otra", project.connections[0]["id"]])),
            lambda: project.connections[0].update(protocol=rnd.choice(["opcua", "modbus", project.connections[0]["protocol"]])),
        ])()
        fresh, kept = answer(project.validate), answer(lambda: project.validate(checked))
        assert kept == fresh
        if fresh is None:
            assert checked.tags(project) == project.tags()
        else:
            refused += 1
        if fresh is not None or rnd.random() < .3:
            project.variables, project.types, project.connections = before
    assert 10 < refused < 60


@pytest.fixture
def many():
    project = Project.load(ROOT / "examples/hydro")
    project.variables += [dict(name=f"V{i}", type="float", initial=0.0, writable=False,
                               binding=dict(connection=project.connections[0]["id"], address=f"%DB9.DBD{i * 4}")) for i in range(500)]
    return project


def test_a_change_checks_only_what_changed(many, monkeypatch):
    checked = CheckedVariables()
    many.validate(checked)
    expanded, links = [], []
    original, address = Project.tags_of, variable_links.check_address
    monkeypatch.setattr(Project, "tags_of", lambda self, variable: expanded.append(variable["name"]) or original(self, variable))
    monkeypatch.setattr(checked_variables.variable_links, "check_address", lambda name, *a: links.append(name) or address(name, *a))
    many.variables[-3]["binding"]["address"] = "%DB9.DBD8000"
    many.validate(checked); checked.tags(many)
    assert expanded == ["V497"] and links == ["V497"]
    expanded.clear(); links.clear()
    many.connections[0]["poll_ms"] = 300           # the links depend on the connections; the expansion does not
    many.validate(checked)
    assert not expanded and len(links) >= 500
    many.validate()                                # saving, opening and operating trust nothing
    assert len(expanded) == len(many.variables)


def test_the_list_is_laid_out_once_per_change(many, tmp_path, monkeypatch):
    """Qt asks for every row at each layout: with thousands it is what the user waits for."""
    from PySide6.QtCore import QModelIndex
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from abscada.ui import Window
    from abscada.variable_tree import VariableModel
    asked, original = [], VariableModel.hasChildren
    def has_children(self, parent=QModelIndex()):
        asked.append(1)
        return original(self, parent)
    monkeypatch.setattr(VariableModel, "hasChildren", has_children)
    many.root = tmp_path
    window = Window(many); window.show(); window.navigate("variables"); window.table.select("V100"); QApplication.processEvents()
    try:
        rows = len(many.variables)
        def cost(action):
            asked.clear(); action(); QApplication.processEvents()
            return len(asked) / rows
        assert .9 < cost(lambda: window.create_variable("Otra")) < 1.5
        assert cost(window.undo) < 1.5
        assert cost(lambda: window.change_variable_type("V100", "int")) < 1.5
        assert cost(window.undo) < 1.5
        assert window.table.current_key() == "V100"
        assert window.table.indexWidget(window.table.find("V100").siblingAtColumn(1)).currentText() == "float"
    finally:
        window.dirty = False; window.close()
