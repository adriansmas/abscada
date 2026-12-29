"""Recording files own membership and cadence, independently of screen controls."""
import re
import sqlite3
from datetime import datetime, timezone, timedelta
from .i18n import tr
from .storage import Repository, is_damaged
from .structures import PRIMITIVES, path_kind
from .validation import is_reserved


def files(project):
    return project.historian["files"]


def migrate(project):
    """Projects created before recording files existed listed variables in ``tags``, each with its
    interval: one file per interval. Runs on loading; nothing else knows that form."""
    if "files" in project.historian:
        if project.historian.get("tags"):
            raise ValueError(tr("No mezcles files y el formato antiguo tags"))
        project.historian.pop("tags", None)
        return
    groups = {}
    for tag in project.historian.pop("tags", []):
        cycle = tag.get("interval_ms", 1000)
        key = "legacy_" + str(cycle).replace(".", "_")
        groups.setdefault(key, dict(id=key, name=f"Registro {cycle} ms", interval_ms=cycle, variables=[]))["variables"].append(tag["tag"])
    project.historian["files"] = list(groups.values())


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
    if file_id and file_id not in {f["id"] for f in files(project)}:
        raise ValueError(tr("Fichero de registro inexistente"))
    if path_kind(project.types, {v["name"]: v["type"] for v in project.variables}, tag) not in PRIMITIVES:
        raise ValueError(tr("Variable inexistente"))
    assign_all(project, {tag: file_id})


def assign_all(project, chosen):
    """``{tag: file identifier, or ""}`` in one go: each tag leaves the file it was in."""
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
        self.repository, self.day = None, None
        self.damages = []   # (new path, error) of the damaged files set aside, for whoever reports them

    def write(self, items, timestamp, previous=None):
        """Record the ``(tag, sample)`` pairs of one cycle under one timestamp, in one transaction.
        Returns those that the archive cannot hold, ``{tag: reason}``. If the file of the day
        turns out to be damaged it is set aside and the cycle goes to a new one.
        ``previous``: the time of the cycle just before it, or None if there is a hole between."""
        day = int(timestamp // 86400)
        if self.repository is None or day != self.day:
            self.open(timestamp)
            self.day = day
        try:
            return self._record(items, timestamp, previous)
        except sqlite3.DatabaseError as exc:
            if not is_damaged(exc, self.repository.connection):
                raise
            self.repository.replace(exc)
            self.damages.append(self.repository.damage)
            return self._record(items, timestamp, previous)

    def _record(self, items, timestamp, previous):
        with self.repository.connection:
            refused = self.repository.samples(items, timestamp)
            self.repository.cover(timestamp, previous)
            return refused

    def open(self, timestamp):
        target = path(self.project, self.identifier, timestamp)
        self.close()
        if not target.exists():
            # Publish only after the schema exists, so readers at midnight
            # cannot observe an empty SQLite database during initialization.
            temporary = target.with_suffix(".initializing")
            for suffix in ("", "-wal", "-shm"):   # half made, if a previous run was cut here
                temporary.with_name(temporary.name + suffix).unlink(missing_ok=True)
            initialized = Repository(temporary)
            initialized.close()
            temporary.replace(target)
        self.repository = Repository(target, replace_damaged=True)
        if self.repository.damage:
            self.damages.append(self.repository.damage)

    def close(self):
        if self.repository:
            repository, self.repository = self.repository, None
            repository.close()


def prune(project, identifiers, timestamp, retention_days):
    """Delete the expired days of these recording files, also of those no longer configured.
    The day being written never expires: retention is at least one complete day."""
    cutoff = datetime.fromtimestamp(timestamp, timezone.utc) - timedelta(days=retention_days)
    current = {file["id"] for file in files(project)}
    for identifier in identifiers:
        directory = path(project, identifier)
        for target in directory.glob("*.sqlite3"):
            try:
                day = datetime.strptime(target.stem, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if day + timedelta(days=1) > cutoff:
                continue
            try:
                target.unlink()
                for suffix in ("-wal", "-shm"):
                    target.with_name(target.name + suffix).unlink(missing_ok=True)
            except OSError:
                # A historical query or backup can hold the file open on Windows.
                # Retention will retry on the next pass.
                continue
        if identifier not in current:
            try:
                directory.rmdir()   # only when nothing is left in it
            except OSError:
                pass
