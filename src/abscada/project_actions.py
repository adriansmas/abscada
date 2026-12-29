"""Project file operations and advanced document editing for Studio."""
from pathlib import Path
import json
import time
from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QVBoxLayout, QPlainTextEdit, QDialogButtonBox, QMessageBox, QProgressDialog
from .project import Project
from .project_index import ProjectIndex
from .dialogs import EditorDialog
from .i18n import tr


class ProjectActions:
    def new_document(self, faceplate, folder=""):
        if not self.editable():
            return
        from .project_dialogs import NewDocumentDialog
        dialog = NewDocumentDialog(self, faceplate)
        if dialog.exec() != EditorDialog.DialogCode.Accepted:
            return
        name = dialog.name.text().strip()
        kind = 'faceplates' if faceplate else 'screens'
        document = dialog.document()
        if folder:
            document['folder'] = folder
        if self.tree_mutate(lambda: getattr(self.project, kind).__setitem__(name, document), (kind, name)):
            self.navigate(kind)

    def json_dialog(self, title, data):
        dialog = EditorDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(800, 600)
        layout = QVBoxLayout(dialog)
        editor = QPlainTextEdit(json.dumps(data, indent=2, ensure_ascii=False))
        layout.addWidget(editor)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == EditorDialog.DialogCode.Accepted:
            return json.loads(editor.toPlainText())
        return None

    def edit_graphic_document(self):
        if not self.editable():
            return
        try:
            data = self.json_dialog(tr("Documento gráfico / parámetros"), self.document())
            if data is not None:
                self.mutate(lambda: getattr(self.project, self.document_kind).__setitem__(self.document_name, data))
        except Exception as exc:
            self.error(exc)

    def edit_variables(self):
        if not self.editable():
            return
        try:
            data = self.json_dialog(tr("Definiciones de variables"), self.project.variables)
            if data is not None:
                self.mutate(lambda: setattr(self.project, "variables", data))
        except Exception as exc:
            self.error(exc)

    def save_project(self):
        try:
            if not self.drafts.resolve():
                return False      # already explained; nothing has been written
            self.settle_edits()
            self.project.save()
            self.mark_saved()
            self.statusBar().showMessage(tr("Proyecto guardado"), 5000)
            self.commit_version()
            return True
        except Exception as exc:
            self.show_problem(exc)
            return False

    def commit_version(self, message=None):
        """The Git version of the save just made, in the background: Git takes most of a second."""
        if not hasattr(self, "versions"):
            from .versioning import VersionQueue
            self.versions = VersionQueue()
            self._version_timer = QTimer(self)
            self._version_timer.timeout.connect(self.check_version)
        try:
            if self.versions.add(self.project, message):
                self._version_timer.start(100)
        except (ValueError, OSError) as exc:
            self.error(tr("El proyecto está guardado, pero no se pudo crear la versión Git: ") + str(exc))

    def check_version(self):
        """Tell what happened with each version: always in the log, and a failure also in a message."""
        if not self.versions.busy:
            self._version_timer.stop()
        for outcome in self.versions.outcomes():
            saved = time.strftime("%H:%M:%S", time.localtime(outcome.snapshot.revision.time))
            if outcome.error:
                self.error(tr("El proyecto está guardado, pero no se pudo crear la versión Git del guardado de las {time}: {error}\n"
                              "Versiones pendientes: {count}. Se reintentará mientras Studio siga abierto.",
                              time=saved, error=outcome.error, count=outcome.waiting))
            elif outcome.revision:
                self.log.appendPlainText(tr("Versión {revision} · guardado de las {time}", revision=outcome.revision, time=saved))
                self.statusBar().showMessage(tr("Proyecto guardado · versión ") + outcome.revision, 5000)
            if outcome.notice:
                self.log.appendPlainText(tr("Versión del guardado de las {time}: {notice}", time=saved, notice=outcome.notice))

    def wait_for_version(self):
        """Before closing: finish the pending versions, telling what the window is waiting for."""
        if not hasattr(self, "versions"):
            return
        self.versions.retry()
        if self.versions.busy:
            progress = QProgressDialog(tr("Creando en Git las versiones de los últimos guardados…"), tr("No esperar"), 0, 0, self)
            progress.setWindowTitle(tr("Versiones del proyecto"))
            progress.setWindowModality(Qt.WindowModality.WindowModal)
            progress.setMinimumDuration(400)
            loop, poll = QEventLoop(), QTimer()
            poll.timeout.connect(lambda: loop.quit() if progress.wasCanceled() or not self.versions.busy else progress.setValue(0))
            poll.start(20)
            loop.exec()
            poll.stop()
            progress.close()
        self.check_version()

    def maybe_save(self):
        """Before closing or replacing the project: save, discard or cancel. True to go on.

        «Discard» loses nothing here: the changes and the typed text go when the project is really
        replaced or the window closed, and the user can still cancel what comes next."""
        drafts = self.drafts.pending()
        if not self.dirty and not drafts:
            return True
        question = tr("¿Guardar los cambios del proyecto?")
        if drafts:
            question = tr("Hay texto sin confirmar en: {places}.", places=", ".join(draft.title for draft in drafts)) + "\n\n" + question
        choice = QMessageBox.question(self, tr("Cambios pendientes"), question,
                                      QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel)
        if choice == QMessageBox.StandardButton.Cancel:
            return False
        if choice == QMessageBox.StandardButton.Save:
            return self.drafts.confirm_all() and self.save_project() and not self.dirty
        return True

    def replace_project(self, path):
        try:
            project = Project.load(path)
            if not self.stop_runtime():
                return
            from .start_dialog import remember_project
            remember_project(project.manifest_path)
            self.drafts.discard()
            self.project = project
            self.index = ProjectIndex(project)
            self.history.reset(project)
            from .project_languages import default_language
            self.editing_language = default_language(project)
            self.fill_language_field()
            self.document_kind, self.document_name = "screens", project.manifest["startup_screen"]
            self.table.forget()
            self.pending_variable_index, self.pending_variable_folder = None, ""
            self.mark_saved()
            self.update_history_actions()
            self.refresh_catalogs()
            self.populate_navigation()
            self.refresh_variables()
            self.render_scene()
            self.first_steps.start()
        except Exception as exc:
            self.error(exc)

    def open_project(self, path=None):
        if not self.maybe_save():
            return
        from .start_dialog import ask_open_project
        path = path or ask_open_project(self)
        if path:
            self.replace_project(path)

    def new_project(self):
        if not self.maybe_save():
            return
        from .start_dialog import ask_new_project
        try:
            path = ask_new_project(self)
        except Exception as exc:
            self.error(exc)
            return
        if path:
            self.replace_project(path)

    def reload_project(self):
        if self.maybe_save():
            self.replace_project(self.project.manifest_path)

    def fill_recent_menu(self, menu):
        from .start_dialog import recent_projects
        menu.clear()
        for path in recent_projects():
            menu.addAction(f"{Path(path).stem}  —  {Path(path).parent}", lambda p=path: self.open_project(p))
        if menu.isEmpty():
            menu.addAction(tr("Sin proyectos recientes")).setEnabled(False)
