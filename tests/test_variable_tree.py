"""The variable list: its model stays right while the project changes under it, and is fast."""
import copy
import os
import random

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
from PySide6.QtCore import QAbstractItemModel, QModelIndex
from PySide6.QtTest import QAbstractItemModelTester
from PySide6.QtWidgets import QApplication

from abscada.numbered_rows import NUMBER_ROLE
from abscada.project import Project
from abscada.project_index import ProjectIndex
from abscada.ui import Window
from abscada.variable_tree import FOLDER_ROW, KEY_ROLE, VariableModel

TYPES = {"Motor": {"run": "bool", "temp": "float[3]"}, "Station": {"motor": "Motor", "level": "float"}}


def make(root, variables, types=TYPES):
    project = Project(root, dict(schema_version=1, name="T", startup_screen="main", languages=["es"], default_language="es"),
                      copy.deepcopy(types), [], [], {"main": dict(width=1280, height=720, elements=[])}, {}, manifest_file="t.abscada")
    project.variables = variables
    return project


def variable(name, kind="float", folder=""):
    from abscada.structures import default_value
    value = dict(name=name, type=kind, initial=default_value(TYPES, kind), writable=False)
    return dict(value, folder=folder) if folder else value


class Host(QAbstractItemModel):      # any QObject with a project and its index
    def __init__(self, project):
        super().__init__()
        self.project, self.index = project, ProjectIndex(project)


def dump(model, parent=QModelIndex()):
    """(key, texts of its columns, number, rows below) of everything loaded."""
    rows = []
    for row in range(model.rowCount(parent)):
        index = model.index(row, 0, parent)
        texts = [model.index(row, column, parent).data() for column in range(model.columnCount())]
        rows.append((index.data(KEY_ROLE), texts, index.data(NUMBER_ROLE), dump(model, index)))
    return rows


def load_all(model, parent=QModelIndex()):
    if model.canFetchMore(parent):
        model.fetchMore(parent)
    for row in range(model.rowCount(parent)):
        load_all(model, model.index(row, 0, parent))


@pytest.mark.parametrize("seed", range(4))
def test_after_any_change_the_rows_equal_those_of_a_new_model(tmp_path, seed):
    app = QApplication.instance() or QApplication([])
    random_ = random.Random(seed)
    kinds, folders = ["float", "bool", "Motor", "Station", "Motor[2]"], ["", "A", "A/B", "C"]
    project = make(tmp_path, [variable(f"v{i}", random_.choice(kinds), random_.choice(folders)) for i in range(12)])
    host = Host(project)
    model = VariableModel(host)
    tester = QAbstractItemModelTester(model, QAbstractItemModelTester.FailureReportingMode.Fatal)
    tester.setUseFetchMore(False)      # it would load fields in the middle of an insertion
    model.sync("")
    query = ""
    for step in range(40):
        variables = project.variables
        action = random_.choice(["add", "remove", "move", "folder", "type", "filter", "open"])
        if action == "add":
            variables.insert(random_.randint(0, len(variables)), variable(f"n{step}", random_.choice(kinds), random_.choice(folders)))
        elif action == "remove" and variables:
            variables.pop(random_.randrange(len(variables)))
        elif action == "move" and variables:
            variables.insert(random_.randrange(len(variables)), variables.pop(random_.randrange(len(variables))))
        elif action in {"folder", "type"} and variables:
            index = random_.randrange(len(variables)); old = variables[index]
            variables[index] = variable(old["name"], *((old["type"], random_.choice(folders)) if action == "folder"
                                                       else (random_.choice(kinds), old.get("folder", ""))))
        elif action == "filter":
            query = random_.choice(["", "v1", "temp", "Motor", "no existe"])
        elif action == "open":
            load_all(model)
        host.index.invalidate()
        model.sync(query)
        load_all(model)
        fresh = VariableModel(host); fresh.sync(query); load_all(fresh)
        assert dump(model) == dump(fresh)
        app.processEvents()
    assert tester is not None


@pytest.fixture
def studio(tmp_path):
    app = QApplication.instance() or QApplication([])
    project = make(tmp_path / "p", [variable("Suelta"), variable("M1", "Motor"), variable("M2", "Motor", "Planta"), variable("S", "Station")])
    project.save()
    window = Window(project)
    window.show(); window.navigate("variables"); app.processEvents()
    yield window
    window.dirty = False; window.close(); app.processEvents()


def test_open_rows_selection_and_folders_survive_changes_and_the_filter(studio):
    table = studio.table
    assert table.isExpanded(table.find(FOLDER_ROW + "Planta"))        # a new folder starts open
    table.expand(table.find("S")); table.expand(table.find("S.motor"))
    table.select("S.motor.run")
    studio.mutate(lambda: studio.project.variables.insert(0, variable("Primera")))
    assert table.current_key() == "S.motor.run"
    assert table.isExpanded(table.find("S")) and table.isExpanded(table.find("S.motor"))
    table.collapse(table.find(FOLDER_ROW + "Planta"))
    studio.filter.setText("M2.run")
    assert table.rows() == [FOLDER_ROW + "Planta"] and table.isExpanded(table.find("M2"))
    studio.filter.clear()
    assert not table.isExpanded(table.find(FOLDER_ROW + "Planta")) and not table.isExpanded(table.find("M1"))
    assert table.isExpanded(table.find("S.motor"))


def test_a_change_touches_only_its_rows(studio):
    model, events = studio.table.model(), []
    model.modelReset.connect(lambda: events.append("reset"))
    model.rowsInserted.connect(lambda parent, first, last: events.append(last - first + 1))
    studio.mutate(lambda: studio.project.variables.insert(1, variable("Nueva")))
    assert "reset" not in events and sum(events) <= 3      # the row and the one for typing


def test_a_long_list_does_not_expand_every_structure(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    project = make(tmp_path / "big", [variable(f"m{i}", "Station") for i in range(3000)])
    host = Host(project); model = VariableModel(host)
    model.sync("")
    assert len(model.nodes) == 3001
    model.find("m5.motor.temp[1]")
    assert len(model.nodes) < 3015
    assert app


def test_the_index_is_that_of_the_current_state_through_every_kind_of_change(studio):
    """Tags are expanded once per state: never stale after a change, a refusal, undo or redo."""
    project, index = studio.project, studio.index

    def right():
        assert dict(index.tags()) == project.tags()
        assert index.kinds() == {v["name"]: v["type"] for v in project.variables}

    right(); tags = index.tags()
    studio.add_element("text")
    assert index.tags() is tags                             # drawing does not expand the variables
    assert studio.mutate(lambda: project.variables[0].update(initial=7.5)); right()
    assert studio.mutate(lambda: project.variables.append(variable("Otra", "Motor"))); right()

    studio.change(lambda: project.variables[-1].update(name="Otra2")); right()
    first = next(iter(index.tags()))
    file = project.historian["files"]
    studio.change(lambda: file.append(dict(id="f", name="F", interval_ms=1000, variables=[]))); index.recordings()
    studio.change(lambda: file[-1]["variables"].append(first))
    assert index.recordings()[first] == "f"

    def refused():
        project.variables[0]["name"] = "Mala"; index.tags()
        project.variables.append(variable("Mala"))
    studio.error = lambda exc: None
    assert not studio.mutate(refused); right()
    studio.undo(); right(); studio.undo(); right(); studio.redo(); right()
