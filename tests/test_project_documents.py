"""What a project folder holds, external changes, damaged files and the links of variables."""
import json
import os
import shutil
from pathlib import Path

import pytest
from abscada import project_documents
from abscada.opcua_server import default_server
from abscada.project import Project
from abscada.values import coerce
from abscada.project_files import safe_stem
from abscada.recording import path as recording_path
from abscada.runtime import Runtime
from abscada.security import default_security
from abscada.validation import filename
from crash_driver import project

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def root(tmp_path):
    project(tmp_path / "p").save()
    return tmp_path / "p"


# -- external changes ----------------------------------------------------------------------------

def test_an_external_change_with_the_same_size_and_time_is_not_overwritten(root):
    p = Project.load(root)
    file = root / "variables.json"
    times = file.stat()
    file.write_bytes(file.read_bytes().replace(b"0.0", b"2.0"))
    os.utime(file, ns=(times.st_atime_ns, times.st_mtime_ns))
    p.manifest["name"] = "Cambio"
    with pytest.raises(ValueError, match=r"fuera de Studio \(variables.json\)"):
        p.save()
    assert Project.load(root).variables[0]["initial"] == 2.0


@pytest.mark.parametrize("change", [lambda root: (root / "screens" / "vieja.json").unlink(),
                                    lambda root: (root / "alarms.json").unlink(),
                                    lambda root: shutil.copy(root / "screens" / "main.json", root / "screens" / "nueva.json"),
                                    lambda root: (root / "security.json").write_text("{}")])
def test_documents_added_or_deleted_outside_are_noticed(root, change):
    p = Project.load(root)
    change(root)
    left = sorted(path.name for path in root.rglob("*") if path.is_file())
    with pytest.raises(ValueError, match="fuera de Studio"):
        p.save()
    assert sorted(path.name for path in root.rglob("*") if path.is_file()) == left


def test_an_external_change_during_the_save_is_noticed(root, monkeypatch):
    from abscada import project_storage
    p = Project.load(root)
    p.manifest["name"] = "Cambio"
    write = project_storage.write_synced

    def slow(path, data):
        write(path, data)
        (root / "variables.json").write_text("[ ]", encoding="utf-8")
    monkeypatch.setattr(project_storage, "write_synced", slow)
    with pytest.raises(ValueError, match="mientras se guardaba"):
        p.save()
    assert (root / "variables.json").read_text(encoding="utf-8") == "[ ]" and not list(root.glob(".abscada*"))


def test_undo_steps_and_drafts_share_what_is_on_disk(root):
    import copy
    p = Project.load(root)
    step = copy.deepcopy(p)
    p.manifest["name"] = "Nueva"
    p.save()
    step.save()         # going back is not an external change
    assert Project.load(root).manifest["name"] == "Planta" and step == Project.load(root)


def test_other_files_of_the_folder_are_never_touched(root):
    others = {"users.json": "{}", "secrets.json": "{}", "notas.json": "x", "runtime/a.json": "x", "screens/leeme.txt": "x"}
    for name, content in others.items():
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text(content)
    p = Project.load(root)
    (root / "notas.json").write_text("y")
    p.manifest["name"] = "Nueva"
    p.save()
    assert {name: (root / name).read_text() for name in others} == dict(others, **{"notas.json": "y"})


def test_each_folder_is_listed_a_fixed_number_of_times(root, monkeypatch):
    p = Project.load(root)
    for number in range(300):
        p.screens[f"s{number}"] = dict(width=10, height=10, elements=[])
    listed, scandir = [], os.scandir
    monkeypatch.setattr(project_documents.os, "scandir", lambda path: (listed.append(str(path)), scandir(path))[1])
    p.save()
    assert sum(path.endswith("screens") for path in listed) < 12


def test_permissions_of_a_document_survive_the_save(root):
    if os.name == "nt":
        pytest.skip("POSIX permissions")
    (root / "variables.json").chmod(0o640)
    p = Project.load(root)
    p.variables[0]["initial"] = 5.0
    p.save()
    assert (root / "variables.json").stat().st_mode & 0o777 == 0o640


# -- damaged files -------------------------------------------------------------------------------

@pytest.mark.parametrize("file, content, expected", [
    ("variables.json", b"", "variables.json: el archivo está vacío"),
    ("variables.json", b"\0" * 40, "variables.json: el archivo está vacío"),
    ("variables.json", b'[{"name": "V", "ty', "variables.json: JSON incompleto o dañado en la línea 1"),
    ("screens/main.json", b'{"width": 1,\n "height" 2}', "screens/main.json: JSON incompleto o dañado en la línea 2"),
    ("variables.json", '[{"name": "Caudalímetro"}]'.encode("latin-1"), "variables.json: no está guardado en UTF-8"),
    ("variables.json", "[]".encode("utf-16"), "variables.json: no está guardado en UTF-8"),
    ("scripts/tarea.py", b"# \xff", "scripts/tarea.py: no está guardado en UTF-8"),
    ("variables.json", b"[" * 200000, "variables.json: contenido no admitido"),
    ("variables.json", b"1" * 5000, "variables.json"),
    ("variables.json", b'[{"name":"V","type":"float","initial":NaN}]', "variables.json: contenido no admitido"),
    ("variables.json", b"{}", "variables.json · variables: se esperaba una lista"),
    ("variables.json", b"[3]", "variables.json · variables 1: se esperaba un objeto"),
    ("variables.json", b"[{}]", "variables.json · .*name"),
    ("variables.json", b'[{"name":"V","type":"float"}]', "variables.json · V: falta «initial»"),
    ("variables.json", b'[{"name":"V","type":["float"],"initial":0}]', "variables.json"),
    ("variables.json", b'[{"name":"V","type":"int","initial":"x"}]', "variables.json · V: Se esperaba un entero"),
    ("variables.json", b'[{"name":"V","type":"int","initial":1,"overrides":3}]', "variables.json · V"),
    ("types.json", b"[]", "types.json · se esperaba un objeto"),
    ("types.json", b'{"T": 5}', "types.json"),
    ("connections.json", b'[{"id": ["x"]}]', "connections.json"),
    ("connections.json", b'[{"protocol": "s7"}]', "connections.json · .*«id»"),
    ("alarms.json", b"{}", "alarms.json · falta «categories»"),
    ("alarms.json", b'{"categories":[],"items":[{"id":"a","tag":["V"]}]}', "alarms.json"),
    ("historian.json", b"[]", "historian.json"),
    ("historian.json", b'{"tags": [1]}', "historian.json"),
    ("trends.json", b'{"t": 1}', "trends.json · t: se esperaba un objeto"),
    ("automation.json", b'{"tasks": 1}', "automation.json"),
    ("libraries.json", b'{"v": 1}', "libraries.json"),
    ("security.json", b"[]", "security.json"),
    ("opcua_server.json", b'{"port": "x"}', "opcua_server.json"),
    ("screens/main.json", b"[]", "screens/main.json · se esperaba un objeto"),
    ("screens/main.json", b'{"width":1,"height":1}', "screens/main.json · falta «elements»"),
    ("screens/main.json", b'{"width":1,"height":1,"elements":[{"id":"a","kind":"text"}]}', "screens/main.json · a: .*«x»"),
    ("scripts/tarea.py", b"print(", "scripts/tarea.py"),
    ("Planta.abscada", b"[]", "Planta.abscada: se esperaba un objeto"),
    ("Planta.abscada", b'{"schema_version": 1, "palette": 3}', "Planta.abscada"),
    ("Planta.abscada", b'{"schema_version": 1, "name": "x", "startup_screen": ["main"]}', "Planta.abscada"),
])
def test_a_damaged_document_is_named_with_its_problem(root, file, content, expected):
    (root / file).write_bytes(content)
    with pytest.raises(ValueError, match=expected):
        Project.load(root)


def test_a_missing_document_is_named(root):
    (root / "variables.json").unlink()
    with pytest.raises(ValueError, match="Falta variables.json"):
        Project.load(root)


def test_a_byte_order_mark_is_accepted_and_not_written_back(root):
    for file in ("variables.json", "Planta.abscada", "scripts/tarea.py"):
        (root / file).write_bytes(b"\xef\xbb\xbf" + (root / file).read_bytes().replace(b"\n", b"\r\n"))
    p = Project.load(root)
    p.save()
    assert p.scripts["tarea"] == "print(1)\n"
    assert not any(b"\r" in (root / f).read_bytes() or b"\xef" in (root / f).read_bytes() for f in ("variables.json", "scripts/tarea.py"))


# -- links of the variables ----------------------------------------------------------------------

PLC = dict(id="PLC", protocol="s7", host="127.0.0.1", port=102, rack=0, slot=1, poll_ms=250)
LINK = {"connection": "PLC", "version": 1, "address": "%DB1.DBD0"}
OTHER = {"connection": "PLC", "version": 1, "address": "%DB1.DBD4"}


def stored(root, variables, **others):
    """Write the documents by hand, as an importer or a text editor would."""
    for name, value in dict(others, variables=variables, connections=[PLC], types={"T": {"a": "float", "b": "float[2]"}}).items():
        (root / f"{name}.json").write_text(json.dumps(value), encoding="utf-8")
    return root


def simple(**keys):
    return dict(name="V", type="float", initial=0.0, **keys)


def struct(**keys):
    return dict(name="S", type="T", initial={"a": 0.0, "b": [0.0, 0.0]}, **keys)


@pytest.mark.parametrize("variable, expected", [
    (simple(binding={}), "V: enlace vacío o incompleto"),
    (simple(binding=""), "V: enlace vacío o incompleto"),
    (simple(binding=[]), "V: enlace vacío o incompleto"),
    (simple(binding={"connection": "PLC"}), "V: enlace vacío o incompleto"),
    (simple(binding={"address": "%DB1.DBD0"}), "V: enlace vacío o incompleto"),
    (simple(binding={"connection": "", "address": "%DB1.DBD0"}), "V: enlace vacío o incompleto"),
    (simple(binding={"connection": "PLC", "address": None}), "V: enlace vacío o incompleto"),
    (simple(binding={"connection": "PLC", "address": {}}), "V: dirección incompleta"),
    (simple(binding={"connection": "OTRO", "address": "%DB1.DBD0"}), "V: conexión inexistente"),
    (simple(binding=LINK, bindings={"V": OTHER}), "V: tiene dos enlaces distintos"),
    (simple(bindings={"V": {}}), "V: enlace vacío o incompleto"),
    (simple(bindings={"W": LINK}), "V: una variable simple se enlaza con «binding»"),
    (simple(bindings=[]), "V: una variable simple se enlaza con «binding»"),
    (simple(bindng=LINK), "V: propiedad desconocida «bindng»"),
    (simple(Binding=LINK), "V: propiedad desconocida «Binding»"),
    (simple(connection="PLC", address="%DB1.DBD0"), "V: propiedad desconocida"),
    (struct(binding=LINK), "S: una variable estructurada se enlaza campo a campo"),
    (struct(binding={}), "S: una variable estructurada se enlaza campo a campo"),
    (struct(bindings={"S.a": {}}), "S.a: enlace vacío o incompleto"),
    (struct(bindings={"S.b[1]": {"connection": "PLC"}}), r"S.b\[1\]: enlace vacío o incompleto"),
    (struct(bindings={"S.c": LINK}), "S: enlaces o ajustes de campos inexistentes"),
    (struct(bindings=[LINK]), "S: «bindings» debe ser un objeto"),
])
def test_a_link_is_whole_or_the_project_does_not_open(root, variable, expected):
    with pytest.raises(ValueError, match="variables.json · " + expected):
        Project.load(stored(root, [variable]))


@pytest.mark.parametrize("protocol, address, kind", [
    ("ads", {}, "float"), ("ads", {"encoding": "REAL"}, "float"), ("opcua", {}, "float"), ("modbus_tcp", {}, "float")])
def test_an_address_without_its_data_does_not_take_the_example_of_the_form(root, protocol, address, kind):
    stored(root, [simple(binding={"connection": "PLC", "address": address})])
    (root / "connections.json").write_text(json.dumps([{"id": "PLC", "protocol": protocol}]), encoding="utf-8")
    with pytest.raises(ValueError, match="V: dirección incompleta, falta"):
        Project.load(root)


def test_an_address_a_protocol_admits_empty_is_a_link(root):
    text = dict(name="V", type="string", initial="", binding={"connection": "PLC", "address": {}})
    stored(root, [text])
    (root / "connections.json").write_text(json.dumps([{"id": "PLC", "protocol": "serial_ascii"}]), encoding="utf-8")
    p = Project.load(root)
    assert Runtime(p).snapshot()["V"].quality == "uncertain"


@pytest.mark.parametrize("variable, link", [
    (simple(bindings={"V": LINK}), LINK), (simple(binding=LINK, bindings={"V": LINK}), LINK),
    (simple(binding=LINK, bindings={}), LINK), (simple(binding=None), None), (simple(bindings={}), None),
    (simple(binding=None, bindings=None), None), (simple(binding=LINK, bindings={"V": None}), LINK)])
def test_links_of_older_projects_with_one_meaning_are_migrated(root, variable, link):
    p = Project.load(stored(root, [variable]))
    assert p.tags()["V"].get("binding") == link and "bindings" not in p.variables[0]
    assert Runtime(p).snapshot()["V"].quality == ("uncertain" if link else "good")
    p.save()
    assert ("binding" in json.loads((root / "variables.json").read_bytes())[0]) == bool(link)
    p.configure_tag("V", 0.0, False, None)      # the auditor's case: it kept the old address
    p.save()
    assert "binding" not in Project.load(root).tags()["V"]


@pytest.mark.parametrize("name", ["V", "S.a", "S.b[1]", "A[2]"])
def test_local_to_linked_and_back(root, name):
    p = Project.load(stored(root, [simple(), struct(), dict(name="A", type="float[3]", initial=[0.0] * 3)]))
    for link, quality in ((LINK, "uncertain"), (None, "good"), (OTHER, "uncertain"), (None, "good")):
        p.configure_tag(name, 1.5, True, link)
        p.save()
        p = Project.load(root)
        assert p.tags()[name].get("binding") == link and Runtime(p).snapshot()[name].quality == quality
        assert sum("binding" in tag for tag in p.tags().values()) == bool(link)
    with pytest.raises(ValueError, match="enlace vacío"):
        p.configure_tag(name, 2.5, True, {})
    assert p.tags()[name]["initial"] == 1.5


# -- names and values ----------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["CON", "con", "nul.txt", "Com1", "LPT9.a.b", "aux .x", "COM¹", "conin$"])
def test_reserved_names_are_the_same_everywhere(root, name):
    with pytest.raises(ValueError):
        filename(name)
    with pytest.raises(ValueError):
        safe_stem(name)
    if name.isascii() and name.isalnum():
        with pytest.raises(ValueError, match="reservado"):
            recording_path(Project.load(root), name)


@pytest.mark.parametrize("name", ["Depuración", "común", "console", "com10", "a.con", "Ñandú 2", "COM"])
def test_ordinary_names_are_accepted(name):
    filename(name)
    assert safe_stem(name) == name


def test_each_domain_keeps_its_own_restrictions(root):
    p = Project.load(root)
    assert safe_stem("a:b") == "a_b"
    with pytest.raises(ValueError):
        filename("a:b")
    for name in ("Depuración", "a.b", "a" * 65, ""):
        with pytest.raises(ValueError, match="solo admite"):
            recording_path(p, name)
    p.screens["MAIN"] = dict(width=1, height=1, elements=[])
    with pytest.raises(ValueError, match="duplicados .*MAIN"):
        p.validate()


def test_coerce_keeps_an_integer_and_refuses_a_boolean():
    assert coerce(7, "int") == 7 and coerce(10 ** 30, "int") == 10 ** 30 and coerce(7.0, "int") == 7 and coerce("8", "int") == 8
    for value in (True, False, 1.5, "x", None, float("nan")):
        with pytest.raises(ValueError):
            coerce(value, "int")


def test_defaults_are_written_as_an_absent_file(root):
    p = Project.load(root)
    p.security["session_timeout_minutes"] = 30
    p.opcua_server["port"] = 4841
    p.save()
    assert (root / "security.json").exists() and (root / "opcua_server.json").exists()
    p.security, p.opcua_server = default_security(), default_server()
    p.save()
    assert not (root / "security.json").exists() and not (root / "opcua_server.json").exists()
    assert Project.load(root) == p
