"""Every save gives its own version, with what that save wrote and removed, and nothing else."""
import json
import os
import shutil
import subprocess
import threading

import pytest
import shiboken6
from PySide6.QtWidgets import QApplication, QProgressDialog
from abscada.opcua_server import default_server
from abscada.project import Project
from abscada.security import default_security
from abscada.versioning import ProjectGit, VersionQueue
from crash_driver import contents, project
from test_operational_ui import pump_until

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs Git")


@pytest.fixture
def versioned(tmp_path):
    p = project(tmp_path / "p")
    p.save()
    git = ProjectGit(p)
    git.initialize()
    return p, git


@pytest.fixture
def studio(versioned, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    from abscada.ui import Window
    window = Window(versioned[0])
    window.errors = []
    monkeypatch.setattr(window, "error", lambda exc: window.errors.append(str(exc)))
    yield window
    if shiboken6.isValid(window):       # some tests close it themselves
        window.dirty = False
        window.close()
    app.processEvents()


@pytest.fixture
def slow_git(monkeypatch):
    """Git does not start working until the test says so."""
    started, allowed, record = threading.Event(), threading.Event(), ProjectGit.record

    def waiting(self, snapshot):
        started.set()
        assert allowed.wait(30)
        return record(self, snapshot)
    monkeypatch.setattr(ProjectGit, "record", waiting)
    yield started, allowed
    allowed.set()


def revisions(git):
    return git.run("rev-list", "--reverse", "HEAD").split()


def checkout(git, revision, target):
    target.mkdir()
    archive = subprocess.run(["git", "-C", str(git.root), "archive", revision], capture_output=True, check=True).stdout
    import io, tarfile
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(target, filter="data")
    return target


def test_returning_optional_documents_to_their_default_is_versioned(versioned):
    p, git = versioned
    p.opcua_server["enabled"] = True
    p.security["session_timeout_minutes"] = 30
    p.save()
    assert git.commit()
    assert json.loads(git.run("show", "HEAD:opcua_server.json"))["enabled"] is True
    p.opcua_server, p.security = default_server(), default_security()
    p.save()
    assert git.commit()
    files = git.run("ls-tree", "-r", "--name-only", "HEAD").split()
    assert "opcua_server.json" not in files and "security.json" not in files
    assert git.run("status", "--porcelain") == ""


def test_three_saves_with_a_slow_git_give_three_exact_versions(studio, versioned, slow_git, tmp_path):
    p, git = versioned
    started, allowed = slow_git
    saved = []
    for step in ("A", "B", "C"):
        p.manifest["name"] = step
        p.opcua_server["enabled"] = step != "C"       # C goes back to the default: a removal
        p.scripts = {step: f"print('{step}')\n"}
        studio.history.reset(studio.project)
        assert studio.save_project()
        saved.append((contents(p.root), Project.load(p.root)))
    assert started.wait(10) and len(revisions(git)) == 1
    allowed.set()
    studio.wait_for_version()
    found = revisions(git)[1:]
    assert len(found) == 3 and studio.errors == []
    for number, (revision, (files, loaded)) in enumerate(zip(found, saved)):
        folder = checkout(git, revision, tmp_path / str(number))
        assert contents(folder) == files
        opened = Project.load(folder)
        assert opened.opcua_server == loaded.opcua_server and opened.scripts == loaded.scripts
    assert studio.log.toPlainText().count("Versión ") >= 3


def test_what_the_user_has_staged_stays_staged(versioned):
    p, git = versioned
    (p.root / "notas.txt").write_text("una\n")
    git.run("add", "notas.txt")
    git.run("-c", "user.name=x", "-c", "user.email=x@x", "commit", "-m", "notas")
    (p.root / "notas.txt").write_text("dos\n")
    (p.root / "otro.txt").write_text("nuevo\n")
    git.run("add", "notas.txt", "otro.txt")
    (p.root / "notas.txt").write_text("tres\n")
    p.manifest["name"] = "Nueva"
    p.save()
    assert git.commit()
    assert git.run("show", "--name-only", "--format=", "HEAD").split() == ["Planta.abscada"]
    assert git.run("diff", "--cached", "--name-only").split() == ["notas.txt", "otro.txt"]
    assert git.run("show", ":notas.txt") == "dos\n" and (p.root / "notas.txt").read_text() == "tres\n"


def test_images_accounts_and_certificates_are_versioned_with_their_removals(versioned):
    p, git = versioned
    names = ("assets/a.svg", "assets/sub/b.svg", "pki/trusted/plc.der", "users.json")
    for name in (*names, "secrets.json", "pki/own/key.pem", "runtime/x.sqlite3"):
        (p.root / name).parent.mkdir(parents=True, exist_ok=True)
        (p.root / name).write_text(name)
    assert git.commit()
    files = git.run("ls-tree", "-r", "--name-only", "HEAD").split()
    assert set(names) < set(files) and not {"secrets.json", "pki/own/key.pem", "runtime/x.sqlite3"} & set(files)
    (p.root / "assets/a.svg").unlink()
    assert git.commit()
    assert "assets/a.svg" not in git.run("ls-tree", "-r", "--name-only", "HEAD").split()


def test_an_image_is_versioned_as_it_was_at_each_save(versioned, slow_git):
    p, git = versioned
    _, allowed = slow_git
    queue, image = VersionQueue(), p.root / "assets" / "a.svg"
    image.parent.mkdir()
    for step in ("uno", "dos", "dos"):
        image.write_text(step) if not image.exists() or image.read_text() != step else None
        p.manifest["name"] += step
        p.save()
        assert queue.add(p)
    allowed.set()
    pump_until(lambda: not queue.busy, 30)
    assert [outcome.error for outcome in queue.outcomes()] == [""] * 3
    assert [git.run("show", f"{revision}:assets/a.svg") for revision in revisions(git)[1:]] == ["uno", "dos", "dos"]


def test_a_failed_version_is_told_and_made_later_in_its_place(studio, versioned, monkeypatch, tmp_path):
    p, git = versioned
    (git.root / ".git" / "MERGE_HEAD").write_text(git.run("rev-parse", "HEAD"))
    for step in ("A", "B"):
        p.manifest["name"] = step
        studio.history.reset(studio.project)
        assert studio.save_project()
        pump_until(lambda: not studio.versions.busy, 30)
        studio.check_version()
    assert len(studio.errors) == 2 and "fusión" in studio.errors[0] and "pendientes: 2" in studio.errors[1]
    assert len(revisions(git)) == 1
    (git.root / ".git" / "MERGE_HEAD").unlink()
    p.manifest["name"] = "C"
    studio.history.reset(studio.project)
    assert studio.save_project()
    studio.wait_for_version()
    names = [json.loads(git.run("show", f"{revision}:Planta.abscada"))["name"] for revision in revisions(git)]
    assert names == ["Planta", "A", "B", "C"] and studio.versions.waiting == 0


def test_closing_tries_again_the_versions_that_failed(studio, versioned):
    p, git = versioned
    lock = git.root / ".git" / "HEAD.lock"
    lock.write_text("")
    p.manifest["name"] = "A"
    studio.history.reset(studio.project)
    assert studio.save_project()
    pump_until(lambda: not studio.versions.busy, 30)
    studio.check_version()
    assert len(studio.errors) == 1
    lock.unlink()
    studio.close()
    assert len(revisions(git)) == 2 and len(studio.errors) == 1


def test_closing_explains_what_it_waits_for_and_can_be_skipped(studio, versioned, slow_git):
    from PySide6.QtCore import QTimer
    p, git = versioned
    started, allowed = slow_git
    p.manifest["name"] = "A"
    studio.history.reset(studio.project)
    assert studio.save_project()
    shown = []

    def look():
        dialog = next((w for w in QApplication.topLevelWidgets() if isinstance(w, QProgressDialog) and w.isVisible()), None)
        if dialog is None:
            QTimer.singleShot(20, look)
            return
        shown.append(dialog.labelText())
        dialog.cancel()
    QTimer.singleShot(0, look)
    studio.close()
    assert shown and "versiones" in shown[0] and not studio.isVisible() and len(revisions(git)) == 1
    allowed.set()
    pump_until(lambda: not studio.versions.busy, 30)        # it is still made after closing
    assert len(revisions(git)) == 2


def test_the_interface_does_not_wait_for_git_between_saves(studio, versioned, slow_git):
    p, git = versioned
    started, allowed = slow_git
    for step in ("A", "B"):
        p.manifest["name"] = step
        studio.history.reset(studio.project)
        assert studio.save_project()        # returns with Git still stopped in the first version
    assert started.wait(10) and not allowed.is_set() and studio.versions.waiting == 2


def test_documents_the_user_ignores_stay_out(versioned):
    p, git = versioned
    with open(p.root / ".gitignore", "a") as stream:
        stream.write("/scripts/privado.py\n")
    p.scripts["privado"] = "print(2)\n"
    p.save()
    assert git.commit()
    files = git.run("ls-tree", "-r", "--name-only", "HEAD").split()
    assert "scripts/privado.py" not in files and "scripts/tarea.py" in files


def test_working_files_are_ignored_also_in_a_repository_of_an_older_version(versioned):
    p, git = versioned
    (p.root / ".gitignore").write_bytes(b"/runtime/\r\nmio")
    p.manifest["name"] = "Nueva"
    p.save()
    assert git.commit()
    assert (p.root / ".gitignore").read_bytes().startswith(b"/runtime/\r\nmio\n/.abscada-save-*")
    for name in (".abscada-save-x/commit.json", ".abscada-save.lock", ".abscada-recovery-x/a", ".secrets-x", ".users-x"):
        (p.root / name).parent.mkdir(exist_ok=True)
        (p.root / name).write_text("x")
    assert git.run("status", "--porcelain", "--untracked-files=all") == ""
    before = (p.root / ".gitignore").read_bytes()
    git.commit()
    assert (p.root / ".gitignore").read_bytes() == before


def test_saving_without_changes_gives_no_version(versioned):
    p, git = versioned
    p.save()
    assert git.commit() is None and len(revisions(git)) == 1


def test_the_version_has_the_time_of_the_save(versioned):
    p, git = versioned
    p.manifest["name"] = "Nueva"
    p.save()
    assert git.commit()
    assert int(git.run("log", "-1", "--format=%at")) == int(p.disk.revision.time)


def test_the_version_dialog_shows_the_version_it_has_just_made(studio, versioned):
    from abscada.project_dialogs import VersionDialog
    p, git = versioned
    dialog = VersionDialog(studio)
    p.manifest["name"] = "Nueva"
    studio.history.reset(studio.project)
    dialog.save()
    assert "Guardar proyecto" in dialog.history.toPlainText().splitlines()[0]


def test_activating_git_from_the_dialog(studio, versioned):
    from abscada.project_dialogs import VersionDialog
    p, git = versioned
    shutil.rmtree(p.root / ".git")
    dialog = VersionDialog(studio)
    dialog.initialize()
    assert len(revisions(git)) == 1 and "Proyecto inicial" in dialog.history.toPlainText()
