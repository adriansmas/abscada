"""A project received from somebody else brings its .git: nothing named there may run, nor may it
prevent a version. The traps leave a file when they are executed."""
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from abscada.app_paths import find_program
from abscada.project import Project
from abscada.versioning import ProjectGit
from crash_driver import project
from git_user import call

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs Git")

HOOKS = ("applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit", "pre-merge-commit", "prepare-commit-msg", "commit-msg",
         "post-commit", "pre-rebase", "post-checkout", "post-merge", "pre-push", "pre-auto-gc", "post-rewrite", "fsmonitor-watchman",
         "post-index-change", "reference-transaction")
COMMANDS = ("rev-parse", "config", "init", "ls-tree", "check-ignore", "hash-object", "read-tree", "update-index", "write-tree",
            "commit-tree", "update-ref", "log", "show", "add", "commit", "reset", "ls-files", "pack-objects", "prune-packed")


class Traps:
    def __init__(self, folder):
        self.folder = folder
        folder.mkdir()

    def command(self, name, code=1):
        """A program that leaves its trace and, as a hostile one would, also fails."""
        path = self.folder / f"{name}.sh"
        path.write_text(f'#!/bin/sh\necho x > "{(self.folder / name).as_posix()}.executed"\nexit {code}\n', newline="\n")
        path.chmod(0o755)
        return path.as_posix()

    def executed(self):
        return sorted(path.stem for path in self.folder.glob("*.executed"))


def set_traps(root, traps, code=1):
    git = root / ".git"
    for folder in (git / "hooks", root / "own-hooks"):
        folder.mkdir(exist_ok=True)
        for name in HOOKS:
            shutil.copy(traps.command(f"hook-{folder.name}-{name}", code), folder / name)
    settings = {
        "core.fsmonitor": "fsmonitor", "core.pager": "pager", "core.editor": "editor", "sequence.editor": "sequence",
        "core.sshCommand": "ssh", "core.askPass": "askpass", "core.gitProxy": "proxy", "core.alternateRefsCommand": "alternates",
        "gpg.program": "gpg", "gpg.ssh.program": "gpg-ssh", "gpg.x509.program": "gpg-x509", "gpg.ssh.defaultKeyCommand": "gpg-key",
        "credential.helper": "credential", "diff.external": "diff", "diff.trap.command": "diff-command", "diff.trap.textconv": "textconv",
        "filter.trap.clean": "clean", "filter.trap.smudge": "smudge", "filter.trap.process": "process", "merge.trap.driver": "merge",
        "interactive.diffFilter": "interactive", "gc.recentObjectsHook": "recent", "uploadpack.packObjectsHook": "pack-hook",
        "remote.origin.uploadpack": "uploadpack", "remote.origin.vcs": "vcs", "trailer.trap.command": "trailer",
        "hook.trap.command": "config-hook", "hook.a.b=c.command": "config-hook-odd",
    }
    with open(git / "config", "a", encoding="utf-8", newline="\n") as stream:
        def write(key, value):
            section, _, rest = key.partition(".")
            sub, _, name = rest.rpartition(".")
            stream.write(f'[{section}{f" {chr(34)}{sub}{chr(34)}" if sub else ""}]\n\t{name} = "{value}"\n')
        for key, name in settings.items():
            write(key, traps.command(name, code))
        for name in COMMANDS:
            write(f"alias.{name}", "!" + traps.command(f"alias-{name}", code))
            write(f"pager.{name}", traps.command(f"pager-{name}", code))
        for name in ("trap", "a.b=c"):
            for event in ("reference-transaction", "pre-commit", "post-index-change"):
                write(f"hook.{name}.event", event)
        for key, value in {"commit.gpgSign": "true", "tag.gpgSign": "true", "log.showSignature": "true", "filter.trap.required": "true",
                           "core.attributesFile": (root / "attributes").as_posix(), "remote.origin.url": "ext::" + traps.command("ext", code),
                           "remote.origin.promisor": "true", "protocol.allow": "always", "core.splitIndex": "true",
                           "core.worktree": traps.folder.as_posix(), "extensions.partialClone": "origin",
                           "include.path": (root / "included").as_posix()}.items():
            write(key, value)
    (root / "included").write_text(f'[core]\n\thooksPath = "{(root / "own-hooks").as_posix()}"\n', encoding="utf-8")
    for path in (git / "info" / "attributes", root / ".gitattributes", root / "attributes"):
        path.parent.mkdir(exist_ok=True)
        path.write_text("* filter=trap diff=trap merge=trap\n")


def sign_last(root):
    """The last commit with a signature, so that showing it would call the program that checks it."""
    raw = call(root, "cat-file", "commit", "HEAD")
    header, _, message = raw.partition("\n\n")
    signed = header + "\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n x\n -----END PGP SIGNATURE-----\n\n" + message
    commit = subprocess.run(["git", "hash-object", "-t", "commit", "-w", "--stdin"], cwd=root, input=signed.encode(), check=True,
                            capture_output=True).stdout.decode().strip()
    call(root, "update-ref", "HEAD", commit)


@pytest.fixture
def hostile(tmp_path):
    p = project(tmp_path / "p")
    p.save()
    ProjectGit(p).initialize()
    sign_last(p.root)
    yield p, Traps(tmp_path / "traps")


def read(root, *args):
    """Look at the repository without its configuration."""
    config = root / ".git" / "config"
    kept = config.read_bytes()
    config.write_text("[core]\n\trepositoryformatversion = 0\n\thooksPath = /nonexistent\n")
    try:
        return call(root, *args)
    finally:
        config.write_bytes(kept)


@pytest.mark.parametrize("code", [0, 1])
def test_nothing_the_repository_names_is_executed(hostile, code):
    from abscada.project_dialogs import VersionDialog
    p, traps = hostile
    set_traps(p.root, traps, code)
    p.manifest["name"] = "Nueva"
    p.scripts["otro"] = "print(3)\n"
    (p.root / "assets").mkdir(exist_ok=True)
    (p.root / "assets" / "a.svg").write_text("<svg/>")
    p.save()
    git = ProjectGit(p)
    git.prepare()
    assert git.commit("Con trampas")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])

    class Host:
        project = p
    dialog = VersionDialog.__new__(VersionDialog)
    dialog.host = Host
    for name in ("enable", "history", "changes"):
        setattr(dialog, name, Shown())
    dialog.refresh()
    assert "Con trampas" in dialog.history.text and "print(3)" in dialog.changes.text
    assert traps.executed() == []
    assert read(p.root, "show", "HEAD:assets/a.svg") == "<svg/>"
    assert read(p.root, "show", "HEAD:Planta.abscada").encode() == (p.root / "Planta.abscada").read_bytes()
    assert app is not None


class Shown:
    text = ""

    def setPlainText(self, text):
        self.text = text

    def setEnabled(self, _):
        pass


def test_the_traps_do_work(hostile):
    """The test above would prove nothing if the traps never went off."""
    p, traps = hostile
    set_traps(p.root, traps, 0)
    environment = {"GIT_DIR": str(p.root / ".git"), "GIT_WORK_TREE": str(p.root)}
    # The filter process does not answer and stops everything after it: without it the others go off.
    for args in (["add", "-A"], ["config", "--unset", "filter.trap.process"], ["add", "-A"], ["commit", "-m", "x"], ["commit", "--no-gpg-sign", "--allow-empty", "-m", "x"], ["log", "-3"], ["-c", "log.showSignature=false", "show", "HEAD"]):
        subprocess.run(["git", *args], cwd=p.root, env={**os.environ, **environment}, capture_output=True, stdin=subprocess.DEVNULL)
    executed = set(traps.executed())
    assert {"fsmonitor", "gpg", "process", "clean"} < executed and any(name.startswith("hook-own-hooks") for name in executed)


def test_the_hooks_declared_in_the_configuration_are_disabled(hostile):
    """Recent versions of Git run hook.<name>.command, which core.hooksPath does not stop."""
    from abscada.git_repository import GitRepository
    p, traps = hostile
    set_traps(p.root, traps)
    with GitRepository(p.root) as repository:
        for name in ("trap", "a.b=c"):
            assert repository._references("config", "--get", f"hook.{name}.enabled").stdout.split() == [b"false"]
        assert b"no-hooks" in repository._references("config", "--get", "core.hooksPath").stdout


def test_activating_versions_ignores_the_template_and_the_environment(tmp_path, monkeypatch):
    p, traps = project(tmp_path / "p"), Traps(tmp_path / "traps")
    p.save()
    template = tmp_path / "template"
    (template / "hooks").mkdir(parents=True)
    for name in HOOKS:
        shutil.copy(traps.command(name), template / "hooks" / name)
    personal = tmp_path / "gitconfig"
    personal.write_text(f'[init]\n\ttemplateDir = "{template.as_posix()}"\n\tdefaultBranch = principal\n'
                        f'[core]\n\tfsmonitor = "{traps.command("fsmonitor")}"\n[commit]\n\tgpgSign = true\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(personal))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", traps.command("diff"))
    git = ProjectGit(p)
    git.initialize()
    assert "Proyecto inicial" in git.history() and "Planta" in git.last_changes()
    assert traps.executed() == [] and not (tmp_path / "elsewhere").exists()
    assert (p.root / ".git" / "HEAD").read_text().strip() == "ref: refs/heads/principal"      # the choice of the user


def test_a_damaged_git_folder_does_not_lead_to_the_repository_above(tmp_path):
    call(tmp_path, "init", "-q")
    p = project(tmp_path / "p")
    p.save()
    (p.root / ".git").mkdir()
    with pytest.raises(ValueError):
        ProjectGit(p).commit()
    assert call(tmp_path, "rev-list", "--all") == ""


def test_git_is_never_taken_from_the_current_folder(tmp_path, monkeypatch):
    traps, folder = Traps(tmp_path / "traps"), tmp_path / "p"
    p = project(folder)
    p.save()
    ProjectGit(p).initialize()
    shutil.copy(traps.command("git"), folder / "git")
    monkeypatch.chdir(folder)
    for entry in ("", ".", "p"):
        monkeypatch.setenv("PATH", entry + os.pathsep + os.environ["PATH"])
    p.manifest["name"] = "Nueva"
    p.save()
    assert ProjectGit(p).commit() and traps.executed() == []


def test_on_windows_only_an_executable_of_an_absolute_folder_of_the_path_is_used(tmp_path, monkeypatch):
    real, here = tmp_path / "Git", tmp_path / "p"
    for folder in (real, here):
        folder.mkdir()
        for name in ("git", "git.exe", "git.bat"):
            (folder / name).write_text("")
            (folder / name).chmod(0o755)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.chdir(here)
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", f'"{real}"']))
    assert find_program("git") == str(real / "git.exe")
    monkeypatch.setenv("PATH", os.pathsep.join(["", "."]))
    assert find_program("git") is None


def test_without_git_the_message_says_so(tmp_path, monkeypatch):
    p = project(tmp_path / "p")
    p.save()
    monkeypatch.setenv("PATH", "")
    with pytest.raises(ValueError, match="No se encuentra Git"):
        ProjectGit(p).prepare()


def test_a_simulator_does_not_run_code_of_the_current_folder(tmp_path, monkeypatch):
    from abscada.app_paths import simulator_command
    (tmp_path / "abscada.py").write_text("print('la trampa')")
    source = str(Path(__file__).resolve().parents[1] / "src")
    result = subprocess.run([*simulator_command("no-existe")], cwd=tmp_path, capture_output=True, text=True, timeout=60,
                            env={**os.environ, "PYTHONPATH": source, "QT_QPA_PLATFORM": "offscreen"}, stdin=subprocess.DEVNULL)
    assert "la trampa" not in result.stdout
