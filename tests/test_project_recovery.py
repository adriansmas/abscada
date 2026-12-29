"""A project on disk is always a whole revision: the previous one or the next one."""
import errno
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from abscada import durable, project_storage
from abscada.__main__ import main
from abscada.durable import file_lock
from abscada.project import Project
from abscada.project_files import LOCK_FILE
from crash_driver import change, contents, opened, project

DRIVER = Path(__file__).with_name("crash_driver.py")


class Killed(BaseException):
    """The process stops here: nothing in the application handles it."""


@pytest.fixture
def root(tmp_path):
    project(tmp_path / "p").save()
    return tmp_path / "p"


@pytest.fixture
def interrupted(root, monkeypatch):
    """A save killed when its second document was being replaced; (folder, before, after)."""
    before = contents(root)
    p = Project.load(root)
    change(p)
    after = project_storage.documents(p)
    replace, calls = os.replace, []

    def dying(source, target):
        if "new" in Path(source).parts:
            calls.append(target)
            if len(calls) == 2:
                raise Killed
        return replace(source, target)
    monkeypatch.setattr(os, "replace", dying)
    with pytest.raises(Killed):
        p.save()
    monkeypatch.setattr(os, "replace", replace)
    assert contents(root) not in (before, after)
    return root, before, after


def stage(root):
    return next(root.glob(".abscada-save-*/"))


# -- a process that dies -------------------------------------------------------------------------

@pytest.mark.parametrize("action, stride", [("save", 1), ("save_and_fail", 9), ("first_save", 23), ("old_save", 7)])
def test_killed_at_any_step_and_again_while_recovering(tmp_path, action, stride):
    pace = 1 if hasattr(os, "fork") else 5      # without fork each death is a new interpreter
    result = subprocess.run([sys.executable, str(DRIVER), action, str(tmp_path), str(pace), str(stride * pace)],
                            capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    found = json.loads(result.stdout)
    assert set(found["outcomes"]) == {"before", "after"} and found["wrong"] == []
    assert found["steps"] > 30 and found["recoveries"] > 5
    assert found["outcomes"][0] == "before" and found["outcomes"][-1] == ("before" if action == "save_and_fail" else "after")


def test_opening_finishes_the_save(interrupted):
    root, before, after = interrupted
    assert Project.load(root).manifest["name"] == "Nueva"
    assert contents(root) == after and not stage_left(root)


def stage_left(root):
    return list(root.glob(".abscada-save-*"))


def test_saving_again_in_the_same_session_finishes_it_first(interrupted):
    root, before, after = interrupted
    other = project(root)       # another project over the same folder, without having read it
    other.manifest["name"] = "Tercera"
    other.save()
    assert contents(root) == project_storage.documents(other) and not stage_left(root)


@pytest.mark.parametrize("mode", ["--validate", "--runtime", "--headless"])
def test_every_way_of_opening_explains_a_save_that_cannot_be_finished(interrupted, capsys, mode):
    root, _, _ = interrupted
    folder = stage(root)
    (folder / "new" / "variables.json").unlink()
    broken = contents(root)
    with pytest.raises(SystemExit) as stop:
        main([str(root), mode])
    message = capsys.readouterr().err
    assert stop.value.code == 2 and "variables.json" in message and str(folder) in message and "Traceback" not in message
    assert contents(root) == broken and (folder / "commit.json").exists()      # nothing has been touched


def test_a_damaged_copy_is_not_used(interrupted):
    root, _, _ = interrupted
    (stage(root) / "new" / "variables.json").write_text("[]")
    with pytest.raises(ValueError, match="la copia de variables.json o está dañada"):
        Project.load(root)


def test_a_document_edited_after_the_interruption_is_not_overwritten(interrupted):
    root, _, _ = interrupted
    (root / "variables.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="variables.json se ha modificado"):
        Project.load(root)
    assert (root / "variables.json").read_text(encoding="utf-8") == "[]"


@pytest.mark.parametrize("damage", [lambda body: body[:-20], lambda body: body.replace(b"variables.json", b"variablez.json"), lambda body: b""])
def test_a_damaged_journal_stops_the_opening(interrupted, damage):
    root, _, _ = interrupted
    journal = stage(root) / "commit.json"
    journal.write_bytes(damage(journal.read_bytes()))
    with pytest.raises(ValueError, match="diario commit.json"):
        Project.load(root)


def test_a_journal_whose_content_was_altered_is_not_obeyed(interrupted):
    """Well formed and with every copy in place, but it is not what the save wrote."""
    root, _, _ = interrupted
    path = stage(root) / "commit.json"
    written = json.loads(path.read_text(encoding="utf-8"))
    change = next(item for item in written["changes"] if item["before"] and item["after"])
    # Taken literally it would leave the previous content of that document among the new ones.
    change["after"] = change["before"]
    (stage(root) / "new" / change["document"]).write_bytes((stage(root) / "old" / change["document"]).read_bytes())
    path.write_text(json.dumps(written, ensure_ascii=False), encoding="utf-8")
    present = contents(root)
    with pytest.raises(ValueError, match="su diario commit.json"):
        Project.load(root)
    assert contents(root) == present


def test_the_folder_of_a_new_project_is_also_on_the_disk(tmp_path, monkeypatch):
    synced, original = [], project_storage.sync_directory
    monkeypatch.setattr(project_storage, "sync_directory", lambda path: (synced.append(Path(path)), original(path)))
    project(tmp_path / "plantas" / "norte").save()
    assert {tmp_path, tmp_path / "plantas", tmp_path / "plantas" / "norte"} <= set(synced)


def test_the_copies_of_a_save_hardly_lengthen_the_paths(root, monkeypatch):
    """Windows refuses paths of 260 characters: a project that fits must also be able to save."""
    written, original = [], project_storage.write_synced
    monkeypatch.setattr(project_storage, "write_synced", lambda path, data: (written.append(path), original(path, data)))
    p = Project.load(root)
    change(p)
    p.save()
    assert max(len(str(path.relative_to(root))) for path in written) <= 27 + max(map(len, contents(root)))


class Disk:
    """Folders with names created, renamed or deleted that a power cut could still undo: those
    whose folder has not been synchronized since."""

    def __init__(self, monkeypatch, root):
        self.root, self.pending, self.events = root, set(), []
        for name in ("replace", "remove", "write_synced", "sync_directory"):
            monkeypatch.setattr(project_storage, name, self.watched(name, getattr(project_storage, name)))
        mkdir = os.mkdir
        monkeypatch.setattr(os, "mkdir", lambda path, *args, **options: (mkdir(path, *args, **options), self.pending.add(Path(path).parent)))

    def watched(self, name, original):
        def call(*args):
            path = Path(args[-1] if name == "replace" else args[0])
            if name == "sync_directory":
                original(*args)
                self.pending.discard(path)
                return
            inside = path.relative_to(self.root).parts
            kind = "stage" if inside[0].startswith(".abscada-save-") else "document"
            if kind == "document" or path.name in ("commit.json", "rollback.json"):
                self.events.append((name, kind if kind == "document" else path.name, frozenset(self.pending)))
            original(*args)
            self.pending.update({Path(args[0]).parent, path.parent})
        return call

    def before(self, action, what):
        return next(pending for name, target, pending in self.events if (name, target) == (action, what))


@pytest.mark.parametrize("fails", [False, True], ids=["save", "undo"])
def test_each_step_is_on_the_disk_before_the_next_one_relies_on_it(root, monkeypatch, fails):
    disk = Disk(monkeypatch, root)
    p = Project.load(root)
    change(p)
    if fails:
        watched = project_storage.replace

        def in_use(source, target):
            if Path(target).name == "variables.json" and "new" in Path(source).parts:
                raise OSError("in use")
            watched(source, target)
        monkeypatch.setattr(project_storage, "replace", in_use)
        with pytest.raises(OSError):
            p.save()
    else:
        p.save()
    assert disk.before("replace", "commit.json") == frozenset()         # every copy, before the journal that names them
    first = next(pending for name, target, pending in disk.events if target == "document")
    assert first == frozenset()                                         # the journal, before the first document
    if fails:
        undone = [pending for name, target, pending in disk.events if name == "replace" and target == "document"]
        assert len(undone) > 1
    # Every document, before the journal that could finish them goes. Its own copies no longer matter.
    left = disk.before("remove", "rollback.json" if fails else "commit.json")
    assert [path for path in left if ".abscada-save-" not in str(path.relative_to(root))] == []


def test_a_journal_only_reaches_documents_of_the_project(root, tmp_path):
    (tmp_path / "ajeno.json").write_text("mio", encoding="utf-8")
    for name in ("../ajeno.json", "users.json", "screens/../../ajeno.json", "runtime/x.json"):
        folder = root / ".abscada-save-malo"
        folder.mkdir(exist_ok=True)
        digest = project_storage._digest(b"mio")
        journal = project_storage.Journal(folder, project_storage.COMMIT, "malo", "Planta.abscada", {name: (digest, None)})
        (folder / "commit.json").write_bytes(journal.encoded())
        with pytest.raises(ValueError, match="diario"):
            Project.load(root)
    assert (tmp_path / "ajeno.json").read_text(encoding="utf-8") == "mio"


# -- folders of older versions -------------------------------------------------------------------

def test_remnants_of_an_old_version_are_left_alone_once_the_project_was_saved_again(root):
    old = root / ".abscada-save-viejo"
    (old / "backup" / "screens").mkdir(parents=True)
    (old / "backup" / "variables.json").write_text("[]", encoding="utf-8")
    p = Project.load(root)
    p.manifest["name"] = "Otra"
    p.save()
    assert Project.load(root).manifest["name"] == "Otra"
    assert (old / "backup" / "variables.json").exists()


# -- errors while saving -------------------------------------------------------------------------

@pytest.mark.parametrize("full", ["fsync", "replace"])
def test_a_disk_that_starts_failing_at_any_point_keeps_a_whole_revision(tmp_path, monkeypatch, full):
    """Disk full while the copies are written, or a folder that stops accepting changes."""
    original, outcomes = getattr(os, full), []
    for step in range(200):
        root = tmp_path / str(step)
        project(root).save()
        before = contents(root)
        p = Project.load(root)
        change(p)
        calls = []

        def failing(*args, **options):
            calls.append(args)
            if len(calls) > step:
                raise OSError(errno.ENOSPC, "No space left on device")
            return original(*args, **options)
        monkeypatch.setattr(os, full, failing)
        failure = ""
        try:
            p.save()
        except OSError as exc:
            failure = str(exc)
        monkeypatch.setattr(os, full, original)
        result = opened(root)
        if not failure:
            assert result == project_storage.documents(p)
            break
        # If it could not even be undone, the message says so and opening it finishes the job.
        assert result == before or ("Copias recuperables" in failure and result == project_storage.documents(p))
        outcomes.append(result == before)
        assert Project.load(root).manifest["name"] == ("Planta" if result == before else "Nueva")
    assert outcomes and not failure


def test_a_save_that_fails_can_be_repeated_when_the_cause_is_gone(root, monkeypatch):
    p = Project.load(root)
    change(p)
    monkeypatch.setattr(os, "fsync", lambda descriptor: (_ for _ in ()).throw(OSError(errno.ENOSPC, "lleno")))
    with pytest.raises(OSError, match="No se pudo guardar"):
        p.save()
    assert not stage_left(root)
    monkeypatch.undo()
    p.save()
    assert contents(root) == project_storage.documents(p)


# -- folders without write permission ------------------------------------------------------------

def refuse(*args, **options):
    raise PermissionError(errno.EACCES, "Permission denied")


def test_a_read_only_folder_opens_with_the_result_of_the_interrupted_save(interrupted, monkeypatch):
    root, _, after = interrupted
    half = contents(root)
    monkeypatch.setattr(project_storage, "file_lock", refuse)
    p = Project.load(root)
    assert p.disk.revision.files == after and contents(root) == half
    with pytest.raises(OSError, match="No se pudo guardar"):
        p.save()
    monkeypatch.undo()
    assert Project.load(root).disk.revision.files == after == contents(root)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_a_folder_without_write_permission_still_opens(interrupted):
    root, _, after = interrupted
    folders = [root, *(path for path in root.rglob("*") if path.is_dir())]
    for folder in folders:
        folder.chmod(0o555)
    try:
        if os.access(root, os.W_OK):
            pytest.skip("this user ignores permissions")
        assert Project.load(root).disk.revision.files == after
    finally:
        for folder in folders:
            folder.chmod(0o755)


# -- several processes ---------------------------------------------------------------------------

def test_opening_in_the_middle_of_a_save_waits_for_the_whole_revision(root, monkeypatch):
    p = Project.load(root)
    change(p)
    halfway, resume, tried = threading.Event(), threading.Event(), threading.Event()
    replace, lock = os.replace, project_storage.file_lock

    def pausing(source, target):
        replace(source, target)
        if "new" in Path(source).parts and not halfway.is_set():
            halfway.set()
            assert resume.wait(20)

    def watched(*args, **options):
        if threading.current_thread() is not writer:
            tried.set()     # the reader has seen the journal and asks for the lock
        return lock(*args, **options)
    monkeypatch.setattr(os, "replace", pausing)
    monkeypatch.setattr(project_storage, "file_lock", watched)
    writer = threading.Thread(target=p.save)
    writer.start()
    assert halfway.wait(20)
    read = []
    reader = threading.Thread(target=lambda: read.append(Project.load(root)))
    reader.start()
    assert tried.wait(20) and not read
    resume.set()
    writer.join(20); reader.join(20)
    assert read[0].manifest["name"] == "Nueva" and read[0].variables[0]["initial"] == 1.0


def test_a_save_finished_while_reading_is_noticed(root, monkeypatch):
    """The reader has already read one document when another process saves the whole project."""
    writer = Project.load(root)
    change(writer)
    content, done = project_storage._content, []

    def reading(path, name):
        if name == "variables.json" and not done:
            done.append(name)
            writer.save()
        return content(path, name)
    monkeypatch.setattr(project_storage, "_content", reading)
    p = Project.load(root)
    assert (p.manifest["name"], p.variables[0]["initial"]) == ("Nueva", 1.0)


def test_another_process_saving_and_reading_never_sees_a_mix(root, tmp_path):
    script = tmp_path / "escritor.py"
    script.write_text("import sys\nfrom abscada.project import Project\np = Project.load(sys.argv[1])\nprint('listo', flush=True)\n"
                      "for number in range(1, 60):\n    p.manifest['name'] = str(number); p.variables[0]['initial'] = float(number)\n"
                      "    p.save()\n", encoding="utf-8")
    writer = subprocess.Popen([sys.executable, str(script), str(root)], stdout=subprocess.PIPE, text=True)
    assert writer.stdout.readline().strip() == "listo"
    seen = set()
    while writer.poll() is None:
        p = Project.load(root)
        assert p.variables[0]["initial"] == (0.0 if p.manifest["name"] == "Planta" else float(p.manifest["name"]))
        seen.add(p.manifest["name"])
    assert writer.returncode == 0 and Project.load(root).manifest["name"] == "59"


def test_two_processes_cannot_save_at_once(root, monkeypatch):
    p = Project.load(root)
    p.manifest["name"] = "Nueva"
    monkeypatch.setattr(project_storage, "WAIT_SECONDS", 0.1)
    with file_lock(root / LOCK_FILE, transient=True):
        with pytest.raises(ValueError, match="otro guardado en curso"):
            p.save()
        assert Project.load(root).manifest["name"] == "Planta"      # reading does not need the lock
    p.save()
    assert not (root / LOCK_FILE).exists()


def test_the_lock_of_a_dead_process_blocks_nobody(root):
    script = "import os,sys\nfrom abscada.durable import file_lock\nwith file_lock(sys.argv[1], transient=True):\n    os._exit(0)\n"
    subprocess.run([sys.executable, "-c", script, str(root / LOCK_FILE)], check=True)
    assert (root / LOCK_FILE).exists()
    p = Project.load(root)
    p.manifest["name"] = "Nueva"
    p.save()
    assert not (root / LOCK_FILE).exists()


def test_a_transient_lock_is_exclusive_although_its_file_is_deleted(tmp_path):
    path, inside, most = tmp_path / "x.lock", [], []

    def work():
        for _ in range(40):
            with file_lock(path, transient=True):
                inside.append(1); most.append(len(inside)); inside.pop()
    threads = [threading.Thread(target=work) for _ in range(6)]
    for thread in threads: thread.start()
    for thread in threads: thread.join()
    assert max(most) == 1 and len(most) == 240 and not path.exists()


# -- Windows -------------------------------------------------------------------------------------

def test_a_file_in_use_on_windows_is_retried(monkeypatch, tmp_path):
    attempts = []

    def busy(source, target):
        attempts.append(source)
        if len(attempts) < 3:
            raise PermissionError(errno.EACCES, "in use")
    monkeypatch.setattr(durable.os, "name", "nt")
    monkeypatch.setattr(durable.os, "replace", busy)
    monkeypatch.setattr(durable.time, "sleep", lambda seconds: None)
    durable.replace("a", "b")
    monkeypatch.undo()
    assert len(attempts) == 3


def test_a_rename_that_only_changes_the_case_deletes_before_writing(root, monkeypatch):
    p = Project.load(root)
    p.screens["MAYUS"] = p.screens.pop("Mayus")
    order, replace, remove = [], project_storage.replace, project_storage.remove
    monkeypatch.setattr(project_storage, "replace", lambda a, b: (order.append(Path(b).name), replace(a, b)))
    monkeypatch.setattr(project_storage, "remove", lambda a: (order.append(Path(a).name), remove(a)))
    p.save()
    assert order.index("Mayus.json") < order.index("MAYUS.json")
