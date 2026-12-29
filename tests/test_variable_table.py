"""The table of variables: reading what people paste, exact round trip and addresses. No Qt."""
import copy
import random
import time
from pathlib import Path

import pytest

from abscada import connectors, table_text, variable_table
from abscada.project import Project
from abscada.protocol_definition import AddressNotation, Extent, Field, ProtocolDefinition
from abscada.variable_table import ERROR, NEW, SAME, SKIPPED, UPDATE, WARNING, Importer, export, number_addresses, table_of

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
CONNECTIONS = {
    "s7": dict(id="plc", protocol="s7", host="127.0.0.1"),
    "modbus_tcp": dict(id="meter", protocol="modbus_tcp", host="127.0.0.1"),
    "modbus_rtu": dict(id="bus", protocol="modbus_rtu", transport="tcp", host="127.0.0.1", tcp_port=4001),
    "ads": dict(id="cx", protocol="ads", host="127.0.0.1"),
    "opcua": dict(id="server", protocol="opcua", endpoint="opc.tcp://127.0.0.1:4840"),
    "serial_ascii": dict(id="scale", protocol="serial_ascii", transport="tcp", host="127.0.0.1", tcp_port=4002),
}


@pytest.fixture
def project():
    result = Project.load(EXAMPLES / "demo")
    result.connections = copy.deepcopy(list(CONNECTIONS.values()))
    result.variables, result.types, result.screens = [], {}, {"main": dict(width=800, height=600, elements=[])}
    result.alarms = dict(categories=[], items=[], retention_days=365)
    result.historian = dict(files=[dict(id="fast", name="Rápido", interval_ms=500, variables=[]),
                                   dict(id="slow", name="Lento", interval_ms=5000, variables=[])], retention_days=90)
    result.trends, result.alarm_views, result.faceplates = {}, {}, {}
    result.manifest["startup_screen"] = "main"
    result.validate()
    return result


def paste(project, text, **options):
    rows, _ = table_text.read(text, recognised=lambda cell: variable_table.fold(cell) in variable_table.titles())
    table = table_of(rows, project.connections)
    return table, Importer(project).plan(table, **options)


def issues(plan, row, level=ERROR):
    return [(issue.column, issue.text) for issue in plan.rows[row].issues if issue.level == level]


def canonical(project):
    """What a project means: every leaf, complete, and who records it."""
    reader = variable_table.Reader(project)
    recorded = {file["id"]: sorted(file["variables"]) for file in project.historian["files"]}
    return [(path, reader.state(path)) for path in reader.rows()], recorded


# --- text ---------------------------------------------------------------------------------------------

NASTY = ["", " ", "a", "=1+1", "+34600", "-5", "-5,5", "-x", "@cmd", "'=x", "'a", "''-5", "'-5", '"', '""', '"DB"."V"', 'ns=3;s="DB".V',
         "a\tb", "a;b", "a,b", "a|b", "x\ny", "x\r\ny", "\tx", "\rx", " margin ", "ñ €"]


@pytest.mark.parametrize("separator", table_text.SEPARATORS)
def test_any_text_goes_out_and_comes_back(separator):
    generator = random.Random(4)
    for width in (2, 3, 7):
        rows = [tuple(generator.choice(NASTY) for _ in range(width)) for _ in range(200)]
        assert table_text.read(table_text.write(rows, separator), separator)[0] == rows


def test_no_cell_is_a_formula_for_the_spreadsheet():
    for text in NASTY:
        written = table_text.protect(text)
        assert not written.startswith(("=", "+", "@", "\t", "\r")) and (not written.startswith("-") or written in ("-5", "-5,5"))


def test_a_quote_inside_a_pasted_cell_is_an_ordinary_character():
    # Spreadsheets copy these cells without quoting them.
    rows, separator = table_text.read('Nombre\tNodeId\r\nA\tns=3;s="DB".V\r\nB\t"DB"."V"\r\n')
    assert separator == "\t" and rows[1:] == [("A", 'ns=3;s="DB".V'), ("B", '"DB"."V"')]


@pytest.mark.parametrize("text, separator, decimal", [
    ("Nombre\tValor inicial\nA\t1,5\n", "\t", ","), ("Nombre;Valor inicial\nA;1,5\nB;2,5\n", ";", ","),
    ("Name,Initial value\nA,1.5\n", ",", "."), ("name|value\nA|3\n", "|", ".")])
def test_separator_and_decimal_mark_are_found_out(text, separator, decimal):
    rows, found = table_text.read(text, recognised=lambda cell: variable_table.fold(cell) in variable_table.titles())
    assert found == separator and variable_table.detect_decimal(table_of(rows)) == decimal


def test_files_of_spreadsheets_are_decoded():
    for encoding in ("utf-8-sig", "utf-8", "utf-16", "cp1252"):
        assert table_text.decode("Descripción".encode(encoding)) == "Descripción"


# --- reading a table --------------------------------------------------------------------------------

TABLE = """Nombre\tTipo\tValor inicial\tPLC\tDirección\tÁrea\tCodificación\tOrden\tEscritura\tRegistro\tDescripción
Nivel\tfloat\t1,5\tmeter\t0\tholding_registers\tfloat32\tCDAB\tno\tRápido\tNivel del depósito
Marcha\tbool\tverdadero\tmeter\t7\tcoils\t\t\tsí\t\t
Contador\tDINT\t\tmeter\t10\tinput_registers\t\tDCBA\t\tslow\t
Local\ttexto\thola\t\t\t\t\t\tx\t\t
"""


def test_a_pasted_table_becomes_variables(project):
    table, plan = paste(project, TABLE)
    assert [row.status for row in plan.rows] == [NEW] * 4 and not plan.errors
    plan.apply(project); project.validate()
    tags = project.tags()
    assert tags["Nivel"]["initial"] == 1.5 and tags["Nivel"]["binding"] == dict(connection="meter", version=1, address=dict(
        area="holding_registers", offset=0, encoding="float32", byte_order="big", word_order="little"))
    assert tags["Nivel"]["description"] == "Nivel del depósito" and not tags["Nivel"]["writable"]
    assert tags["Marcha"]["initial"] is True and tags["Marcha"]["writable"] and tags["Marcha"]["binding"]["address"]["area"] == "coils"
    assert tags["Contador"]["type"] == "int"
    assert tags["Contador"]["binding"]["address"] == dict(area="input_registers", offset=10, encoding="int32", byte_order="little", word_order="little")
    assert tags["Local"]["initial"] == "hola" and tags["Local"]["writable"] and "binding" not in tags["Local"]
    assert [file["variables"] for file in project.historian["files"]] == [["Nivel"], ["Contador"]]


def test_titles_in_english_and_unknown_columns(project):
    table, plan = paste(project, "Name;Foo;Data type;Initial value;Connection;Address\nLevel;x;REAL;2.5;plc;%DB3.DBD8\n")
    assert table.columns == ["name", "", "type", "initial", "connection", "address"]
    plan.apply(project)
    assert project.tags()["Level"]["binding"]["address"] == dict(db=3, offset=8, encoding="float32")


def test_a_table_without_titles_is_guessed_only_where_it_is_sure(project):
    table, _ = paste(project, "A\tint\tmeter\t4\nB\tbool\tmeter\t5\n")
    assert table.columns == ["name", "type", "connection", ""] and len(table.rows) == 2
    table.assign(3, "address")
    assert Importer(project).plan(table).rows[0].state.address is not None


@pytest.mark.parametrize("line, column, words", [
    ("a.b[\tfloat\t\t\t", "name", "nombre válido"), ("\tfloat\t\t\t", "name", "Falta el nombre"), ("A\tfoo\t\t\t", "type", "desconocido"),
    ("A\t\t\t\t", "type", "Falta el tipo"), ("A\tfloat\tx\t\t", "initial", "no es un número"), ("A\tint\t1,5\t\t", "initial", "entero"),
    ("A\tfloat\t\tnada\t", "connection", "No existe la conexión"), ("A\tfloat\t\tplc\t", "address", "Falta la dirección"),
    ("A\tfloat\t\t\t%DB1.DBD0", "connection", "falta la conexión"), ("A\tfloat\t\tplc\t%DB1.DBQ0", "address", "inválida"),
    ("A\tfloat\t\tplc\t%DB1.DBW0", "address", "incompatible"), ("A\tstring\t\tplc\t%DB1.DBW0", "connection", "no soportado"),
    ("A\tint\t\tmeter\t70000", "address", "fuera de rango"), ("A\tint\t\tmeter\t4x1", "address", "entero"),
    ("B.x\tfloat\t\t\t", "name", "añade antes una fila")])
def test_each_error_is_on_its_cell(project, line, column, words):
    _, plan = paste(project, "Nombre\tTipo\tValor inicial\tConexión\tDirección\n" + line + "\n")
    found = issues(plan, 0)
    assert len(found) == 1 and found[0][0] == column and words in found[0][1], found
    with pytest.raises(ValueError, match="1 filas"):
        plan.apply(project)
    assert project.variables == []


def test_thousands_separators_are_refused_not_guessed(project):
    _, plan = paste(project, "Nombre;Tipo;Valor inicial\nA;float;1,5\nB;float;1.234\nC;float;1.234,5\n")
    assert not issues(plan, 0) and "miles" in issues(plan, 1)[0][1] and "miles" in issues(plan, 2)[0][1]


def test_repeated_names_are_marked_in_both_rows(project):
    _, plan = paste(project, "Nombre\tTipo\nA\tint\nB\tint\nA\tbool\n")
    assert "fila 3" in issues(plan, 0)[0][1] and "fila 1" in issues(plan, 2)[0][1] and not plan.rows[1].issues


def test_read_only_area_blames_the_writable_cell(project):
    _, plan = paste(project, "Nombre\tTipo\tConexión\tDirección\tÁrea\tCodificación\tEscritura\nA\tint\tmeter\t0\tinput_registers\tint16\tsí\n")
    assert issues(plan, 0) == [("writable", "El área Modbus seleccionada solo permite lectura")]


def test_what_is_assumed_is_said(project):
    _, plan = paste(project, "Nombre\tTipo\tConexión\tDirección\tCodificación\nA\tint\tmeter\t0\t\nB\tint\tmeter\t1\tint16\n")
    assert issues(plan, 0, WARNING) == [("link.encoding", "Sin indicar: se usa uint16")] and not issues(plan, 1, WARNING)
    assert any("Área" in notice and "holding_registers" in notice and "2 filas" in notice for notice in plan.notices)
    assert plan.rows[0].shown["link.encoding"] == "uint16"


def test_overlaps_in_the_table_and_with_the_project(project):
    project.variables = [dict(name="Old", type="float", initial=0.0, writable=False, binding=dict(connection="meter", version=1, address=dict(
        area="holding_registers", offset=20, encoding="float32")))]
    _, plan = paste(project, "Nombre\tTipo\tConexión\tDirección\tCodificación\n" + "".join(f"{n}\tint\tmeter\t{o}\t{e}\n" for n, o, e in (
        ("A", 0, "int32"), ("B", 1, "int16"), ("C", 2, "int16"), ("D", 21, "int16"))))
    assert [[text for column, text in issues(plan, i, WARNING) if column == "address"] for i in range(4)] == [
        ["Comparte dirección con «B»"], ["Comparte dirección con «A»"], [], ["Comparte dirección con «Old»"]]
    assert not plan.errors


def test_bits_of_one_byte_do_not_overlap(project):
    _, plan = paste(project, "Nombre\tTipo\tConexión\tDirección\nA\tbool\tplc\t%DB1.DBX0.0\nB\tbool\tplc\t%DB1.DBX0.1\nC\tint\tplc\t%DB1.DBB0\n")
    assert plan.rows[2].issues[0].text.startswith("Comparte") and "«C»" in plan.rows[1].issues[0].text


# --- existing variables -------------------------------------------------------------------------------

def test_update_shows_the_differences_and_touches_nothing_else(project):
    _, plan = paste(project, TABLE); plan.apply(project)
    before = copy.deepcopy(project.variables)
    table, plan = paste(project, "Nombre\tValor inicial\tDirección\nNivel\t2\t0\nMarcha\ttrue\t8\nNuevo\t\t\n")
    assert [row.status for row in plan.rows[:2]] == [UPDATE, UPDATE]
    assert plan.rows[0].changes == {"initial": ("1.5", "2.0")} and plan.rows[1].changes == {"address": ("7", "8")}
    table.rows.pop()
    Importer(project).plan(table).apply(project)
    before[0]["initial"] = 2.0
    before[1]["binding"]["address"]["offset"] = 8
    assert project.variables == before


def test_only_adding_leaves_the_existing_ones(project):
    _, plan = paste(project, TABLE); plan.apply(project)
    before = copy.deepcopy(project.variables)
    _, plan = paste(project, "Nombre\tTipo\nNivel\tint\nOtra\tint\n", update=False)
    assert [row.status for row in plan.rows] == [SKIPPED, NEW]
    plan.apply(project)
    assert project.variables[:-1] == before and project.variables[-1]["name"] == "Otra"


def test_changing_the_type_starts_again_and_warns(project):
    _, plan = paste(project, TABLE); plan.apply(project)
    _, plan = paste(project, "Nombre\tTipo\nNivel\tint\n")
    assert plan.rows[0].changes["connection"] == ("meter", "") and issues(plan, 0, WARNING) == [("type", "Cambia de tipo: era float")]
    plan.apply(project); project.validate()
    assert project.variables[0] == dict(name="Nivel", type="int", initial=0, writable=False, description="Nivel del depósito")


def test_structures_arrays_and_folders(project):
    project.types = dict(Motor=dict(run="bool", temps="float[2]"))
    _, plan = paste(project, """Nombre\tTipo\tCarpeta\tValor inicial\tConexión\tDirección\tEscritura\tCodificación
M\tMotor[2]\tPlanta/Bombas\t\t\t\tsí\t
M[0].run\tbool\t\ttrue\tplc\t%DB1.DBX0.0\t\t
M[1].temps[01]\t\t\t4\tplc\t%DB1.DBD4\tno\t
""")
    assert not plan.errors, [row.issues for row in plan.rows]
    plan.apply(project); project.validate()
    assert project.variables == [dict(name="M", type="Motor[2]", folder="Planta/Bombas", writable=True, overrides={"[1].temps[1]": {"writable": False}},
        initial=[dict(run=True, temps=[0.0, 0.0]), dict(run=False, temps=[0.0, 4.0])], bindings={
            "M[0].run": dict(connection="plc", version=1, address=dict(db=1, offset=0, encoding="bool", bit=0)),
            "M[1].temps[1]": dict(connection="plc", version=1, address=dict(db=1, offset=4, encoding="float32"))})]
    assert project.manifest["variable_folders"][-1] == "Planta/Bombas"
    _, plan = paste(project, "Nombre\tTipo\nM.x\tint\nM[0].temps\t\nM[0].run\tint\n")
    assert "no tiene el campo" in issues(plan, 0)[0][1] and "campo simple" in issues(plan, 1)[0][1] and "es bool" in issues(plan, 2)[0][1]


# --- round trip ----------------------------------------------------------------------------------------

def round_trip(project, separator="\t", decimal="."):
    """Over the same project nothing changes; over an empty one everything is back."""
    written = export(project, decimal)
    text = table_text.write([written.titles, *written.rows], separator)
    rows, _ = table_text.read(text, recognised=lambda cell: variable_table.fold(cell) in variable_table.titles())
    table = table_of(rows, project.connections)
    assert table.columns == written.columns and table.rows == written.rows
    before = copy.deepcopy((project.variables, project.historian, project.manifest))
    plan = Importer(project).plan(table)
    assert {row.status for row in plan.rows} <= {SAME}, next((row for row in plan.rows if row.status != SAME or row.failed), None)
    plan.apply(project)
    assert repr((project.variables, project.historian, project.manifest)) == repr(before)
    empty = copy.deepcopy(project)
    empty.variables = []
    for file in empty.historian["files"]:
        file["variables"] = []
    plan = Importer(empty).plan(table)
    assert not plan.errors, next(row for row in plan.rows if row.failed)
    plan.apply(empty)
    assert canonical(empty) == canonical(project)
    assert export(empty, decimal).rows == written.rows
    return table


@pytest.mark.parametrize("separator, decimal", [("\t", "."), (";", ","), (",", ".")])
@pytest.mark.parametrize("name", ["beckhoff", "brewery", "demo", "hydro", "showcase"])
def test_examples_go_out_and_come_back(name, separator, decimal):
    assert round_trip(Project.load(EXAMPLES / name), separator, decimal).rows


def options_of(spec, kind):
    """Valid links of a protocol: every option of every choice."""
    if not spec.supports_type(kind):
        return
    fields = spec.fields_for(kind)
    texts = {"symbol": "0x4020:12", "node": 'ns=3;s="DB".V', "command": " \\x05W;\t"}
    base = {f.key: f.options(kind)[0][0] if f.choices else texts.get(f.key, f.default) for f in fields}
    for f in fields:
        for value, _ in f.options(kind) or [(base[f.key], "")]:
            try:
                yield spec.validate_binding({**base, f.key: value}, kind, False)
            except ValueError:
                pass


@pytest.mark.parametrize("protocol", CONNECTIONS)
def test_every_protocol_goes_out_and_comes_back(project, protocol):
    assert set(CONNECTIONS) == set(connectors.REGISTRY)
    spec, identifier = connectors.definition(protocol), CONNECTIONS[protocol]["id"]
    initial = {"bool": True, "int": -(2 ** 62) - 1, "float": 0.1 + 0.2, "string": "=1+1\n\"x\"; -5 'a"}
    for kind in initial:
        for number, address in enumerate(options_of(spec, kind)):
            project.variables.append(dict(name=f"-{kind} «{number}»", type=kind, initial=initial[kind], writable=False,
                                          description="@x, y", binding=dict(connection=identifier, version=1, address=address)))
    assert project.variables
    project.historian["files"][0]["variables"] = [project.variables[0]["name"]]
    project.validate()
    round_trip(project); round_trip(project, ";", ","); round_trip(project, ",", ".")


# --- numbering ------------------------------------------------------------------------------------------

def numbered(project, lines):
    table, plan = paste(project, "Nombre\tTipo\tConexión\tDirección\tCodificación\n" + "\n".join(lines) + "\n")
    changes = number_addresses(table, plan, list(range(len(table.rows))))
    table.set({(row, table.place(column)): text for (row, column), text in changes.items()})
    plan = Importer(project).plan(table)
    assert not plan.errors, [row.issues for row in plan.rows]
    assert not any("Comparte" in issue.text for row in plan.rows for issue in row.issues)
    at = table.columns.index("address")
    return [row[at] for row in table.rows]


def test_addresses_follow_the_width_of_each_datum(project):
    assert numbered(project, ["A\tfloat\tmeter\t100\tfloat32", "B\tint\t\t\tint16", "C\tfloat\t\t\tfloat64", "D\tfloat\t\t\t", "E\tint\t\t\t"]) == \
        ["100", "102", "103", "107", "111"]
    # As TIA lays a DB out: bits together, words on an even byte.
    assert numbered(project, ["A\tbool\tplc\t%DB5.DBX2.6\t", "B\tbool\t\t\t", "C\tbool\t\t\t", "D\tint\t\t\tINT", "E\tint\t\t\tBYTE", "F\tfloat\t\t\t", "G\tDINT\t\t\t"]) == \
        ["%DB5.DBX2.6", "%DB5.DBX2.7", "%DB5.DBX3.0", "%DB5.DBW4", "%DB5.DBB6", "%DB5.DBD8", "%DB5.DBD12"]
    assert numbered(project, ["A\tINT\tcx\t0x4020:0\t", "B\tREAL\t\t\t", "C\tBOOL\t\t\t"]) == ["0x4020:0", "0x4020:4", "0x4020:8"]


@pytest.mark.parametrize("lines, words", [
    (["A\tfloat\tmeter\t\tfloat32", "B\tfloat\t\t\t"], "primera fila"), (["A\tfloat\tserver\tns=1;i=1\t", "B\tfloat\t\t\t"], "primera fila"),
    (["A\tfloat\tmeter\t0\tfloat32", "B\tint\t\t\t"], "Fila 2: Falta la dirección: Codificación"),
    (["A\tfloat\tmeter\t0\tfloat32", "B\tbool\t\t\t"], "Fila 2"), (["A\tfloat\tmeter\t65533\tfloat32", "B\tfloat\t\t\t"], "Fila 2")])
def test_numbering_explains_what_stops_it(project, lines, words):
    with pytest.raises(ValueError, match=words):
        numbered(project, lines)


# --- other protocols ------------------------------------------------------------------------------------

def test_a_protocol_from_outside_needs_nothing_in_the_table(project, monkeypatch):
    class Factory:
        definition = ProtocolDefinition("Otro", (Field("host", "Host", "x"),),
            (Field("slot", "Hueco", 0, 0, 9), Field("mode", "Modo", "a", choices=(("a", "Uno", ()), ("b", "Dos", ()))), Field("tag", "Punto", "p")),
            lambda address, kind: dict(address), lambda address, kind, writable: None, lambda address, kind: address["tag"])
    monkeypatch.setitem(connectors.REGISTRY, "other", Factory)
    project.connections = [dict(id="o", protocol="other", host="x")]
    table, plan = paste(project, "Nombre\tTipo\tConexión\tHueco\tModo\tPunto\nA\tint\to\t3\tDos\tz\nB\tint\to\t3\tDos\t\n")
    assert issues(plan, 1) == [("link.tag", "Falta la dirección: Punto")]
    table.rows.pop()
    Importer(project).plan(table).apply(project); project.validate()
    assert project.variables[0]["binding"]["address"] == dict(slot=3, mode="b", tag="z")
    round_trip(project)


# --- size ------------------------------------------------------------------------------------------------

def test_ten_thousand_rows_are_planned_quickly(project):
    lines = [f"V{i}\tfloat\t{i},5\tmeter\t{i * 2}\tfloat32" for i in range(10_000)]
    table, _ = paste(project, "Nombre\tTipo\tValor inicial\tConexión\tDirección\tCodificación\n" + "\n".join(lines) + "\n")
    importer = Importer(project)
    start = time.perf_counter(); plan = importer.plan(table); first = time.perf_counter() - start
    table.set({(5000, 2): "x"})
    start = time.perf_counter(); again = importer.plan(table); second = time.perf_counter() - start
    print(f"first {first:.3f} s, after editing a cell {second:.3f} s")
    assert not plan.errors and again.errors == 1 and second < first and first < 5


def test_the_row_of_a_structure_may_come_after_its_fields(project):
    project.types["Motor"] = dict(marcha="bool", velocidad="float")
    _, plan = paste(project, "Nombre\tTipo\tInicial\tEscritura\nM.velocidad\t\t2,5\t\nOtra\tint\t\t\nM\tMotor\t\tSí\n")
    assert not plan.errors
    plan.apply(project); project.validate()
    assert [v["name"] for v in project.variables] == ["M", "Otra"]
    assert project.variables[0]["initial"] == dict(marcha=False, velocidad=2.5) and project.tags()["M.velocidad"]["writable"]
