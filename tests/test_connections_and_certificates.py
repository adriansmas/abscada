"""Studio: requests foreseen for each connection, and the project's own OPC UA certificates."""
import datetime
import os
import shutil
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QListWidget, QMessageBox, QPushButton

from abscada import pki
from abscada.project import Project
from abscada.security_editor import certificates_dialog
from abscada.ui import PLANNED, Window

ROOT = Path(__file__).parents[1]


def tag(name, db, offset, kind="float", encoding="float32"):
    return dict(name=name, type=kind, initial=0.0, writable=False,
                binding=dict(connection="plc", version=1, address=dict(db=db, offset=offset, encoding=encoding)))


@pytest.fixture
def studio(tmp_path):
    app = QApplication.instance() or QApplication([])
    manifest = dict(schema_version=1, name="Lecturas", startup_screen="main")
    project = Project(tmp_path, manifest, {}, [tag("a", 1, 0), tag("b", 1, 4), tag("lejos", 1, 200), tag("otro", 2, 0)],
                      [dict(id="plc", protocol="s7", host="127.0.0.1", poll_ms=500), dict(id="libre", protocol="modbus_tcp", host="127.0.0.1")],
                      {"main": dict(width=800, height=600, elements=[])}, {})
    project.save()
    window = Window(Project.load(tmp_path))
    window.show(); app.processEvents()
    yield window
    window.dirty = False; window.close(); app.processEvents()


# --- requests per cycle ------------------------------------------------------------------------------

def test_requests_of_each_connection_and_why_they_are_not_fewer(studio):
    studio.navigate("connections"); QApplication.processEvents()
    table, plan = studio.connections_table, studio.connection_plan
    assert [table.item(row, PLANNED).text() for row in range(2)] == ["3", "0"]
    table.selectRow(0)
    assert "500 ms: 3 (6 por segundo)" in plan.summary.text() and "leídas: 4" in plan.summary.text()
    rows = [plan.tree.topLevelItem(i) for i in range(plan.tree.topLevelItemCount())]
    assert [[row.child(i).text(0) for i in range(row.childCount())] for row in rows] == [["a", "b"], ["lejos"], ["otro"]]
    assert rows[0].text(2) == "" and "hueco" in rows[1].text(2) and "otra zona" in rows[2].text(2)
    table.selectRow(1)
    assert "Ninguna variable" in plan.summary.text() and not plan.tree.isVisible()


def test_the_plan_follows_the_project(studio):
    studio.navigate("connections"); QApplication.processEvents()
    shown = lambda: studio.connections_table.item(0, PLANNED).text()
    studio.connections_table.selectRow(0)
    studio.change(lambda: studio.project.variables.pop())
    assert shown() == "2" and studio.connection_plan.tree.topLevelItemCount() == 2
    studio.navigate("variables")
    studio.undo()
    studio.navigate("connections"); QApplication.processEvents()
    assert shown() == "3"
    studio.change(lambda: studio.project.connections[0].__setitem__("gap_bytes", 200))
    assert shown() == "2"
    studio.change(lambda: studio.project.connections.reverse())
    assert [studio.connections_table.item(row, PLANNED).text() for row in range(2)] == ["0", "2"]


# --- own certificates ----------------------------------------------------------------------------------

def inspect(studio, action):
    """Run ``action`` with the dialog of certificates open."""
    result = []

    def look():
        dialog = QApplication.activeModalWidget()
        try:
            result.append(action(dialog, dialog.findChild(QListWidget, "certificates_own"), dialog.findChild(QPushButton, "renew_certificate")))
        finally:
            dialog.done(QDialog.DialogCode.Accepted)
    QTimer.singleShot(0, look)
    certificates_dialog(studio)
    return result[0]


@pytest.fixture
def certificates(studio):
    pytest.importorskip("cryptography")
    root = studio.project.root
    pki.ensure_own_certificate(root, pki.application_uri(root, "client"), "abSCADA client", years=5)
    return root


def test_without_certificates_it_says_when_they_are_created(studio):
    pytest.importorskip("cryptography")
    text, enabled = inspect(studio, lambda dialog, own, renew: (own.item(0).text(), renew.isEnabled()))
    assert "Todavía no hay" in text and not enabled


def test_expiry_is_shown_and_warned(studio, certificates, monkeypatch):
    info = pki.own_certificates(certificates)[0]
    text = inspect(studio, lambda dialog, own, renew: own.item(0).text())
    assert info["fingerprint"] in text and info["valid_until"][:10] in text and "⚠" not in text
    real = pki.own_certificates
    later = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=info["days_left"] - 10)
    monkeypatch.setattr(pki, "own_certificates", lambda root: real(root, later))
    text = inspect(studio, lambda dialog, own, renew: own.item(0).text())
    assert "⚠" in text and "caduca el" in text


def test_renewing_explains_the_consequence_and_keeps_the_previous(studio, certificates, monkeypatch):
    before = pki.own_certificates(certificates)[0]["fingerprint"]
    asked, answers = [], [QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or answers.pop(0))

    def renew(dialog, own, button):
        assert not button.isEnabled()      # nothing selected yet
        own.setCurrentRow(0); button.click()
        return own.item(0).text()
    assert before in inspect(studio, renew)
    assert "PLC" in asked[0] and "se confíe en el certificado nuevo" in asked[0]
    after = inspect(studio, renew)
    now = pki.own_certificates(certificates)[0]["fingerprint"]
    assert now != before and now in after
    assert (certificates / "pki/own/previous/client.der").exists() and (certificates / "pki/own/previous/client.pem").exists()


def test_it_is_not_renewed_with_the_runtime_open(studio, certificates, monkeypatch):
    monkeypatch.setattr(studio, "runtime_window", object())

    def look(dialog, own, button):
        own.setCurrentRow(0)
        return button.isEnabled(), [label.text() for label in dialog.findChildren(QLabel) if label.isVisible()]
    enabled, told = inspect(studio, look)
    monkeypatch.undo()
    assert not enabled and "Detén el runtime para renovar un certificado" in told
