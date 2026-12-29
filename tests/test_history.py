"""Undo and redo give exactly the states that full copies would give."""
import copy
import json
import random
from pathlib import Path
import pytest
from abscada.history import History, pack
from abscada.project import Project

ROOT = Path(__file__).resolve().parents[1]


def documents(project):
    """Everything saved, with order and exact types."""
    names = [n for n in project.__dataclass_fields__ if n not in ("root", "disk")]
    return json.dumps({n: getattr(project, n) for n in names}, ensure_ascii=False)


def edits(project, rnd):
    """One random edit of any kind, as Studio makes them: in place or replacing collections."""
    number = rnd.randrange(10**9)
    screen = rnd.choice(list(project.screens))
    elements = project.screens[screen]["elements"]
    variables = project.variables
    def rename_key(collection):
        old = rnd.choice(list(collection))
        items = [(k if k != old else f"{k}_{number}", v) for k, v in collection.items()]
        collection.clear(); collection.update(items)
    choices = [
        lambda: project.screens.get(screen, {}).update(width=rnd.choice([1280, 1280.0, 1920])),
        lambda: elements and rnd.choice(elements).update(x=number % 500, dynamics={"visible": {"tag": "a", "n": [1, True, 1.0]}}),
        lambda: elements.append(dict(id=f"e{number}", kind="polyline", x=1, y=2, w=3, h=4, points=[[0, 0], [1, 1]])),
        lambda: elements and elements.pop(rnd.randrange(len(elements))),
        lambda: rnd.shuffle(elements),
        lambda: project.screens.__setitem__(f"s{number}", copy.deepcopy(rnd.choice(list(project.screens.values())))),
        lambda: len(project.screens) > 2 and project.screens.pop(screen, None),
        lambda: setattr(project, "screens", dict(sorted(project.screens.items(), key=lambda _: rnd.random()))),
        lambda: variables.insert(rnd.randrange(len(variables) + 1), dict(name=f"v{number}", type="float", initial=0.0, writable=False)),
        lambda: variables and variables.pop(rnd.randrange(len(variables))),
        lambda: variables and rnd.choice(variables).update(initial=rnd.choice([0, 0.0, False, "", [], {}, None])),
        lambda: variables and rnd.choice(variables).pop("writable", None),
        lambda: len(variables) > 1 and variables.append(variables.pop(0)),
        lambda: [v.update(folder=f"f{number}") for v in variables],
        lambda: setattr(project, "variables", [v for v in variables if rnd.random() > .1]),
        lambda: project.types.__setitem__(f"T{number}", {"a": "float", "b": "int"}),
        lambda: project.types and rename_key(project.types),
        lambda: project.types and (lambda t: (items := list(t.items())[::-1], t.clear(), t.update(items)))(rnd.choice(list(project.types.values()))),
        lambda: project.scripts.__setitem__(rnd.choice(list(project.scripts) or ["s"]), f"print({number})\n# áé"),
        lambda: project.scripts.pop(rnd.choice(list(project.scripts) or ["none"]), None),
        lambda: project.manifest.update(name=f"n{number}", display={"windows": [number]}),
        lambda: project.manifest.pop("display", None),
        lambda: project.historian["files"].append(dict(id=f"h{number}", name="x", interval_ms=1000, variables=["a", "b"])),
        lambda: project.historian["files"] and rnd.choice(project.historian["files"])["variables"].append(f"t{number}"),
        lambda: project.alarms["categories"].append(dict(id=f"c{number}", name={"es": "x"}, color="#fff")),
        lambda: project.alarms.update(items=[]),
        lambda: project.trends.__setitem__(f"g{number}", dict(axes=[], curves=[])),
        lambda: project.trends.clear(),
        lambda: project.connections.append(dict(id=f"p{number}", protocol="s7")),
        lambda: project.security.update(session_timeout_minutes=number),
        lambda: project.opcua_server.update(enabled=not project.opcua_server.get("enabled")),
        lambda: project.automation.setdefault("limits", {}).update(a=None),
        lambda: project.libraries.__setitem__(f"l{number}", {"x": [1]}),
        lambda: project.faceplates.__setitem__(f"o{number}", dict(width=1, height=1, elements=[], parameters={})),
    ]
    for edit in rnd.sample(choices, rnd.randint(1, 3)):
        edit()


@pytest.mark.parametrize("seed", range(8))
def test_random_edits_undo_and_redo_match_full_copies(seed):
    rnd = random.Random(seed)
    project = Project.load(ROOT / "examples" / ("showcase" if seed % 2 else "demo"))
    history = History(project, max_steps=1000)
    past, future = [], []          # the reference: a full copy of every state
    current = copy.deepcopy(project)
    for _ in range(250):
        action = rnd.random()
        if action < .55:
            edits(project, rnd)
            changes = history.changes(project)
            assert bool(changes) == (documents(project) != documents(current))
            if not changes:
                continue
            history.record(changes)
            past.append(current); future.clear()
            current = copy.deepcopy(project)
        elif action < .8 and past:
            future.append(current); current = past.pop()
            assert history.undo(project)
        elif future:
            past.append(current); current = future.pop()
            assert history.redo(project)
        else:
            continue
        assert documents(project) == documents(current)
        assert not history.changes(project)
    while past:
        current = past.pop()
        history.undo(project)
        assert documents(project) == documents(current)


def test_the_history_shares_nothing_with_the_live_project():
    project = Project.load(ROOT / "examples" / "showcase")
    history = History(project)
    first = documents(project)
    project.variables[0]["initial"] = 5.0
    history.record(history.changes(project))
    second = documents(project)
    def damage():
        project.variables[0]["initial"] = "roto"
        project.variables.append("basura")
        for screen in project.screens.values():
            screen["elements"].clear()
        project.manifest.clear()
    for _ in range(3):
        damage(); history.restore(project); assert documents(project) == second
        damage(); history.undo(project); history.restore(project); assert documents(project) == first
        damage(); history.redo(project); history.restore(project); assert documents(project) == second


def test_values_that_compare_equal_are_still_different_states():
    project = Project.load(ROOT / "examples" / "demo")
    project.variables[0]["note"] = 1
    history = History(project)
    for value in (True, 1.0, 1):
        project.variables[0]["note"] = value
        history.record(history.changes(project))
    history.undo(project); assert project.variables[0]["note"] is not True and type(project.variables[0]["note"]) is float
    history.undo(project); assert project.variables[0]["note"] is True
    history.undo(project); assert type(project.variables[0]["note"]) is int


def test_limits_by_number_and_by_memory():
    project = Project.load(ROOT / "examples" / "demo")
    history = History(project, max_steps=10, max_bytes=100_000)
    for i in range(30):
        project.screens["overview"]["width"] = 1000 + i
        history.record(history.changes(project))
    assert len(history.past) == 10 and history.size < 10_000
    for i in range(10):
        project.scripts["grande"] = str(i) * 20_000
        history.record(history.changes(project))
    assert history.size <= 100_000 and 1 < len(history.past) < 10
    project.scripts["grande"] = "x" * 500_000      # one step alone over the budget can still be undone
    history.record(history.changes(project))
    assert len(history.past) == 1
    history.undo(project)
    assert project.scripts["grande"] == "9" * 20_000


def test_a_graphic_edit_costs_bytes_not_a_copy_of_the_project():
    project = Project.load(ROOT / "examples" / "demo")
    project.variables = [dict(name=f"V{i}", type="float", initial=0.0, writable=False) for i in range(10_000)]
    history = History(project)
    for i in range(100):
        project.screens["overview"]["elements"][0]["x"] = i + 0.5
        history.record(history.changes(project))
    assert len(history.past) == 100
    assert history.size < 100 * 1000 < len(pack(project.variables))


def test_which_entries_changed():
    project = Project.load(ROOT / "examples" / "showcase")
    history = History(project)
    name = list(project.screens)[1]
    project.screens[name]["width"] += 1
    changes = history.changes(project)
    assert changes.only_inside("screens", name)
    project.types["Nuevo"] = {"a": "int"}
    changes = history.changes(project)
    assert changes.fields == {"screens", "types"} and changes.entries["types"] is None


def test_returning_to_the_saved_state():
    project = Project.load(ROOT / "examples" / "demo")
    history = History(project)
    project.manifest["name"] = "a"; history.record(history.changes(project))
    assert not history.is_saved
    history.mark_saved(); assert history.is_saved
    history.undo(project); assert not history.is_saved
    history.redo(project); assert history.is_saved
    history.undo(project)
    project.manifest["name"] = "b"; history.record(history.changes(project))
    assert not history.is_saved       # the saved state is no longer reachable


def test_what_the_session_knows_of_the_files_is_not_history(tmp_path):
    """The project carries an object about its files on disk: it is not compared, copied or restored."""
    project = Project(tmp_path, dict(name="a"), {}, [], [], {}, {}, disk=object())
    history, disk = History(project), project.disk
    project.manifest["name"] = "b"
    history.record(history.changes(project))
    project.disk = saved = object()
    assert not history.changes(project)
    history.undo(project)
    assert project.manifest["name"] == "a" and project.disk is saved is not disk


def test_a_change_after_undoing_forgets_what_could_be_redone():
    project = Project.load(ROOT / "examples/hydro")
    history = History(project)
    for name in ("one", "two"):
        project.manifest["name"] = name
        history.record(history.changes(project))
    history.undo(project)
    project.manifest["name"] = "three"
    history.record(history.changes(project))
    assert not history.redo(project) and project.manifest["name"] == "three"
    history.undo(project)
    assert project.manifest["name"] == "one"


def test_a_refused_edit_goes_back_to_the_exact_values():
    project = Project.load(ROOT / "examples/hydro")
    project.variables[0]["initial"] = 1
    history = History(project)
    project.variables[0]["initial"] = True
    history.restore(project)
    assert project.variables[0]["initial"] == 1 and type(project.variables[0]["initial"]) is int
