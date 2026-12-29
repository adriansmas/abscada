"""Git as the user runs it, outside abSCADA."""
import subprocess


def call(root, *args, check=True):
    """Git as the user runs it, in the repository of the project."""
    return subprocess.run(["git", *args], cwd=root, check=check, capture_output=True, text=True, encoding="utf-8").stdout
