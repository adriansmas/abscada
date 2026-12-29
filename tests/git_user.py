"""Git as the user runs it, outside abSCADA."""
import shutil
import subprocess


def call(root, *args, check=True):
    """Git as the user runs it, in the repository of the project."""
    return subprocess.run(["git", *args], cwd=root, check=check, capture_output=True, text=True, encoding="utf-8").stdout


def delete_repository(root):
    """Git leaves its objects read-only, and Windows does not delete a read-only file."""
    for path in (root / ".git").rglob("*"):
        if path.is_file():
            path.chmod(0o600)
    shutil.rmtree(root / ".git")
