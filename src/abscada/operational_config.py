"""Validation of engineering definitions for alarms, archives and operator views."""
import math
import re
from .i18n import tr
from .validation import RuleError

OPERATORS = {"true": tr("Activo"), "false": tr("Inactivo"), "high": tr("Mayor o igual"), "low": tr("Menor o igual"), "equal": tr("Igual"), "not_equal": tr("Distinto"),
             "bad_quality": tr("Sin datos válidos")}
ALARM_COLUMNS = (("priority",tr("Prioridad")),("category",tr("Categoría")),("message",tr("Mensaje")),("tag",tr("Variable")),
    ("state",tr("Estado / evento")),("entered_at",tr("Entrada")),("returned_at",tr("Salida")),("ack_at","ACK"),("actor",tr("Operador")),("quality",tr("Calidad")))
MAX_AXES = 64   # per trend; the number of curves is not limited
DEFAULT_ALARM_COLUMNS = ["priority","category","message","state","entered_at","returned_at","ack_at"]


def number(value, low=None, high=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(tr("Se esperaba un número finito"))
    if low is not None and value < low or high is not None and value > high:
        raise ValueError(tr("Valor fuera de rango"))


def identifiers(items):
    ids = [item.get("id", "") for item in items]
    if any(not isinstance(i, str) or not i.strip() for i in ids):
        raise RuleError(tr("El identificador no puede quedar vacío"), "id")
    if len(ids) != len(set(ids)):
        raise RuleError(tr("Identificador repetido: «{id}»", id=next(i for i in ids if ids.count(i) > 1)), "id")
    return set(ids)


def color(value):
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", value):
        raise ValueError(tr("El color debe tener formato #RRGGBB o #AARRGGBB"))


def rule(owner, key, check, *args):
    """``check(*args)`` for one property of ``owner``: the error says of whom and points at it."""
    try:
        check(*args)
    except ValueError as exc:
        raise RuleError(f"{owner}: {exc}", key) from None


def validate_categories(items):
    found = identifiers(items)
    for category in items:
        if not category.get("name", "").strip():
            raise RuleError(tr("La categoría necesita un nombre"), "name")
        rule(category["id"], "color", color, category.get("color", "#d74c4c"))
    return found


def validate_alarms(project, tags):
    categories = validate_categories(project.alarms["categories"])
    identifiers(project.alarms["items"])
    for alarm in project.alarms["items"]:
        owner, tag, category = alarm["id"], alarm.get("tag"), alarm.get("category")
        if not alarm.get("message", "").strip():
            raise RuleError(tr("{id}: falta el mensaje", id=owner), "message")
        if not tag:
            raise RuleError(tr("{id}: falta la variable", id=owner), "tag")
        if tag not in tags:
            raise RuleError(tr("{id}: no existe la variable «{tag}»", id=owner, tag=tag), "tag")
        if not category:
            raise RuleError(tr("{id}: falta la categoría", id=owner), "category")
        if category not in categories:
            raise RuleError(tr("{id}: no existe la categoría «{category}»", id=owner, category=category), "category")
        kind, condition = tags[tag]["type"], alarm.get("condition")
        if condition not in OPERATORS:
            raise RuleError(tr("{id}: condición desconocida", id=owner), "condition")
        if condition in {"true", "false"} and kind != "bool":
            raise RuleError(tr("{id}: la alarma digital necesita una variable bool, y «{tag}» es {kind}", id=owner, tag=tag, kind=kind), "condition")
        if condition not in {"true", "false", "bad_quality"} and kind not in {"float", "int"}:
            raise RuleError(tr("{id}: la alarma por valor necesita una variable numérica, y «{tag}» es {kind}", id=owner, tag=tag, kind=kind), "condition")
        for key, usual, low, high in (("threshold", 0, None, None), ("hysteresis", 0, 0, None), ("on_delay_ms", 0, 0, 3600000),
                                      ("off_delay_ms", 0, 0, 3600000), ("priority", 500, 1, 1000)):
            rule(owner, key, number, alarm.get(key, usual), low, high)
        for key in ("enabled", "ack_required"):
            if not isinstance(alarm.get(key, True), bool):
                raise RuleError(tr("{id}: {key} debe ser booleano", id=owner, key=key), key)
    number(project.alarms.get("retention_days", 365), 1, 36500)


def validate_recording(project, tags):
    number(project.historian.get("retention_days", 90), 1, 36500)
    from .variable_references import validate as validate_renames
    validate_renames(project)
    from . import recording
    if "files" in project.historian and project.historian.get("tags"):
        raise ValueError(tr("No mezcles files y el formato antiguo tags"))
    identifiers(recording.files(project))
    file_ids = [f["id"].casefold() for f in recording.files(project)]
    if len(file_ids) != len(set(file_ids)):
        raise RuleError(tr("Identificadores de fichero duplicados"), "id")
    for file in recording.files(project):
        rule(file["id"], "id", recording.path, project, file["id"])
        if not file.get("name", "").strip():
            raise RuleError(tr("El fichero necesita un nombre"), "name")
        rule(file["id"], "interval_ms", number, file["interval_ms"], 50, 3600000)
        if not isinstance(file["variables"], list):
            raise ValueError(tr("Las variables del fichero deben ser una lista"))
    logged = {}
    for log in recording.logs(project):
        tag, owner = log.get("tag"), log.get("file_id") or "historian"
        if tag not in tags:
            raise RuleError(tr("Registro «{file}»: no existe la variable «{tag}»", file=owner, tag=tag), "variables")
        if tag in logged:
            raise RuleError(tr("«{tag}» está dos veces en los registros: en «{first}» y en «{second}»", tag=tag, first=logged[tag], second=owner), "variables")
        logged[tag] = owner
        number(log.get("interval_ms", 1000), 50, 3600000)
        number(log.get("deadband", 0), 0)
        if log.get("mode", "cyclic") not in {"cyclic", "change"}:
            raise ValueError(tr("Modo de registro desconocido"))


def validate_trends(project, tags):
    for name, trend in project.trends.items():
        if not name or not trend.get("title", "").strip():
            raise ValueError(tr("La tendencia necesita nombre y título"))
        number(trend.get("window_seconds", 600), 10, 31536000)
        validate_axes(trend["axes"])
        validate_curves(trend, tags)


def validate_axes(items):
    axes = identifiers(items)
    if not axes or len(axes) > MAX_AXES:
        raise ValueError(tr("Una tendencia necesita entre 1 y {max} ejes", max=MAX_AXES))
    for axis in items:
        if not isinstance(axis.get("title", axis["id"]), str) or not axis.get("title", axis["id"]).strip():
            raise RuleError(tr("El eje necesita un título"), "title")
        if axis.get("side", "left") not in {"left", "right"}:
            raise RuleError(tr("Posición del eje inválida"), "side")
        if not isinstance(axis.get("visible", True), bool) or not isinstance(axis.get("auto", True), bool):
            raise ValueError(tr("Las opciones del eje deben ser booleanas"))
        for key, usual in (("min", 0), ("max", 100)):
            rule(axis["id"], key, number, axis.get(key, usual))
        if axis.get("min", 0) >= axis.get("max", 100):
            raise RuleError(tr("{id}: el máximo del eje debe ser mayor que el mínimo", id=axis["id"]), "max")


def validate_curves(trend, tags):
    axes = {axis["id"] for axis in trend["axes"]}
    identifiers(trend["curves"])
    for curve in trend["curves"]:
        tag = curve.get("tag")
        if tag not in tags:
            raise RuleError(tr("{id}: no existe la variable «{tag}»", id=curve["id"], tag=tag) if tag else tr("{id}: falta la variable", id=curve["id"]), "tag")
        if tags[tag]["type"] not in {"int", "float", "bool"}:
            raise RuleError(tr("Las curvas necesitan variables numéricas o bool, y «{tag}» es {kind}", tag=tag, kind=tags[tag]["type"]), "tag")
        if curve.get("axis") not in axes:
            raise RuleError(tr("{id}: no existe el eje «{axis}»", id=curve["id"], axis=curve.get("axis")), "axis")
        rule(curve["id"], "color", color, curve.get("color", "#147d75"))
        rule(curve["id"], "width", number, curve.get("width", 2), 1, 10)
        if not isinstance(curve.get("visible", True), bool):
            raise RuleError(tr("La visibilidad de la curva debe ser booleana"), "visible")


def validate_alarm_views(project, tags):
    categories = {category["id"] for category in project.alarms["categories"]}
    for name, view in project.alarm_views.items():
        if not name or not view.get("title", "").strip() or not set(view.get("categories", [])) <= categories:
            raise ValueError(tr("Visor de alarmas inválido"))
        number(view.get("min_priority", 1), 1, 1000)
        if not isinstance(view.get("allow_ack", True), bool):
            raise ValueError(tr("allow_ack debe ser booleano"))
        if not set(view.get("columns", DEFAULT_ALARM_COLUMNS)) <= {key for key, _ in ALARM_COLUMNS}:
            raise ValueError(tr("Columnas del visor desconocidas"))
        if view.get("mode", "pending") not in {"pending", "active", "history", "events"}:
            raise ValueError(tr("Modo de visor de alarmas inválido"))


# In the order they are checked, with the document each one reads.
OPERATIONS = (("alarms", validate_alarms), ("historian", validate_recording), ("trends", validate_trends),
              ("alarm_views", validate_alarm_views))
