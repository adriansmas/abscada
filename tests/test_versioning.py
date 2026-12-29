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
from git_user import call, delete_repository
from test_operational_ui import pump_until

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs Git")


@pytest.fixture(autouse=True, params=["false", "true"], ids=["", "autocrlf"])
def personal_configuration(request, tmp_path_factory, monkeypatch):
    """The Git of the user. That of Windows comes with core.autocrlf=true: it would rewrite the
    line endings of the project when it takes files out and compare them converted."""
    path = tmp_path_factory.mktemp("git") / "config"
    path.write_text(f"[core]\n\tautocrlf = {request.param}\n[init]\n\tdefaultBranch = main\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return request.param == "true"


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
    return call(git.root, "rev-list", "--reverse", "HEAD").split()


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
    assert json.loads(call(git.root, "show", "HEAD:opcua_server.json"))["enabled"] is True
    p.opcua_server, p.security = default_server(), default_security()
    p.save()
    assert git.commit()
    files = call(git.root, "ls-tree", "-r", "--name-only", "HEAD").split()
    assert "opcua_server.json" not in files and "security.json" not in files
    assert call(git.root, "status", "--porcelain") == ""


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
    call(git.root, "add", "notas.txt")
    call(git.root, "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-m", "notas")
    (p.root / "notas.txt").write_text("dos\n")
    (p.root / "otro.txt").write_text("nuevo\n")
    call(git.root, "add", "notas.txt", "otro.txt")
    (p.root / "notas.txt").write_text("tres\n")
    p.manifest["name"] = "Nueva"
    p.save()
    assert git.commit()
    assert call(git.root, "show", "--name-only", "--format=", "HEAD").split() == ["Planta.abscada"]
    assert call(git.root, "diff", "--cached", "--name-only").split() == ["notas.txt", "otro.txt"]
    assert call(git.root, "show", ":notas.txt") == "dos\n" and (p.root / "notas.txt").read_text() == "tres\n"


def test_images_accounts_and_certificates_are_versioned_with_their_removals(versioned):
    p, git = versioned
    names = ("assets/a.svg", "assets/sub/b.svg", "pki/trusted/plc.der", "users.json")
    for name in (*names, "secrets.json", "pki/own/key.pem", "runtime/x.sqlite3"):
        (p.root / name).parent.mkdir(parents=True, exist_ok=True)
        (p.root / name).write_text(name)
    assert git.commit()
    files = call(git.root, "ls-tree", "-r", "--name-only", "HEAD").split()
    assert set(names) < set(files) and not {"secrets.json", "pki/own/key.pem", "runtime/x.sqlite3"} & set(files)
    (p.root / "assets/a.svg").unlink()
    assert git.commit()
    assert "assets/a.svg" not in call(git.root, "ls-tree", "-r", "--name-only", "HEAD").split()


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
    assert [call(git.root, "show", f"{revision}:assets/a.svg") for revision in revisions(git)[1:]] == ["uno", "dos", "dos"]


def test_a_failed_version_is_told_and_made_later_in_its_place(studio, versioned, monkeypatch, tmp_path):
    p, git = versioned
    (git.root / ".git" / "MERGE_HEAD").write_text(call(git.root, "rev-parse", "HEAD"))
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
    names = [json.loads(call(git.root, "show", f"{revision}:Planta.abscada"))["name"] for revision in revisions(git)]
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
    files = call(git.root, "ls-tree", "-r", "--name-only", "HEAD").split()
    assert "scripts/privado.py" not in files and "scripts/tarea.py" in files


def test_working_files_are_ignored_also_in_a_repository_of_an_older_version(versioned):
    p, git = versioned
    (p.root / ".gitignore").write_bytes(b"/runtime/\r\nmio")
    p.manifest["name"] = "Nueva"
    p.save()
    assert git.commit()
    assert (p.root / ".gitignore").read_bytes().startswith(b"/runtime/\r\nmio\n/.abscada-save-*")
    for name in ("secrets.json", "pki/own/client.pem", ".abscada-save-x/commit.json", ".abscada-save.lock", ".abscada-recovery-x/a", ".secrets-x", ".users-x"):
        (p.root / name).parent.mkdir(parents=True, exist_ok=True)
        (p.root / name).write_text("x")
    assert call(git.root, "status", "--porcelain", "--untracked-files=all") == ""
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
    assert int(call(git.root, "log", "-1", "--format=%at")) == int(p.disk.revision.time)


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
    delete_repository(p.root)
    dialog = VersionDialog(studio)
    dialog.initialize()
    assert len(revisions(git)) == 1 and "Proyecto inicial" in dialog.history.toPlainText()


def renamed(p, name):
    p.manifest["name"] = name
    p.save()


@pytest.fixture
def impatient(monkeypatch):
    monkeypatch.setattr("abscada.versioning._INDEX_SECONDS", 0)


def test_a_locked_index_does_not_hide_that_the_version_exists(studio, versioned, impatient):
    p, git = versioned
    lock = p.root / ".git" / "index.lock"
    lock.write_text("")
    p.manifest["name"] = "A"
    p.scripts["nuevo"] = "print(1)\n"
    studio.history.reset(studio.project)
    assert studio.save_project()
    studio.wait_for_version()
    assert studio.errors == [] and studio.versions.waiting == 0 and len(revisions(git)) == 2
    assert "index.lock" in studio.log.toPlainText()
    # The next version, which no longer has that script, puts the index right.
    lock.unlink()
    del p.scripts["nuevo"]
    studio.history.reset(studio.project)
    assert studio.save_project()
    studio.wait_for_version()
    assert len(revisions(git)) == 3 and call(git.root, "status", "--porcelain") == ""
    assert not (p.root / ".git" / "abscada-index.json").exists()


def test_the_index_left_behind_is_put_right_by_another_session_without_changes(versioned, impatient):
    p, git = versioned
    lock = p.root / ".git" / "index.lock"
    lock.write_text("")
    renamed(p, "A")
    assert git.commit()
    lock.unlink()
    assert call(git.root, "diff", "--cached", "--name-only").split() == ["Planta.abscada"]
    assert ProjectGit(Project.load(p.root)).commit() is None
    assert call(git.root, "status", "--porcelain") == ""


def test_an_index_in_use_for_a_moment_is_waited_for(versioned):
    p, git = versioned
    lock = p.root / ".git" / "index.lock"
    lock.write_text("")
    threading.Timer(0.3, lock.unlink).start()
    renamed(p, "A")
    revision, notice = git.record(git.snapshot())
    assert revision and notice == "" and call(git.root, "status", "--porcelain") == ""


def test_a_branch_moved_meanwhile_loses_nothing(versioned, monkeypatch):
    from abscada.git_repository import GitRepository
    p, git = versioned
    renamed(p, "A")
    files = GitRepository.files

    def moved(self, commit):
        monkeypatch.setattr(GitRepository, "files", files)
        call(git.root, "-c", "user.name=x", "-c", "user.email=x@x", "commit", "--allow-empty", "-m", "ajena")
        return files(self, commit)
    monkeypatch.setattr(GitRepository, "files", moved)
    with pytest.raises(ValueError):
        git.commit()
    assert git.commit()
    assert call(git.root, "log", "--reverse", "--format=%s").split("\n")[1:3] == ["ajena", "Guardar proyecto"]


def test_a_detached_head_moves_and_no_branch_does(versioned):
    p, git = versioned
    branch, first = call(git.root, "symbolic-ref", "--short", "HEAD").strip(), revisions(git)[0]
    call(git.root, "checkout", "-q", "--detach")
    renamed(p, "A")
    assert git.commit()
    assert call(git.root, "rev-parse", branch).strip() == first and len(revisions(git)) == 2


def test_a_linked_worktree_gives_its_versions_to_its_branch(versioned, tmp_path):
    p, git = versioned
    call(git.root, "worktree", "add", "-q", str(tmp_path / "otra"), "-b", "rama")
    other = Project.load(tmp_path / "otra")
    renamed(other, "A")
    assert ProjectGit(other).commit()
    assert len(revisions(git)) == 1 and len(call(git.root, "rev-list", "rama").split()) == 2
    assert call(other.root, "status", "--porcelain") == "" == call(git.root, "status", "--porcelain")


@pytest.mark.parametrize("kind", ["split-index", "sha256", "reftable", "shallow"])
def test_other_layouts_of_the_repository(tmp_path, kind):
    p = project(tmp_path / "p")
    p.save()
    options = {"sha256": ["--object-format=sha256"], "reftable": ["--ref-format=reftable"]}.get(kind, [])
    if subprocess.run(["git", "init", "-q", *options, str(p.root)], capture_output=True).returncode:
        pytest.skip("this Git does not know that layout")
    git = ProjectGit(p)
    git.initialize()
    for name in ("A", "B"):
        renamed(p, name)
        assert git.commit()
    if kind == "split-index":
        call(git.root, "update-index", "--split-index")
        assert list((p.root / ".git").glob("sharedindex.*"))
    if kind == "shallow":
        call(tmp_path, "clone", "-q", "--depth=1", p.root.as_uri(), "clon")
        p = Project.load(tmp_path / "clon")
        git = ProjectGit(p)
    before = len(revisions(git))
    renamed(p, "C")
    assert git.commit() and "Guardar proyecto" in git.history()
    assert len(revisions(git)) == before + 1 and call(git.root, "status", "--porcelain") == ""
    assert call(git.root, "fsck", "--strict", "--no-dangling") == ""


def test_a_version_has_the_exact_bytes_whatever_the_line_endings_of_git(versioned):
    p, git = versioned
    call(git.root, "config", "core.autocrlf", "true")
    (p.root / ".gitattributes").write_text("* text=auto eol=crlf\n")
    (p.root / "assets").mkdir()
    (p.root / "assets" / "a.svg").write_bytes(b"<svg>\r\n</svg>\r\n")
    assert git.commit()
    content = subprocess.run(["git", "cat-file", "blob", "HEAD:assets/a.svg"], cwd=p.root, capture_output=True, check=True).stdout
    assert content == b"<svg>\r\n</svg>\r\n"


def test_a_link_that_becomes_a_file_is_versioned_as_a_file(versioned):
    p, git = versioned
    image = p.root / "assets" / "a.svg"
    image.parent.mkdir()
    try:
        image.symlink_to("destino")
    except OSError:
        pytest.skip("this account cannot create links")
    call(git.root, "add", "assets")
    call(git.root, "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-m", "enlace")
    image.unlink()
    image.write_text("<svg/>")
    assert git.commit()
    assert call(git.root, "ls-tree", "HEAD", "assets/a.svg").startswith("100644")


def test_loose_objects_are_packed_now_and_then(versioned, monkeypatch):
    p, git = versioned
    monkeypatch.setattr("abscada.git_repository._LOOSE_OBJECTS", -1)
    objects = p.root / ".git" / "objects"
    (objects / "17").mkdir(exist_ok=True)
    (p.root / "suelto.txt").write_text("sin versionar")
    loose = call(git.root, "hash-object", "-w", "suelto.txt").strip()
    renamed(p, "A")
    assert git.commit()
    assert list((objects / "pack").glob("*.pack")) and call(git.root, "cat-file", "-t", loose).strip() == "blob"
    assert call(git.root, "count-objects").startswith("1 ")
    renamed(p, "B")
    assert git.commit() and call(git.root, "fsck", "--strict", "--no-dangling") == "" and len(revisions(git)) == 3


def test_the_passwords_and_private_keys_stay_out_also_for_the_user(versioned):
    p, git = versioned
    for name in ("secrets.json", "pki/own/client.pem", "pki/rejected/x.der", "runtime/a.sqlite3", ".secrets.lock"):
        (p.root / name).parent.mkdir(parents=True, exist_ok=True)
        (p.root / name).write_text("x")
    call(git.root, "add", "-A")
    assert call(git.root, "diff", "--cached", "--name-only") == ""


def test_without_versions_yet_the_dialog_says_so(tmp_path):
    p = project(tmp_path / "p")
    p.save()
    git = ProjectGit(p)
    git.prepare()
    assert git.history() == git.last_changes() == "Todavía no hay versiones"


def test_a_copy_made_with_the_git_of_the_user_has_the_same_bytes(versioned, tmp_path):
    p, git = versioned
    (p.root / "assets").mkdir()
    (p.root / "assets" / "a.svg").write_bytes(b"<svg>\r\n</svg>\n")
    (p.root / "users.json").write_bytes(b'{"version": 1, "users": []}\n')
    assert git.commit()
    call(tmp_path, "clone", "-q", str(p.root), "clon")
    clone = tmp_path / "clon"
    assert contents(clone) == contents(p.root) and call(clone, "status", "--porcelain") == ""
    for name in ("assets/a.svg", "users.json", ".gitignore", ".gitattributes"):
        assert (clone / name).read_bytes() == (p.root / name).read_bytes()
    # With the project open, taking the files out again is not an external change.
    opened = Project.load(clone)
    for name in contents(clone):
        (clone / name).unlink()
    call(clone, "checkout", "--", ".")
    renamed(opened, "Otra")
    assert ProjectGit(opened).commit() and call(clone, "status", "--porcelain") == ""


def test_every_document_is_exempt_from_conversions(versioned):
    from abscada.project_documents import DOCUMENTS, FOLDERS
    p, git = versioned
    names = [document.file for document in DOCUMENTS] + ["project.json", "Ñu.abscada", "assets/a b/c.svg", "pki/trusted/x.der", "users.json",
                                                        ".gitignore", ".gitattributes"]
    names += [f"{getattr(folder, 'folder', folder)}/x y{suffix}" for folder in FOLDERS for suffix in (".json", ".py")]
    found = call(git.root, "check-attr", "-z", "text", "--", *names).split("\0")
    assert dict(zip(found[::3], found[2::3])) == dict.fromkeys(names, "unset")
    # What is not of the project stays as the user has it.
    assert call(git.root, "check-attr", "text", "--", "notas.txt", "docs/a.json").count("unspecified") == 2


def test_a_repository_of_an_older_version_gets_the_rules_and_keeps_those_of_the_user(versioned):
    p, git = versioned
    path = p.root / ".gitattributes"
    path.write_bytes(b"\xef\xbb\xbf*.txt text\r\n/scripts/** text eol=lf")
    renamed(p, "Nueva")
    assert git.commit()
    written = path.read_bytes()
    assert written.startswith(b"\xef\xbb\xbf") and written.endswith(b"*.txt text\r\n/scripts/** text eol=lf")
    attributes = call(git.root, "check-attr", "text", "--", "a.txt", "screens/a.json", "scripts/a.py").splitlines()
    assert [line.rpartition(" ")[2] for line in attributes] == ["set", "unset", "set"]       # the user has the last word
    git.commit()
    assert path.read_bytes() == written


def test_rules_that_are_a_link_or_unreadable_are_left_alone(versioned, tmp_path):
    p, git = versioned
    outside = tmp_path / "ajeno.txt"
    outside.write_text("mio")
    encoded = "*.txt text\n".encode("utf-16")
    (p.root / ".gitattributes").write_bytes(encoded)
    (p.root / ".gitignore").unlink()
    try:
        (p.root / ".gitignore").symlink_to(outside)
    except OSError:
        pytest.skip("this account cannot create links")
    renamed(p, "Nueva")
    assert git.commit()
    assert outside.read_text() == "mio" and (p.root / ".gitattributes").read_bytes() == encoded
