"""Kills a real process at every step of a save, of its undoing and of its recovery.

Run as a script by test_project_recovery.py; prints one JSON line with what it found. Each step
is a call that changes the disk (create, sync, rename, delete), and the process dies with
``os._exit`` just before or just after it. A death before a sync also loses half of the file.
"""
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

KILLED = 79
STEPS = ("replace", "unlink", "mkdir", "rmdir", "fsync")


def arm(step, moment):
    """From now on, this process dies at its disk change number ``step``."""
    counter = itertools.count()
    for name in STEPS:
        original = getattr(os, name)

        def call(*args, _name=name, _original=original, **options):
            mine = next(counter) == step
            if mine and moment == "before":
                if _name == "fsync" and os.fstat(args[0]).st_size and not os.path.isdir(f"/proc/self/fd/{args[0]}"):
                    try:
                        os.ftruncate(args[0], os.fstat(args[0]).st_size // 2)
                    except OSError:
                        pass
                os._exit(KILLED)
            try:
                return _original(*args, **options)
            finally:
                if mine:
                    os._exit(KILLED)
        setattr(os, name, call)


def project(root):
    from abscada.project import Project
    return Project(root, dict(schema_version=1, name="Planta", startup_screen="main"), {},
                   [dict(name="V", type="float", initial=0.0)], [],
                   {name: dict(width=100, height=100, elements=[]) for name in ("main", "vieja", "Mayus")}, {},
                   scripts={"tarea": "print(1)\n"}, manifest_file="Planta.abscada")


def change(p):
    """Changed, added and removed documents, an optional one that goes and a change of letter case."""
    p.manifest["name"] = "Nueva"
    p.variables[0]["initial"] = 1.0
    del p.screens["vieja"]
    p.screens["MAYUS"] = p.screens.pop("Mayus")
    p.faceplates["bomba"] = dict(width=10, height=10, elements=[], parameters={})
    p.opcua_server["enabled"] = False


def save(root):
    from abscada.project import Project
    p = Project.load(root)
    change(p)
    p.save()


def save_and_fail(root):
    """A save in which the last document cannot be replaced, so it has to be undone."""
    original = os.replace

    def replace(source, target):
        if Path(target).name == "variables.json" and "new" in Path(source).parts:
            raise OSError("in use")
        return original(source, target)
    os.replace = replace
    try:
        save(root)
    except OSError:
        pass


def first_save(root):
    project(root).save()


def old_save(root):
    """The save of 0.5.0b5, without a journal, step by step."""
    from abscada.project import Project
    from abscada.project_documents import documents, on_disk
    p = Project.load(root)
    change(p)
    content = documents(p)
    previous = {name: Path(entry.path).read_bytes() for name, entry in on_disk(root, p.manifest_file).items()}
    changed = sorted((n for n in content.keys() | previous.keys() if content.get(n) != previous.get(n)), key=lambda n: (n in content, n))
    stage = Path(tempfile.mkdtemp(prefix=".abscada-save-", dir=root))
    for name in changed:
        for folder, data in ((stage / "backup", previous.get(name)), (stage, content.get(name))):
            if data is not None:
                (folder / name).parent.mkdir(parents=True, exist_ok=True)
                with open(folder / name, "wb") as stream:
                    stream.write(data); stream.flush(); os.fsync(stream.fileno())
    for name in changed:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        if name in content:
            os.replace(stage / name, root / name)
        else:
            (root / name).unlink()
    shutil.rmtree(stage)


def recover(root):
    from abscada.project_storage import read_project
    read_project(root)


ACTIONS = {action.__name__: action for action in (save, save_and_fail, first_save, old_save, recover)}


def die(action, root, step, moment):
    """True if a process running ``action`` died at that step; False if it got to the end."""
    if hasattr(os, "fork"):
        child = os.fork()
        if not child:
            try:
                arm(step, moment)
                ACTIONS[action](root)
                os._exit(0)
            except BaseException:
                import traceback
                traceback.print_exc()
                os._exit(1)
        code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    else:
        code = subprocess.run([sys.executable, __file__, "child", action, str(root), str(step), moment]).returncode
    assert code in (0, KILLED), code
    return code == KILLED


def contents(root):
    from abscada.project_documents import on_disk
    return {name: Path(entry.path).read_bytes() for name, entry in on_disk(root, "Planta.abscada").items()}


def published(root):
    return [path for name in ("commit.json", "rollback.json") for path in root.glob(".abscada-save-*/" + name)]


def opened(root, tidy=True):
    """What the project is when opened, checking that the folder ends the same way and that the
    next save leaves nothing behind (an old version's copies are kept if they were not needed)."""
    from abscada.project import Project
    from abscada.project_storage import read_project
    revision = read_project(root)
    assert revision.files == contents(root)
    assert not published(root)
    Project.load(root).save()
    assert contents(root) == revision.files and not (tidy and list(root.glob(".abscada*")))
    return revision.files


def main(action, work, pace, stride):
    """``pace``: steps of the action skipped each time; ``stride``: the same for its recovery."""
    work = Path(work)
    start, end, crashed, trial = work / "start", work / "end", work / "crashed", work / "trial"
    if action != "first_save":
        project(start).save()
        shutil.copytree(start, end)
        save(end)
    else:
        start.mkdir()
        first_save(end)
    versions = {"before": contents(start), "after": contents(end)}
    assert versions["before"] != versions["after"]
    seen, recoveries, wrong = [], 0, []
    for step in itertools.count(0, pace):
        for moment in ("before", "after"):
            shutil.rmtree(crashed, ignore_errors=True)
            shutil.copytree(start, crashed)
            finished = not die(action, crashed, step, moment)
            # Killed again at every step of its recovery, always from the same crashed folder.
            decided = published(crashed) or action == "old_save"
            shutil.copytree(crashed, trial)
            try:
                outcome = next((name for name, files in versions.items() if files == opened(trial, action != "old_save")), "mixed")
            except ValueError as exc:
                # A new project killed before its first save was decided: there is still no project.
                outcome = "before" if action == "first_save" and not contents(trial) else str(exc)
            shutil.rmtree(trial)
            seen.append(outcome)
            for second in itertools.count(0, stride) if decided and not finished else ():
                shutil.copytree(crashed, trial)
                died = die("recover", trial, second, "before") and die("recover", trial, 0, "after") or \
                    die("recover", trial, second, "after")
                result = opened(trial, action != "old_save")
                shutil.rmtree(trial)
                recoveries += 1
                if result != versions.get(outcome):
                    wrong.append([step, moment, second])
                if not died:
                    break
        if finished:
            break
    print(json.dumps(dict(steps=step, outcomes=seen, recoveries=recoveries, wrong=wrong)))


if __name__ == "__main__":
    if sys.argv[1] == "child":
        arm(int(sys.argv[4]), sys.argv[5])
        ACTIONS[sys.argv[2]](Path(sys.argv[3]))
    else:
        main(sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
