"""Where in Studio each document of the project is edited, to take the user to an error.

The errors of the validation say the file they are in (``document``) and what was being checked
(``item``): see ``validation.located``.
"""
from .i18n import tr


def place_of(studio, exc):
    """(title, function that opens it) of the place where ``exc`` is corrected, or None."""
    document = getattr(exc, "document", "")
    folder, _, name = document.partition("/")
    if folder in _FOLDERS:
        return _FOLDERS[folder](studio, name.rpartition(".")[0], exc)
    if document == studio.project.manifest_file:
        from .project_settings import edit_project_settings
        return tr("Ajustes del proyecto"), lambda: edit_project_settings(studio)
    place = _FILES.get(document)
    return place and place(studio, getattr(exc, "item", ""))


def _graphic(kind):
    def place(studio, name, exc):
        from .faceplate_libraries import owner
        if name not in getattr(studio.project, kind):
            return (tr("Pantallas") if kind == "screens" else tr("Librerías")), lambda: studio.navigate(kind)
        if kind == "faceplates" and owner(studio.project, name):
            return tr("Librerías externas"), lambda: studio.open_faceplate_template(name)
        title = tr("pantalla «{name}»", name=name) if kind == "screens" else tr("objeto de librería «{name}»", name=name)
        return title, lambda: studio.open_document(kind, name, [exc.item])
    return place


def _script(studio, name, exc):
    def go():
        studio.navigate("automation")
        if name in studio.project.scripts:
            studio.automation_editor.show_script(name)
            if getattr(exc, "lineno", None):
                studio.automation_editor.code.mark_error(exc.lineno)
    return (tr("script «{name}»", name=name) if name else tr("Scripts y tareas")), go


def _section(key, title, select=None):
    def place(studio, item):
        def go():
            studio.navigate(key)
            if select and item:
                select(studio, item)
        return title, go
    return place


def _variable(studio, name):
    studio.filter.clear()       # it may be hidden by the filter
    studio.refresh_variables(types_changed=False)
    studio.table.select(name)


def _row(attribute):
    def select(studio, name):
        table = getattr(studio, attribute)
        for row in range(table.rowCount()):
            if table.item(row, 0).text() == name:
                table.selectRow(row)
    return select


def _users(studio, item):
    from .security_editor import edit_security
    return tr("Usuarios y roles"), lambda: edit_security(studio)


def _opcua_server(studio, item):
    from .security_editor import edit_opcua_server
    return tr("Servidor OPC UA"), lambda: edit_opcua_server(studio)


def _libraries(studio, item):
    from .library_editor import LibraryDialog
    return tr("Librerías externas"), lambda: LibraryDialog(studio).exec()


_FOLDERS = {"screens": _graphic("screens"), "faceplates": _graphic("faceplates"), "scripts": _script}
_FILES = {
    "variables.json": _section("variables", tr("Variables"), _variable),
    "types.json": _section("types", tr("Tipos de datos"), _row("types_table")),
    "connections.json": _section("connections", tr("Conexiones"), _row("connections_table")),
    "alarms.json": _section("alarms", tr("Alarmas")),
    "historian.json": _section("historian", tr("Registros")),
    "automation.json": _section("automation", tr("Scripts y tareas")),
    "security.json": _users, "opcua_server.json": _opcua_server, "libraries.json": _libraries,
}
