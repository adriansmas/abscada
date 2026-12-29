"""What a project may not contain, by domain: every rejection names its document.

The table was checked against the single validator of 0.5.0b5 before splitting it, so that
none of its rejections was lost."""
import copy
from pathlib import Path

import pytest
from abscada.project import Project

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def examples():
    return {name: Project.load(ROOT / "examples" / name) for name in ("demo", "showcase")}


def alarm(**values):
    """An alarm that only has wrong what is given."""
    def change(project):
        project.alarms["categories"].append(dict(id="c", name="C"))
        project.alarms["items"].append({**dict(id="a", message="Alta", tag="Nivel", category="c", condition="high", threshold=1), **values})
    return change


def put(*path, value):
    def change(project):
        owner = project
        for step in path[:-1]:
            owner = getattr(owner, step) if owner is project else owner[step]
        if owner is project:
            setattr(project, path[-1], value)
        else:
            owner[path[-1]] = value
    return change


def add(element, *, screen="main", kind="screens"):
    base = dict(id="nuevo", x=0, y=0, w=10, h=10)
    return lambda project: getattr(project, kind)[screen]["elements"].append(dict(base, **element))


SCREEN = "screens/main.json"
CASES = [
    # names and manifest
    ("manifest", put("manifest", "name", value=""), "necesita un nombre", "p.abscada"),
    ("startup", put("manifest", "startup_screen", value="x"), "Pantalla inicial", "p.abscada"),
    ("languages", put("manifest", "languages", value=[]), "Idiomas de proyecto", "p.abscada"),
    ("display", put("manifest", "display", value={"x": 1}), "monitores", "p.abscada"),
    ("defaults", put("manifest", "screen_defaults", value={"width": 0}), "entre 1 y 10000", "p.abscada"),
    ("folders", put("manifest", "screen_folders", value=["/a/"]), "rutas de carpeta", "p.abscada"),
    ("file name", lambda p: p.screens.__setitem__("CON", copy.deepcopy(p.screens["main"])), "reservado: CON", "screens/"),
    # variables, types and connections
    ("duplicate variable", lambda p: p.variables.append(dict(p.variables[0])), "duplicados", "variables.json"),
    ("dotted variable", put("variables", 0, "name", value="a.b"), "con puntos", "variables.json"),
    ("unknown type", put("variables", 0, "type", value="X"), "Tipo inválido", "variables.json"),
    ("writable", put("variables", 0, "writable", value=1), "Nivel: writable debe ser booleano", "variables.json"),
    ("override", put("variables", 2, "overrides", value={"on": {"initial": 1}}), "solo admite writable", "variables.json"),
    ("orphan override", put("variables", 2, "overrides", value={"no": {}}), "campos inexistentes: no", "variables.json"),
    ("fields", put("variables", 2, "initial", value={}), "los campos no coinciden", "variables.json"),
    ("array", put("variables", 3, "initial", value=[0]), "lista de 2 elementos", "variables.json"),
    ("recursive type", put("types", "M", value={"m": "M"}), "Tipo recursivo", "types.json"),
    ("link version", put("variables", 0, "binding", "version", value=9), "versión de enlace", "variables.json"),
    ("read only area", put("variables", 0, "binding", "address", value={"db": 0}), "DB", "variables.json"),
    ("duplicate connection", lambda p: p.connections.append(dict(p.connections[0])), "duplicadas", "connections.json"),
    ("protocol", put("connections", 0, "protocol", value="x"), "Protocolo desconocido", "connections.json"),
    ("cycle", put("connections", 0, "poll_ms", value=10), "poll_ms", "connections.json"),
    ("port", put("connections", 0, "port", value=0), "fuera de rango", "connections.json"),
    # operations and access
    ("alarm message", alarm(message=" "), "a: falta el mensaje", "alarms.json"),
    ("alarm variable", alarm(tag="No"), "no existe la variable «No»", "alarms.json"),
    ("alarm without variable", alarm(tag=""), "falta la variable", "alarms.json"),
    ("alarm category", alarm(category="x"), "no existe la categoría «x»", "alarms.json"),
    ("alarm without category", alarm(category=""), "falta la categoría", "alarms.json"),
    ("alarm of a bool by value", alarm(tag="Marcha"), "«Marcha» es bool", "alarms.json"),
    ("alarm priority", alarm(priority=0), "a: .*fuera de rango", "alarms.json"),
    ("retention", put("alarms", "retention_days", value=0), "fuera de rango", "alarms.json"),
    ("log", lambda p: p.historian["files"].append(dict(id="f", name="F", interval_ms=1000, variables=["No"])), "no existe la variable «No»", "historian.json"),
    ("log name", lambda p: p.historian["files"].append(dict(id="CON", name="F", interval_ms=1000, variables=[])), "reservado", "historian.json"),
    ("trend", put("trends", "t", value=dict(title="", axes=[], curves=[])), "nombre y título", "trends.json"),
    ("alarm view", put("alarm_views", "v", value=dict(title="V", categories=["x"])), "Visor de alarmas", "alarm_views.json"),
    ("security", put("security", "roles", value=[]), "al menos un rol", "security.json"),
    ("server", put("opcua_server", "port", value=0), "puerto entre", "opcua_server.json"),
    ("script", put("scripts", "a b", value=""), "Nombre o contenido de script", "scripts/a b.py"),
    ("syntax", put("scripts", "s", value="if"), "s, línea 1", "scripts/s.py"),
    ("task", put("automation", "tasks", value=[dict(id="t", script="no")]), "script inexistente", "automation.json"),
    # screens
    ("size", put("screens", "main", "width", value=0), "dimensiones", SCREEN),
    ("grid", put("screens", "main", "grid_size", value=1.5), "cuadrícula", SCREEN),
    ("geometry", add(dict(kind="text", x=True)), "geometría", SCREEN),
    ("no size", add(dict(kind="text", w=0)), "tamaño inválido", SCREEN),
    ("kind", add(dict(kind="x")), "desconocido", SCREEN),
    ("duplicate", lambda p: [add(dict(kind="text"))(p) for _ in range(2)], "duplicado", SCREEN),
    ("align", add(dict(kind="text", text_align="x")), "Formato de texto", SCREEN),
    ("font", add(dict(kind="text", font_size=5)), "font_size", SCREEN),
    ("decimals", add(dict(kind="text", decimals=11)), "decimals", SCREEN),
    ("no variable", add(dict(kind="text", tag="No")), "variable inexistente No", SCREEN),
    ("lamp", add(dict(kind="lamp", tag="Nivel")), "piloto requiere", SCREEN),
    ("bar", add(dict(kind="bar", tag="Marcha")), "barra requiere", SCREEN),
    ("bar range", add(dict(kind="bar", min=5, max=5)), "mayor que el mínimo", SCREEN),
    ("gauge", add(dict(kind="gauge", tag="Marcha")), "indicador requiere", SCREEN),
    ("image", add(dict(kind="image", source="../../x.png")), "dentro del proyecto", SCREEN),
    ("viewer", add(dict(kind="trend", view="no")), "visor inexistente", SCREEN),
    ("input", add(dict(kind="input", tag="Nivel")), "solo lectura: Nivel", SCREEN),
    ("index", add(dict(kind="text", tag="L[Nivel]")), "debe ser una variable entera", SCREEN),
    ("condition", add(dict(kind="text", dynamics={"visible": {"tag": "No", "op": "eq", "value": 1}})), "main / nuevo", SCREEN),
    ("permission", add(dict(kind="button", action="toggle", permission="x")), "main / nuevo", SCREEN),
    ("container", add(dict(kind="screen_container", screen="no")), "contenedor inexistente", "screens/"),
    # buttons
    ("action", add(dict(kind="button", action="x")), "Acción de botón", SCREEN),
    ("toggle", add(dict(kind="button", action="toggle", tag="Consigna")), "requiere una variable bool", SCREEN),
    ("set", add(dict(kind="button", action="set", tag="Consigna")), "valor de escritura", SCREEN),
    ("press", add(dict(kind="button", action="press_release", tag="Consigna", press_value=1)), "al pulsar o soltar", SCREEN),
    ("target", add(dict(kind="button", action="screen", screen="no")), "destino inexistente", SCREEN),
    ("language", add(dict(kind="button", action="set_language", language="xx")), "no declarado", SCREEN),
    ("modal", add(dict(kind="button", action="popup", screen="main", modal=1)), "modal", SCREEN),
    ("step", add(dict(kind="button", action="sequence", actions=[dict(action="toggle", tag="Consigna")])), "acción 1", SCREEN),
    ("variants", add(dict(kind="button", action="toggle", variants=[])), "admite alternativas", SCREEN),
    ("popup", add(dict(kind="button", action="faceplate_popup", template="no")), "emergente inexistente", SCREEN),
    ("variant", add(dict(kind="button", action="faceplate_popup", template="luz", bindings={"on": "Marcha"}, variants=[{}])), "alternativa 1", SCREEN),
    # library objects
    ("object", add(dict(kind="faceplate", template="no")), "librería inexistente", SCREEN),
    ("parameters", add(dict(kind="faceplate", template="luz", bindings={})), "incompletos", SCREEN),
    ("parameter type", add(dict(kind="faceplate", template="luz", bindings={"on": "Nivel"})), "Tipo incorrecto en parámetro on", SCREEN),
    ("parameter kind", put("faceplates", "luz", "parameters", value={"on": "X"}), "Parámetros de objeto", "faceplates/luz.json"),
    ("unknown parameter", add(dict(kind="text", tag="$no"), kind="faceplates", screen="luz"), "inexistente", "faceplates/luz.json"),
    ("object viewer", add(dict(kind="screen_container", screen=""), kind="faceplates", screen="luz"), "no en objetos", "screens/"),
    ("cycle of objects", add(dict(kind="faceplate", template="luz", bindings={"on": "$on"}), kind="faceplates", screen="luz"), "en ciclo", "faceplates/"),
    ("through an object", lambda p: (add(dict(kind="button", action="toggle", tag="$on"), kind="faceplates", screen="luz")(p),
                                     add(dict(kind="faceplate", template="luz", bindings={"on": "Fija"}))(p)), "solo lectura: Fija", SCREEN),
]


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path, dict(schema_version=1, name="P", startup_screen="main"), {"M": {"on": "bool", "v": "float"}},
                [dict(name="Nivel", type="float", initial=0.0, binding=dict(connection="PLC", address={"db": 1, "offset": 0, "encoding": "float32"})),
                 dict(name="Marcha", type="bool", initial=False, writable=True),
                 dict(name="M1", type="M", initial={"on": False, "v": 0.0}), dict(name="L", type="float[2]", initial=[0.0, 0.0]),
                 dict(name="Consigna", type="float", initial=0.0, writable=True), dict(name="Fija", type="bool", initial=False)],
                [dict(id="PLC", protocol="s7", host="127.0.0.1", port=102, rack=0, slot=1, poll_ms=250)],
                {"main": dict(width=100, height=100, elements=[])},
                {"luz": dict(width=10, height=10, parameters={"on": "bool"}, elements=[])}, manifest_file="p.abscada")
    p.validate()
    return p


@pytest.mark.parametrize("change, expected, document", [case[1:] for case in CASES], ids=[case[0] for case in CASES])
def test_rejected(project, change, expected, document):
    change(project)
    with pytest.raises(ValueError, match=expected) as failure:
        project.validate()
    assert failure.value.document == document


@pytest.mark.parametrize("change, expected, document", [case[1:] for case in CASES if case[3] == SCREEN], ids=[c[0] for c in CASES if c[3] == SCREEN])
def test_an_edit_of_one_screen_is_rejected_the_same_way(project, change, expected, document):
    change(project)
    with pytest.raises(ValueError, match=expected) as quick:
        project.validate_screen("main")
    with pytest.raises(ValueError) as full:
        project.validate()
    assert str(quick.value) == str(full.value) and quick.value.document == document


def test_a_screen_check_does_not_look_at_the_others(project):
    project.screens["otra"] = dict(width=0, height=0, elements=[])
    project.validate_screen("main")
    with pytest.raises(ValueError, match="otra: dimensiones"):
        project.validate()


@pytest.mark.parametrize("example", ["demo", "showcase"])
def test_no_document_of_any_shape_gives_an_unexplained_error(examples, example):
    """Any value anywhere is accepted or rejected with a ValueError that names its document."""
    project = examples[example]
    for attribute in ("manifest", "types", "variables", "connections", "screens", "alarms", "historian", "trends", "alarm_views",
                      "automation", "security", "opcua_server"):
        original = getattr(project, attribute)
        steps = list(original.keys() if isinstance(original, dict) else range(len(original)))[:3]
        for step in steps:
            inner = original[step]
            inner = list(inner.keys() if isinstance(inner, dict) else range(len(inner)) if isinstance(inner, list) else ())[:4]
            for key in [None, *inner]:
                for value in (None, 3, "x", [], {}, [None], {"x": None}):
                    changed = copy.deepcopy(original)
                    if key is None:
                        changed[step] = value
                    else:
                        changed[step][key] = value
                    setattr(project, attribute, changed)
                    try:
                        project.validate()
                    except ValueError as exc:
                        assert exc.document, (attribute, step, key, value)
                    finally:
                        setattr(project, attribute, original)


def test_validating_does_not_need_qt():
    import subprocess, sys
    code = ("import sys; from abscada.project import Project; Project.load(sys.argv[1]); "
            "assert not any(name.startswith('PySide6') for name in sys.modules)")
    subprocess.run([sys.executable, "-c", code, str(ROOT / "examples/showcase")], check=True)
