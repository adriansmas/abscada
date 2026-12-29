"""Defects found by the second independent review."""
import shutil
import time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from abscada import serial_link
from abscada.project import Project
from abscada.protocol_definition import DeviceError, NotYet
from abscada.security import UserStore, check_password_policy, default_security, users_path
from abscada.tag_store import Sample

EXAMPLES = Path(__file__).parents[1] / "examples"


@pytest.fixture
def app():
    yield QApplication.instance() or QApplication([])


def copied(tmp_path, example):
    shutil.copytree(EXAMPLES / example, tmp_path / example, ignore=shutil.ignore_patterns("runtime", ".git"))
    return Project.load(tmp_path / example)


def test_language_and_screen_changed_at_once_draw_the_new_screen(app, tmp_path):
    from abscada.runtime_window import RuntimeWindow
    project = copied(tmp_path, "beckhoff")
    project.opcua_server["enabled"] = False
    project.manifest["languages"] = ["es", "en"]
    project.screens["b"] = dict(width=800, height=600, elements=[dict(id="t", kind="text", x=1, y=1, w=90, h=30, text="B")])
    window = RuntimeWindow(project)
    window.show()
    try:
        for code in ("en", "es", "en"):
            window.select_screen("banco"); app.processEvents()
            window.select_screen("banco")
            window.runtime.set_language(code)
            window.select_screen("b")
            assert [item.element["id"] for item in window.scene.items() if hasattr(item, "element")] == ["t"]
            app.processEvents()
    finally:
        window.close()


@pytest.mark.parametrize("example", ["hydro", "brewery", "beckhoff", "showcase"])
def test_studio_opens_every_document_with_all_its_layers(app, tmp_path, example):
    from abscada.ui import Window
    window = Window(copied(tmp_path, example))
    try:
        for kind in ("screens", "faceplates"):
            for name in list(getattr(window.project, kind)):
                window.open_document(kind, name)
                assert window.layers.count() == len(window.document()["elements"]), name
    finally:
        window.dirty = False; window.close()


def test_the_name_of_an_element_keeps_its_other_languages(app, tmp_path, monkeypatch):
    from abscada import drawing_actions
    from abscada.ui import Window
    window = Window(copied(tmp_path, "brewery"))
    try:
        window.open_document("screens", "01_cabecera")
        item = next(item for item in window.scene.items() if isinstance(getattr(item, "element", {}).get("description"), dict))
        identifier, other = item.element["id"], item.element["description"]["en"]
        window.scene.clearSelection(); item.setSelected(True)
        monkeypatch.setattr(drawing_actions.QInputDialog, "getText", lambda *a, **k: ("Nuevo", True))
        window.describe_element()
        element = next(e for e in window.document()["elements"] if e["id"] == identifier)
        assert element["description"] == {"es": "Nuevo", "en": other}
    finally:
        window.dirty = False; window.close()


def test_silent_devices_take_half_of_the_line_at_most(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(serial_link.time, "monotonic", lambda: now[0])
    rests, live, dead = serial_link.Rests(), range(10), range(100, 120)
    dead = list(dead)
    read, worst, tried = dict.fromkeys(live, now[0]), 0, {key: [] for key in dead}

    def cycle():
        nonlocal worst
        for key in [*live, *dead]:
            try:
                rests.check(key)
            except DeviceError:
                continue
            if key in dead:
                now[0] += 2
                tried[key].append(now[0])
                rests.silent(key, DeviceError("no"))
            else:
                now[0] += 0.05
                worst = max(worst, now[0] - read[key])
                read[key] = now[0]
                rests.answered(key)
        now[0] += 0.1
    while now[0] < 1600:
        cycle()
    assert worst < 4                                  # they are never old (5 s)
    assert all(len(times) >= 3 for times in tried.values())      # and nobody is forgotten
    now[0] += 200
    for _ in range(40):                                # one that is back: it has its turn, and then always
        try:
            rests.check(105)
            break
        except DeviceError:
            dead = [key for key in dead if key != 105]
            cycle()
    rests.answered(105)
    rests.check(105)


def test_a_line_where_nobody_answers_yet_tries_them_all(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(serial_link.time, "monotonic", lambda: now[0])
    rests = serial_link.Rests()
    for key in range(3):
        rests.check(key); now[0] += 2; rests.silent(key, DeviceError("no"))
    rests.check("live"); rests.answered("live")
    with pytest.raises(NotYet):
        rests.check("new")


def test_a_live_trend_follows_the_clock_back():
    from abscada.trend_viewer import LiveRows
    rows = LiveRows()
    for at, value in ((1000, 10), (1100, 11), (1300, 12)):
        rows.add("V", Sample(value, "good", at), False)
    rows.not_after(1050)                               # nothing new has come, and it is drawn all the same
    assert [(row["recorded_at"], row["numeric"]) for row in rows.between(0, 1050)] == [(1000, 10), (1050, 12)]
    rows.add("V", Sample(33, "good", 1051), False)
    assert rows.between(0, 1060)[-1]["numeric"] == 33
    rows.add("V", Sample(34, "good", 1050.5), False)      # two threads, or the clock being adjusted
    assert rows.rows[-1]["recorded_at"] == 1051 and rows.rows[-1]["numeric"] == 34


def test_accounts_are_created_all_or_none(tmp_path):
    policy, store = default_security(), UserStore(users_path(tmp_path))
    role = policy["roles"][0]["id"]
    good = dict(name="ana", password="larga-y-distinta-7", roles=[role])
    with pytest.raises(ValueError):
        store.create_all([good, dict(good, name="ANA")], policy)
    assert store.users() == []
    store.create_all([good, dict(good, name="eva")], policy)
    assert [user["name"] for user in store.users()] == ["ana", "eva"]


@pytest.mark.parametrize("password", ["admin12345", "1234567890", "9876543210", "password12", "¡Contraseña2026!", "marta123456"])
def test_obvious_passwords_are_refused(password):
    with pytest.raises(ValueError):
        check_password_policy("marta", password, dict(password_min_length=8))
    check_password_policy("marta", "turbina-azul-52", dict(password_min_length=8))


def test_exports_have_no_formulas(tmp_path):
    from abscada.viewer_tools import write_csv
    target = tmp_path / "a.csv"
    write_csv(target, [dict(a='=HYPERLINK("x")', b=-5.5, c="-3,2", d=None)], ["a", "b", "c", "d"])
    assert target.read_text(encoding="utf-8-sig").splitlines()[1] == '"\'=HYPERLINK(""x"")",-5.5,"-3,2",'


def test_translations_with_the_look_of_a_formula_go_and_come_back(tmp_path):
    from abscada import project_languages
    project = copied(tmp_path, "brewery")
    entry = next(iter(project_languages.entries(project)))
    entry.owner[entry.key] = {"es": "=1+1", "en": "- one"}
    text = project_languages.export_csv(project)
    assert "'=1+1" in text
    project_languages.import_csv(project, text)
    entry = next(e for e in project_languages.entries(project) if e.path == entry.path)
    assert entry.value["es"] == "=1+1" and entry.value["en"] == "- one"


def test_the_opcua_server_dialog_opens_with_what_is_written(app, tmp_path, monkeypatch):
    from abscada import security_editor
    from abscada.ui import Window
    project = copied(tmp_path, "beckhoff")
    project.opcua_server = dict(enabled=True)
    shown = []
    monkeypatch.setattr(security_editor.EditorDialog, "exec", lambda dialog: shown.append(dialog) or 0)
    window = Window(project)
    try:
        security_editor.edit_opcua_server(window)
        assert shown
    finally:
        window.dirty = False; window.close()


def test_a_failed_save_after_the_accounts_is_told(app, tmp_path, monkeypatch):
    from abscada import start_dialog
    told, saves = [], []
    save = Project.save
    monkeypatch.setattr(start_dialog, "documents_root", lambda: tmp_path)
    monkeypatch.setattr(start_dialog.QFileDialog, "getSaveFileName", lambda *a: (str(tmp_path / "Planta.abscada"), ""))
    monkeypatch.setattr(start_dialog.QInputDialog, "getText", lambda *a, **k: ("Planta", True))
    monkeypatch.setattr(start_dialog, "ask_first_users", lambda *a: True)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: told.append(a[2]))

    def failing(project, *args, **kwargs):
        saves.append(1)
        if len(saves) == 2:
            raise OSError("disco lleno")
        return save(project, *args, **kwargs)
    monkeypatch.setattr(Project, "save", failing)
    path = start_dialog.ask_new_project(None)
    assert "disco lleno" in told[0] and not Project.load(Path(path).parent).security["enabled"]
