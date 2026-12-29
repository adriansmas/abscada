"""Accounts offered when a project is created, never imposed."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QScrollArea
from abscada import start_dialog
from abscada.first_users import FirstUsersDialog
from abscada.project import Project
from abscada.security import SecurityService, UserStore, default_security, users_path
from abscada.ui import Window

ADMIN, OPERATOR = "gestionar-planta-1", "operar-la-planta"


@pytest.fixture
def create(tmp_path, monkeypatch):
    """``create(answer)``: a new project, with ``answer(dialog)`` given to the offer of accounts."""
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(start_dialog.QFileDialog, "getSaveFileName", lambda *a: (str(tmp_path / "Nueva.abscada"), ""))
    monkeypatch.setattr(start_dialog.QInputDialog, "getText", lambda *a, **k: ("Nueva", True))

    def run(answer):
        failures = answering(answer)
        path = start_dialog.ask_new_project(None)
        assert not failures, failures
        return Project.load(path)
    return run


def answering(answer):
    failures = []
    def act():
        dialog = QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, FirstUsersDialog)
            answer(dialog)
        except Exception as exc:
            failures.append(exc)
        finally:
            if dialog.isVisible():
                failures.append("still open"); dialog.reject()
    QTimer.singleShot(0, act)
    return failures


def users(project):
    return UserStore(users_path(project.root)).users()


def test_escape_goes_on_without_users_and_the_project_is_the_usual_one(create):
    project = create(lambda dialog: QTest.keyClick(dialog, Qt.Key.Key_Escape))
    assert project.security == default_security() and users(project) == []


def test_the_administrator_is_created_with_the_keyboard_alone(create):
    def answer(dialog):
        dialog.activateWindow(); QApplication.processEvents()
        assert dialog.focusWidget() is dialog.administrator.password
        for text in (ADMIN, ADMIN):
            QTest.keyClicks(dialog.focusWidget(), text); QTest.keyClick(dialog.focusWidget(), Qt.Key.Key_Tab)
        assert dialog.focusWidget() is dialog.operator       # its box is ticked with the space bar
        QTest.keyClick(dialog.administrator.repeat, Qt.Key.Key_Return)
    project = create(answer)
    assert project.security == dict(default_security(), enabled=True)
    session = SecurityService(project).login("admin", ADMIN)
    assert not session.must_change and "manage_users" in session.permissions
    assert [user["name"] for user in users(project)] == ["admin"]


def test_an_operator_too_who_chooses_a_password_on_entering(create):
    def answer(dialog):
        QTest.keyClick(dialog.operator, Qt.Key.Key_Space)
        assert dialog.operator.isChecked()
        for box, password in ((dialog.administrator, ADMIN), (dialog.operator, OPERATOR)):
            box.password.setText(password); box.repeat.setText(password)
        dialog.create.click()
    project = create(answer)
    session = SecurityService(project).login("operador", OPERATOR)
    assert session.must_change and session.permissions == {"operate", "acknowledge"}


def test_what_is_wrong_is_said_and_no_account_is_left_half_made(create):
    def answer(dialog):
        admin, operator = dialog.administrator, dialog.operator
        def refused(text, field):
            dialog.create.click()
            assert dialog.isVisible() and text in dialog.validation_error.text() and dialog.focusWidget() is field
            assert dialog.store.users() == []
        refused("al menos 10", admin.password)
        admin.password.setText(ADMIN); refused("no coinciden", admin.repeat)
        admin.repeat.setText(ADMIN); admin.name.setText("a b"); refused("inválido", admin.name)
        admin.name.setText("jefe"); operator.setChecked(True); refused("al menos 10", operator.password)
        operator.password.setText(OPERATOR); operator.repeat.setText(OPERATOR); operator.name.setText("JEFE")
        refused("ya existe", operator.name)
        dialog.skip.click()
    project = create(answer)
    assert not project.security["enabled"] and users(project) == []


def test_later_from_the_first_steps(create):
    window = Window(create(lambda dialog: dialog.skip.click())); window.show()
    steps = window.first_steps
    button = steps.rows[-1][1]
    assert button.isVisible() and button.isEnabled()
    def answer(dialog):
        assert "cualquiera" in dialog.findChildren(type(steps.rows[0][0]))[0].text()
        for field in (dialog.administrator.password, dialog.administrator.repeat):
            field.setText(ADMIN)
        dialog.create.click()
    failures = answering(answer); button.click()
    assert not failures and window.project.security["enabled"] and not button.isEnabled()
    assert steps.isVisible()          # the others are still to be done
    window.undo()
    assert not window.project.security["enabled"] and button.isEnabled()
    window.dirty = False; window.close()


@pytest.mark.parametrize("language", ["es", "en"])
def test_nothing_is_cut(create, language, monkeypatch):
    if language == "en":
        import json
        from pathlib import Path
        import abscada
        english = json.loads((Path(abscada.__file__).parent / "locales/en.json").read_text(encoding="utf-8"))
        monkeypatch.setattr("abscada.first_users.tr", lambda text, **values: english.get("messages", english)[text].format(**values))
    def answer(dialog):
        QApplication.processEvents()
        assert ("Without users" in dialog.findChildren(QLabel)[0].text()) == (language == "en")
        for button in (dialog.create, dialog.skip):
            assert button.width() >= button.sizeHint().width()
        for label in dialog.findChildren(QLineEdit):
            assert label.height() >= label.minimumSizeHint().height()
        assert dialog.findChild(QScrollArea).verticalScrollBar().maximum() == 0      # with room it is whole
        dialog.skip.click()
    create(answer)
