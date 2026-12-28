"""Recording files own membership and cadence, independently of screen controls."""
import re
from datetime import datetime, timezone, timedelta
from .i18n import tr
from .structures import PRIMITIVES, path_kind
from .validation import is_reserved


def files(project):
    if "files" in project.historian:
        return project.historian["files"]
    # Compatibility with projects created before recording files existed.
    groups = {}
    for tag in project.historian.get("tags", []):
        cycle = tag.get("interval_ms", 1000)
        key = "legacy_" + str(cycle).replace(".", "_")
        groups.setdefault(key, dict(id=key, name=f"Registro {cycle} ms", interval_ms=cycle, variables=[]))["variables"].append(tag["tag"])
    return list(groups.values())


def migrate(project):
    if "files" not in project.historian:
        project.historian["files"] = files(project)
        project.historian.pop("tags", None)


def assignments(project):
    """Recording file of each recorded tag. A tag is in one file at most."""
    return {tag: file["id"] for file in files(project) for tag in file["variables"]}


def assignment(project, tag):
    """The file of one tag; to ask for many of them, ``assignments`` once."""
    return assignments(project).get(tag, "")


def describe(project, file_id):
    """Where a tag is recorded and how often, for the user."""
    file = next((file for file in files(project) if file["id"] == file_id), None)
    if file is None:
        return tr("Solo tiempo real")
    return tr("{name} · cada {seconds} s", name=file["name"], seconds=f"{file['interval_ms'] / 1000:g}")


def assign(project, tag, file_id):
    migrate(project)
    if file_id and file_id not in {f["id"] for f in files(project)}:
        raise ValueError(tr("Fichero de registro inexistente"))
    if path_kind(project.types, {v["name"]: v["type"] for v in project.variables}, tag) not in PRIMITIVES:
        raise ValueError(tr("Variable inexistente"))
    assign_all(project, {tag: file_id})


def assign_all(project, chosen):
    """``{tag: file identifier, or ""}`` in one go: each tag leaves the file it was in."""
    migrate(project)
    for file in files(project):
        if any(chosen.get(tag, file["id"]) != file["id"] for tag in file["variables"]):
            file["variables"] = [tag for tag in file["variables"] if chosen.get(tag, file["id"]) == file["id"]]
        present = set(file["variables"])
        file["variables"].extend(tag for tag, target in chosen.items() if target == file["id"] and tag not in present)


def path(project, identifier, timestamp=None):
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", identifier):
        raise ValueError(tr("El ID del fichero solo admite letras, números, _ y -"))
    if is_reserved(identifier):
        raise ValueError(tr("Nombre de fichero reservado"))
    directory = project.root / "runtime" / "records" / identifier
    if timestamp is None:
        return directory
    day = datetime.fromtimestamp(timestamp, timezone.utc).date().isoformat()
    return directory / (day + ".sqlite3")


class DailyArchive:
    """One writer per configured file; rotate only at UTC calendar boundaries."""
    def __init__(self, project, identifier):
        self.project, self.identifier = project, identifier
        self.repository = None

    def sample(self, tag, sample, timestamp):
        from .storage import Repository
        target = path(self.project, self.identifier, timestamp)
        if self.repository is None or self.repository.path != target:
            self.close()
            if not target.exists():
                # Publish only after the schema exists, so readers at midnight
                # cannot observe an empty SQLite database during initialization.
                temporary = target.with_suffix(".initializing")
                initialized = Repository(temporary)
                initialized.close()
                temporary.replace(target)
            self.repository = Repository(target)
        self.repository.sample(tag, sample, timestamp)

    def commit(self):
        if self.repository:
            self.repository.connection.commit()

    def close(self):
        if self.repository:
            try:
                self.commit()
            finally:
                self.repository.close()
                self.repository = None

    def prune(self, timestamp, retention_days):
        cutoff = datetime.fromtimestamp(timestamp, timezone.utc) - timedelta(days=retention_days)
        for target in path(self.project, self.identifier).glob("*.sqlite3"):
            try:
                day = datetime.strptime(target.stem, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if day + timedelta(days=1) > cutoff or (self.repository and self.repository.path == target):
                continue
            try:
                target.unlink()
                for suffix in ("-wal", "-shm"):
                    target.with_name(target.name + suffix).unlink(missing_ok=True)
            except OSError:
                # A historical query or backup can hold the file open on Windows.
                # Retention will retry on the next pass.
                continue


def logs(project):
    if "files" not in project.historian:
        return [dict(item, file_id="") for item in project.historian.get("tags", [])]
    return [dict(tag=tag, interval_ms=file["interval_ms"], file_id=file["id"], mode="cyclic")
            for file in files(project) for tag in file["variables"]]
