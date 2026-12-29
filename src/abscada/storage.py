"""SQLite operational repository. One owner writes; queries use separate connections."""
import heapq
import json
import logging
import math
import os
import shutil
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from .i18n import tr
from .values import clean_text

log = logging.getLogger("abscada.archive")

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples(
 id INTEGER PRIMARY KEY, tag TEXT NOT NULL, recorded_at REAL NOT NULL,
 source_at REAL NOT NULL, value TEXT NOT NULL, numeric REAL, quality TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS sample_tag_time ON samples(tag,recorded_at);
CREATE INDEX IF NOT EXISTS sample_time ON samples(recorded_at);
CREATE TABLE IF NOT EXISTS recording_spans(
 id INTEGER PRIMARY KEY, started_at REAL NOT NULL, ended_at REAL NOT NULL, follows REAL);
CREATE TABLE IF NOT EXISTS recording_sources(
 tag TEXT NOT NULL, file_id TEXT NOT NULL, PRIMARY KEY(tag,file_id));
CREATE TABLE IF NOT EXISTS alarm_instances(
 id INTEGER PRIMARY KEY, alarm_id TEXT NOT NULL, message TEXT NOT NULL,
 category TEXT NOT NULL, priority INTEGER NOT NULL, tag TEXT NOT NULL,
 entered_at REAL NOT NULL, returned_at REAL, ack_at REAL, ack_by TEXT,
 ack_required INTEGER NOT NULL, value TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS alarm_time ON alarm_instances(entered_at);
CREATE INDEX IF NOT EXISTS alarm_pending ON alarm_instances(returned_at,ack_at);
CREATE INDEX IF NOT EXISTS alarm_open ON alarm_instances(priority,entered_at)
 WHERE returned_at IS NULL OR (ack_required=1 AND ack_at IS NULL);
CREATE TABLE IF NOT EXISTS alarm_events(
 id INTEGER PRIMARY KEY, instance_id INTEGER NOT NULL REFERENCES alarm_instances(id),
 event TEXT NOT NULL, timestamp REAL NOT NULL, actor TEXT NOT NULL, comment TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS alarm_event_time ON alarm_events(timestamp);
CREATE TABLE IF NOT EXISTS audit(
 id INTEGER PRIMARY KEY, timestamp REAL NOT NULL, action TEXT NOT NULL,
 target TEXT NOT NULL, actor TEXT NOT NULL, detail TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS audit_time ON audit(timestamp);
CREATE TABLE IF NOT EXISTS clock(
 id INTEGER PRIMARY KEY CHECK(id=1), seen_at REAL NOT NULL, held_at REAL);
PRAGMA user_version=1;
"""


SAMPLE_COLUMNS = "samples(tag,recorded_at,source_at,value,numeric,quality)"
# Rows per statement. Measured with busy threads: 1000 take a third of the time of 150, and more
# gain little. SQLite accepts 32766 parameters since 3.32 (Python 3.11 brings a later one).
ROWS_PER_STATEMENT = 1000
EVENT_COLUMNS = "alarm_events(instance_id,event,timestamp,actor,comment)"

# Longest action, target, actor and detail of an audit line; the last two also limit the operator
# and the comment of an acknowledgement. Anyone who can reach the login can cause a line.
AUDIT_LIMITS = (64, 512, 128, 2000)
# Lines kept of each action, besides the days. Whatever repeats without end (failed logins, an order
# in a loop) only pushes out its own old lines, never those of other actions. The orders of scripts
# are counted apart: they never push out those that people gave.
AUDIT_ROWS = 1_000_000


def audit_row(action, target, actor="", detail=""):
    return tuple(clean_text(text, limit) for text, limit in zip((action, target, actor, detail), AUDIT_LIMITS))


def insert_rows(connection, table, rows):
    """Insert many rows with few statements. sqlite3 releases the interpreter lock at each row
    it steps through, also in ``executemany``; with the acquisition threads busy, getting it
    back can take milliseconds. One statement per block pays that once per block."""
    if not rows:
        return
    row = "(" + ",".join("?" * len(rows[0])) + ")"
    size = min(ROWS_PER_STATEMENT, 32766 // len(rows[0]))
    for start in range(0, len(rows), size):
        block = rows[start:start+size]
        connection.execute(f"INSERT INTO {table} VALUES" + ",".join([row] * len(block)),
                           [value for values in block for value in values])


# In archives from before recording_spans, a separation this many times longer than the ones next
# to it is a hole. One missed period alone (2) cannot be told from one that was recorded late.
OLD_HOLE = 2.5


def join_spans(spans):
    """``[(start, end)]`` without holes in between, from the ``ArchiveReader.spans`` of all the
    files of a variable: each day is another file, and recording goes on from one to the next."""
    result, ends, guessed = [], {}, []
    for start, end, follows, cadence in sorted(spans, key=lambda span: span[:2]):
        if follows == start:      # guessed from the samples of an old archive
            known = [c for c in (cadence, guessed[-1][2] if guessed else None) if c is not None]
            if guessed and known and start - guessed[-1][1] <= OLD_HOLE * min(known):
                guessed[-1] = [guessed[-1][0], max(end, guessed[-1][1]), cadence or guessed[-1][2]]
            else:
                guessed.append([start, end, cadence])
        elif follows is not None and follows in ends:
            index = ends.pop(follows)
            result[index] = (result[index][0], end)
            ends[end] = index
        else:
            ends[end] = len(result)
            result.append((start, end))
    return sorted(result + [(start, end) for start, end, _ in guessed])


def mark_holes(rows, spans):
    """Put ``lost`` in each of the ordered ``rows`` that no span joins to the previous one:
    between the two nothing was recorded, and nobody knows what the variable did."""
    reached, number = float("-inf"), 0      # how far the spans that hold the previous row go
    for previous, row in zip(rows, rows[1:]):
        while number < len(spans) and spans[number][0] <= previous["recorded_at"]:
            reached = max(reached, spans[number][1])
            number += 1
        if reached < row["recorded_at"]:
            row["lost"] = True
    return rows


_json = json.JSONEncoder(ensure_ascii=False).encode


def encode_value(value):
    """The value as the JSON text of the archive."""
    # str and repr give the same text as JSON for these two, several times faster.
    if type(value) is int:
        return str(value)
    if type(value) is float and math.isfinite(value):
        return repr(value)
    return _json(value)


def sample_row(tag, sample, now):
    """The columns of a sample, or ValueError if the archive cannot hold it."""
    value = sample.value
    try:
        text = encode_value(value)
        if not text.isascii():
            text.encode("utf-8")
        return (tag, now, sample.timestamp, text,
                float(value) if isinstance(value, (bool, int, float)) else None, sample.quality)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(clean_text(exc, 200)) from None


class Damaged(sqlite3.DatabaseError):
    """The file is not a sound database."""


def is_damaged(exc, connection=None):
    """Whether ``exc`` says that the file itself is damaged. Locked, full, read-only, without
    permission or out of reach are not: waiting or giving room solves those, and nothing must be
    set aside. ``connection`` settles what the error alone does not tell."""
    if isinstance(exc, Damaged):
        return True
    if not isinstance(exc, sqlite3.DatabaseError):
        return False
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None and code & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
        return True
    if connection is None or code is not None and code & 0xFF not in (
            sqlite3.SQLITE_ERROR, sqlite3.SQLITE_CONSTRAINT, sqlite3.SQLITE_MISMATCH):
        return False
    return not _sound(connection)


def _sound(connection):
    try:
        return connection.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
    except sqlite3.DatabaseError as exc:
        return not is_damaged(exc)


def _beside(path, suffix):
    return path.with_name(path.name + suffix)


def set_aside(path, connection=None):
    """Move a damaged database, with its -wal and -shm, to «<name>.damaged-<UTC date>»: nothing is
    deleted, and SQLite can still open the three under their new name. Its new path."""
    stamp = base = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    number = 1
    while any(_beside(path, f".damaged-{stamp}{suffix}").exists() for suffix in ("", "-wal", "-shm")):
        number += 1
        stamp = f"{base}-{number}"
    aside = _beside(path, f".damaged-{stamp}")
    if connection is not None:
        # Closing the last connection takes what the -wal holds to the file and deletes it: a copy first.
        for suffix in ("-wal", "-shm"):
            try:
                shutil.copyfile(_beside(path, suffix), _beside(aside, suffix))
            except OSError:
                pass   # there is none, or Windows keeps it locked; SQLite can rebuild the -shm
        connection.close()
    # The main file goes last: while it is here the damage is found again and this is finished.
    for suffix in ("-wal", "-shm", ""):
        source = _beside(path, suffix)
        for attempt in range(20):
            try:
                if source.exists():
                    os.replace(source, _beside(aside, suffix))
                break
            except PermissionError:   # on Windows, while a viewer or an antivirus has it open
                if attempt == 19:
                    raise
                time.sleep(0.1)
    log.error("Base de datos dañada: %s se aparta en %s", path, aside.name)
    return aside


def database_path(project):
    return project.root / "runtime" / "scada.sqlite3"


class ProjectSampleReader:
    """Read current and retired recording files; retain access to legacy history."""
    # One trend query reads several curves: the folders are listed and the recording catalog
    # read once for all of them, not once per curve.
    CACHE_SECONDS = 0.5

    def __init__(self, project):
        self.project = project
        self._layout, self._layout_until = None, 0.0

    def _files(self):
        if self._layout is None or time.monotonic() >= self._layout_until:
            directory = self.project.root / "runtime" / "records"
            catalog = ArchiveReader(database_path(self.project))
            has_catalog = catalog.query("SELECT name FROM sqlite_master WHERE type='table' AND name='recording_sources'")
            sources = catalog.query("SELECT tag,file_id FROM recording_sources") if has_catalog else []
            self._layout = (sorted(directory.glob("*.sqlite3")), sorted(directory.glob("*/*.sqlite3")), sources)
            self._layout_until = time.monotonic() + self.CACHE_SECONDS
        return self._layout

    def _read(self, method, tag, start, end, limit):
        """The rows of ``tag`` and the spans in which it was being recorded (``ArchiveReader.spans``)."""
        legacy, daily, sources = self._files()
        paths = [database_path(self.project)] + legacy
        first = datetime.fromtimestamp(start, timezone.utc).date().isoformat()
        last = datetime.fromtimestamp(end, timezone.utc).date().isoformat()
        known = {s["file_id"] for s in sources}
        relevant = {s["file_id"] for s in sources if s["tag"] == tag}
        # Unknown directories are legacy/unmanaged archives: retain access to them.
        paths.extend(p for p in daily
                     if first <= p.stem <= last and (p.parent.name in relevant or p.parent.name not in known))
        rows, spans = [], []
        budget = max(20, limit // max(1, len(paths)))
        for path in paths:
            reader = ArchiveReader(path)
            rows.extend(reader.samples(tag, start, end, budget) if method == "samples" else reader.raw_samples(tag, start, end))
            spans.extend(reader.spans(tag, start, end))   # after its rows: it goes on meanwhile
            if method == "raw_samples" and len(rows) > limit:
                # Visit every archive: legacy/current files may overlap in time.
                rows = heapq.nsmallest(limit, rows, key=lambda row: row['recorded_at'])
        rows.sort(key=lambda row: row["recorded_at"])
        return rows, spans

    def samples(self, tag, start, end, limit=5000):
        return self._history("samples", tag, start, end, limit)

    def raw_samples(self, tag, start, end, limit=100001):
        return self._history("raw_samples", tag, start, end, limit)

    def _history(self, method, tag, start, end, limit):
        """The samples of ``tag`` and of the names it had before a rename, under its current name.
        The first one after each hole of the recording has ``lost``."""
        from .variable_references import former_periods
        older = former_periods(self.project, tag)
        rows, spans = self._read(method, tag, start, end, limit)
        for name, until in older:
            # Only what was recorded under that name before the rename.
            before, held = self._read(method, name, start, min(end, until), limit)
            rows.extend(dict(row, tag=tag) for row in before if row["recorded_at"] < until)
            spans.extend(held)
        if older:
            rows.sort(key=lambda row: row["recorded_at"])
        rows = rows[:limit] if method == "raw_samples" else reduce_rows(rows, start, end, limit)
        # After choosing: a hole stays between the rows that are left, whichever they are.
        return mark_holes(rows, join_spans(spans))


def reduce_rows(rows, start, end, limit):
    """At most about ``limit`` of the ordered ``rows``: from each interval the first, the last,
    the lowest and highest good values and the first one without valid data. The same choice
    as ``ArchiveReader._samples``, for rows that come from several files."""
    if len(rows) <= limit:
        return rows
    count = max(1, limit // 5)
    buckets = {}
    for index, row in enumerate(rows):
        bucket = min(count-1, int((row["recorded_at"]-start)/max(end-start, 0.001)*count))
        buckets.setdefault(bucket, []).append(index)
    chosen = set()
    for bucket in buckets.values():
        chosen.update((bucket[0], bucket[-1]))
        good = [i for i in bucket if rows[i]["quality"] == "good" and rows[i]["numeric"] is not None]
        if good:
            chosen.update((min(good, key=lambda i: rows[i]["numeric"]), max(good, key=lambda i: rows[i]["numeric"])))
        invalid = next((i for i in bucket if rows[i]["quality"] != "good"), None)
        if invalid is not None:
            chosen.add(invalid)
    return [rows[i] for i in sorted(chosen)]


class RuntimeLease:
    """Cross-process advisory lock, automatically released after a crash."""
    def __init__(self, path):
        self.path, self.file = Path(path), None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open("a+b")
        self.file.seek(0, 2)
        if not self.file.tell():
            self.file.write(b"0"); self.file.flush()
        self.file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close(); self.file = None
            raise RuntimeError(tr("Ya existe un runtime registrando este proyecto")) from exc

    def close(self):
        if self.file:
            self.file.close(); self.file = None


class Repository:
    def __init__(self, path, replace_damaged=False):
        """``replace_damaged``: a damaged file is set aside and a new one started, instead of
        failing. ``damage`` then tells the last one: (its new path, the error)."""
        self.path = Path(path)
        self.connection, self.damage = None, None
        self.last_instance = 0     # highest occurrence id used: a new file goes on from it
        try:
            self._connect()
        except Exception as exc:
            if not (replace_damaged and is_damaged(exc, self.connection)):
                self.close()
                raise
            self.replace(exc)

    def replace(self, exc):
        """Set the damaged file aside and go on with a new one."""
        connection, self.connection = self.connection, None
        self.damage = (set_aside(self.path, connection), clean_text(exc, 200))
        self._connect()

    def reopen(self):
        """Connect again if a replacement was left halfway."""
        if self.connection is None:
            self._connect()

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        wal = _beside(self.path, "-wal")
        if wal.exists() and wal.stat().st_size and not (self.path.exists() and self.path.stat().st_size):
            # SQLite would take it for a new database and delete the -wal, with what it still holds.
            raise Damaged(tr("Falta la base de datos de {name}", name=wal.name))
        self.connection = sqlite3.connect(self.path, timeout=5)
        self.connection.row_factory = sqlite3.Row
        version = self.connection.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            if not _sound(self.connection):
                raise Damaged(tr("Cabecera de la base de datos dañada"))
            raise ValueError(tr("Versión de base de datos no soportada"))
        if not self.connection.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
            # New file: pruning gives the space back little by little (incremental_vacuum).
            self.connection.execute("PRAGMA auto_vacuum=INCREMENTAL")
        self.connection.execute("PRAGMA journal_mode=WAL")
        # With WAL, NORMAL still protects the file against corruption; a power cut can only
        # lose the last commits (at most a fraction of a second of samples), and it avoids
        # several disk syncs per second.
        self.connection.execute("PRAGMA synchronous=NORMAL")
        # Each variable has its own place in the index: with 1000 of them, a cycle touches 1000 pages
        # and the usual 2 MB made it read them again, slower the more the file grows in the day.
        self.connection.execute("PRAGMA cache_size=-32000")   # KB, only if they are used
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.executescript(SCHEMA)

    def close(self):
        if self.connection is not None:
            self.connection.close()

    def sample(self, tag, sample, now):
        self.samples([(tag, sample)], now)

    def samples(self, items, now):
        """Record ``(tag, sample)`` pairs at ``now``. One that the archive cannot hold does not
        stop the others: a row without value and of bad quality marks its hole. Returns those,
        ``{tag: reason}``."""
        rows, refused = [], {}
        for tag, sample in items:
            try:
                rows.append(sample_row(tag, sample, now))
            except ValueError as exc:
                refused[tag] = str(exc)
                rows.append((tag, now, sample.timestamp, "null", None, "bad"))
        insert_rows(self.connection, SAMPLE_COLUMNS, rows)
        return refused

    def cover(self, now, previous):
        """Note that the cycle of ``now`` is recorded and comes right after the one of
        ``previous`` (None: after a hole). It goes in the transaction of its samples, so the file
        always tells until when it was being recorded, also if the computer is cut off."""
        run = self.connection.execute
        if previous is None or not run("UPDATE recording_spans SET ended_at=? WHERE id=(SELECT max(id) FROM recording_spans) AND ended_at=?",
                                       (now, previous)).rowcount:
            run("INSERT INTO recording_spans(started_at,ended_at,follows) VALUES(?,?,?)", (now, now, previous))

    def record(self, events):
        """Write ``(event, occurrence)`` alarm events in order; new occurrences receive their row
        id, and one that already has it (its file was damaged) keeps it."""
        run = self.connection.execute
        self.last_instance = max(self.last_instance, run("SELECT coalesce(max(id),0) FROM alarm_instances").fetchone()[0])
        incoming, returned, acknowledged, notes = [], [], [], []
        for event, occurrence in events:
            alarm = occurrence.alarm
            if event == "incoming":
                if occurrence.id is None:
                    # Kept if this transaction fails and is tried again.
                    self.last_instance += 1
                    occurrence.id = self.last_instance
                message = alarm["message"]
                texts = (alarm["id"], json.dumps(message, ensure_ascii=False) if isinstance(message, dict) else message, alarm["category"])
                incoming.append((occurrence.id, *(clean_text(text, 65_536) for text in texts), alarm.get("priority", 500),
                                 alarm["tag"], occurrence.entered_at, occurrence.ack_required, json.dumps(occurrence.value)))
                notes.append((occurrence.id, event, occurrence.entered_at, "", ""))
            elif event == "ack":
                acknowledged.append((*occurrence.acknowledged, occurrence.id))
                notes.append((occurrence.id, event, *occurrence.acknowledged, ""))
            else:
                returned.append((occurrence.id, occurrence.returned_at))
                notes.append((occurrence.id, event, occurrence.returned_at, "", ""))
        insert_rows(self.connection, "alarm_instances(id,alarm_id,message,category,priority,tag,entered_at,ack_required,value)", incoming)
        for start in range(0, len(returned), 400):
            block = returned[start:start+400]
            run("UPDATE alarm_instances SET returned_at=r.column2 FROM (VALUES " + ",".join(["(?,?)"] * len(block)) +  # nosec B608  # fixed text, values bound
                ") AS r WHERE id=r.column1 AND returned_at IS NULL", [value for pair in block for value in pair])
        for values in acknowledged:
            run("UPDATE alarm_instances SET ack_at=?,ack_by=? WHERE id=?", values)
        insert_rows(self.connection, EVENT_COLUMNS, notes)

    def retire(self, alarm_ids, now):
        """Close the active occurrences of alarms that are no longer defined (``alarm_ids``: those that are)."""
        for row in self.connection.execute("SELECT id,alarm_id,entered_at FROM alarm_instances WHERE returned_at IS NULL").fetchall():
            if row["alarm_id"] not in alarm_ids:
                at = max(now, row["entered_at"])   # the clock may have been put back
                self.connection.execute("UPDATE alarm_instances SET returned_at=? WHERE id=?", (at, row["id"]))
                self.event(row["id"], "disabled", at, comment=tr("Definición retirada o deshabilitada"))

    def event(self, instance, event, now, actor="", comment=""):
        insert_rows(self.connection, EVENT_COLUMNS, [(instance, event, now, actor, comment)])

    def acknowledge(self, instances, now, actor, comment=""):
        if not actor.strip():
            raise ValueError(tr("El reconocimiento necesita un operador"))
        actor, comment = clean_text(actor, AUDIT_LIMITS[2]), clean_text(comment, AUDIT_LIMITS[3])
        changed = 0
        for instance in set(instances):
            row = self.connection.execute("SELECT entered_at FROM alarm_instances WHERE id=? AND ack_at IS NULL AND ack_required=1", (instance,)).fetchone()
            if row:
                at = max(now, row["entered_at"])   # the clock may have been put back
                self.connection.execute("UPDATE alarm_instances SET ack_at=?,ack_by=? WHERE id=?", (at, actor, instance))
                self.event(instance, "ack", at, actor, comment); changed += 1
        return changed

    def open_occurrences(self):
        """Occurrences still active or waiting for an acknowledgement."""
        self.last_instance = max(self.last_instance, self.connection.execute("SELECT coalesce(max(id),0) FROM alarm_instances").fetchone()[0])
        return [dict(row) for row in self.connection.execute(
            "SELECT * FROM alarm_instances WHERE returned_at IS NULL OR (ack_required=1 AND ack_at IS NULL)")]

    def audit(self, now, action, target, actor="", detail=""):
        self.audits([(now, *audit_row(action, target, actor, detail))])

    def audits(self, rows):
        insert_rows(self.connection, "audit(timestamp,action,target,actor,detail)", rows)

    def clock(self):
        """``(seen_at, held_at)``: the last wall clock this file knows of, and since when expired
        data is kept because it did not fit with it. None: not known."""
        row = self.connection.execute("SELECT seen_at,held_at FROM clock").fetchone()
        if row:
            return tuple(row)
        # A file from before this was noted: by its last line.
        row = self.connection.execute("SELECT timestamp FROM audit ORDER BY id DESC LIMIT 1").fetchone()
        return (row["timestamp"] if row else None), None

    def set_clock(self, seen_at, held_at):
        self.connection.execute("INSERT OR REPLACE INTO clock(id,seen_at,held_at) VALUES(1,?,?)", (seen_at, held_at))

    def trim_audit(self):
        """Keep the last AUDIT_ROWS lines of each action, scripts apart. ``{action: lines deleted}``."""
        run = self.connection.execute
        first, last = run("SELECT coalesce(min(id),0),coalesce(max(id),0) FROM audit").fetchone()
        if last - first < AUDIT_ROWS:
            return {}
        trimmed = {}
        for action, script, count in run("SELECT action,detail LIKE 'script:%' AS script,count(*) FROM audit GROUP BY action,script").fetchall():
            if count > AUDIT_ROWS:
                trimmed[f"{action} (script)" if script else action] = run(
                    "DELETE FROM audit WHERE id IN (SELECT id FROM audit WHERE action=? AND (detail LIKE 'script:%')=? ORDER BY id LIMIT ?)",
                                      (action, script, count - AUDIT_ROWS)).rowcount
        return trimmed

    def prune(self, now, sample_days, alarm_days):
        self.connection.execute("DELETE FROM samples WHERE recorded_at<?", (now-sample_days*86400,))
        cutoff = now-alarm_days*86400
        eligible = "returned_at<? AND (ack_required=0 OR ack_at IS NOT NULL)"
        self.connection.execute(f"DELETE FROM alarm_events WHERE instance_id IN (SELECT id FROM alarm_instances WHERE {eligible})", (cutoff,))  # nosec B608  # fixed text, values bound
        self.connection.execute(f"DELETE FROM alarm_instances WHERE {eligible}", (cutoff,))  # nosec B608  # fixed text, values bound
        self.connection.execute("DELETE FROM audit WHERE timestamp<?", (cutoff,))
        self.connection.commit()
        self.connection.execute("PRAGMA incremental_vacuum(2000)").fetchall()


class ArchiveReader:
    def __init__(self, path):
        self.path = Path(path)

    def query(self, sql, values=()):
        return self.queries(lambda run: run(sql, values))

    def queries(self, body):
        """Run ``body(run)`` on one read-only connection; ``run(sql, values)`` returns rows."""
        if not self.path.exists():
            return []
        try:
            connection = sqlite3.connect(self.path.as_uri()+"?mode=ro", uri=True, timeout=2)
        except sqlite3.OperationalError:
            if not self.path.exists():
                return []
            raise
        try:
            if not connection.execute("PRAGMA user_version").fetchone()[0]:
                return []   # it is being created: the version is the last thing written
            connection.row_factory = sqlite3.Row
            return body(lambda sql, values=(): [dict(row) for row in connection.execute(sql, values)])
        finally:
            connection.close()

    def backup(self, destination):
        """Use SQLite's online backup API: copying the .db file would miss WAL data."""
        import tempfile
        target = Path(destination).resolve()
        if target == self.path.resolve() or not self.path.exists():
            raise ValueError(tr("Selecciona otro archivo; el archivo operativo debe existir"))
        handle, temporary = tempfile.mkstemp(suffix=".sqlite3", dir=target.parent)
        os.close(handle)
        source, output = None, None
        try:
            source = sqlite3.connect(self.path.as_uri()+"?mode=ro", uri=True, timeout=5)
            output = sqlite3.connect(temporary)
            source.backup(output)
            output.close(); output = None
            os.replace(temporary, target)
        finally:
            if source:
                source.close()
            if output:
                output.close()
            Path(temporary).unlink(missing_ok=True)

    def alarms(self, mode="pending", categories=(), min_priority=1, start=0, end=1e20, limit=2000):
        conditions = {"pending": "(a.returned_at IS NULL OR (a.ack_required=1 AND a.ack_at IS NULL))",
                      "active": "a.returned_at IS NULL", "history": "1=1", "events": "1=1"}
        condition = conditions[mode] + " AND a.priority>=?"
        args = [min_priority]
        if categories:
            condition += " AND a.category IN ("+",".join("?" for _ in categories)+")"
            args.extend(categories)
        if mode == "events":
            sql = "SELECT a.*,e.id AS event_id,e.event,e.timestamp,e.actor,e.comment FROM alarm_events e JOIN alarm_instances a ON a.id=e.instance_id WHERE "
            condition += " AND e.timestamp BETWEEN ? AND ?"
            order = "e.timestamp DESC,e.id DESC"
        else:
            sql = "SELECT a.* FROM alarm_instances a WHERE "
            if mode == "history":
                condition += " AND a.entered_at BETWEEN ? AND ?"
            else:
                start, end = 0, 1e20
                condition += " AND a.entered_at BETWEEN ? AND ?"
            order = "a.priority DESC,a.entered_at DESC" if mode != "history" else "a.entered_at DESC,a.id DESC"
        args.extend([start, end, limit])
        return self.query(sql+condition+" ORDER BY "+order+" LIMIT ?", args)

    def samples(self, tag, start, end, limit=5000):
        return self.queries(lambda run: self._samples(run, tag, start, end, limit))

    @staticmethod
    def _samples(run, tag, start, end, limit):
        # Bucket extrema retain spikes while bounding the amount sent to Qt. Only good values
        # compete for them; the first invalid row of the bucket keeps the cut of the curve.
        counts = run("SELECT count(*) AS n FROM samples WHERE tag=? AND recorded_at BETWEEN ? AND ?", (tag, start, end))
        count = counts[0]["n"] if counts else 0
        if count <= limit:
            return run("SELECT * FROM samples WHERE tag=? AND recorded_at BETWEEN ? AND ? ORDER BY recorded_at,id", (tag, start, end))
        width = max((end-start)/max(1,limit//5-1), 0.001)
        return run("""WITH bucket AS (
          SELECT *,CAST((recorded_at-?)/? AS INTEGER) AS b,
            (quality='good' AND numeric IS NOT NULL) AS valid FROM samples
          WHERE tag=? AND recorded_at BETWEEN ? AND ?), ranked AS (
          SELECT *,row_number() OVER(PARTITION BY b ORDER BY recorded_at,id) AS first,
            row_number() OVER(PARTITION BY b ORDER BY recorded_at DESC,id DESC) AS last,
            row_number() OVER(PARTITION BY b ORDER BY valid DESC,numeric,id) AS low,
            row_number() OVER(PARTITION BY b ORDER BY valid DESC,numeric DESC,id) AS high,
            row_number() OVER(PARTITION BY b ORDER BY (quality='good'),id) AS quality_rank FROM bucket)
          SELECT * FROM ranked WHERE first=1 OR last=1 OR ((low=1 OR high=1) AND valid) OR (quality_rank=1 AND quality!='good')
          ORDER BY recorded_at,id""", (start, width, tag, start, end))

    def raw_samples(self, tag, start, end):
        return self.query("SELECT tag,recorded_at,source_at,value,quality FROM samples WHERE tag=? AND recorded_at BETWEEN ? AND ? ORDER BY recorded_at,id LIMIT 100001", (tag, start, end))

    def spans(self, tag, start, end):
        """The spans of this file in which ``tag`` was being recorded without missing a period:
        ``(start, end, follows, cadence)``. ``follows`` is the last cycle of the span of another
        file that it goes on from. Samples from before the files noted this give guessed spans,
        with ``follows`` equal to their start and, at the ends, their ``cadence``."""
        return self.queries(lambda run: self._spans(run, tag, start, end))

    @classmethod
    def _spans(cls, run, tag, start, end):
        # Three samples more on each side: how often they come has to be seen also in a short window.
        for edge, order in (("<", "DESC"), (">", "ASC")):
            beyond = run(f"SELECT recorded_at AS at FROM samples WHERE tag=? AND recorded_at{edge}? ORDER BY recorded_at {order} LIMIT 3",  # nosec B608  # fixed text, values bound
                         (tag, start if edge == "<" else end))
            if beyond:
                start, end = min(start, beyond[-1]["at"]), max(end, beyond[-1]["at"])
        noted = []
        if run("SELECT 1 FROM sqlite_master WHERE type='table' AND name='recording_spans'"):
            # Each cycle writes all the variables of the file: the first one tells which they were.
            noted = run("""SELECT started_at,ended_at,follows,EXISTS(SELECT 1 FROM samples WHERE tag=? AND recorded_at=started_at) AS here
              FROM recording_spans WHERE ended_at>=? AND started_at<=? ORDER BY started_at""", (tag, start, end))
        result = [(s["started_at"], s["ended_at"], s["follows"], None) for s in noted if s["here"]]
        # What no span covers was recorded by a version that did not note them.
        since = start - 1e-6
        for span in noted:
            result.extend(cls._guess(run, tag, since, span["started_at"]))
            since = max(since, span["ended_at"])
        return result + cls._guess(run, tag, since, end + 1e-6)

    @staticmethod
    def _guess(run, tag, after, before):
        """Spans of the samples between two times, by how far apart they are: see OLD_HOLE."""
        inside = "FROM samples WHERE tag=? AND recorded_at>? AND recorded_at<?"
        if before <= after or not run(f"SELECT 1 {inside} LIMIT 1", (tag, after, before)):
            return []
        ends = run(f"SELECT min(recorded_at) AS first,max(recorded_at) AS last {inside}", (tag, after, before))[0]
        holes = run(f"""WITH apart AS (
          SELECT recorded_at AS at,lag(recorded_at) OVER w AS previous,recorded_at-lag(recorded_at) OVER w AS gap {inside}
          WINDOW w AS (ORDER BY recorded_at,id)), beside AS (
          SELECT *,lag(gap) OVER w AS b1,lag(gap,2) OVER w AS b2,lead(gap) OVER w AS a1,lead(gap,2) OVER w AS a2
          FROM apart WINDOW w AS (ORDER BY at)), usual AS (
          SELECT at,previous,gap,coalesce(max(b1,b2),b1) AS b,coalesce(max(a1,a2),a1) AS a FROM beside)
          SELECT at,previous FROM usual WHERE gap>?*coalesce(min(a,b),a,b,0) ORDER BY at""", (tag, after, before, OLD_HOLE))  # nosec B608  # fixed text, values bound
        starts = [ends["first"]] + [hole["at"] for hole in holes]
        stops = [hole["previous"] for hole in holes] + [ends["last"]]
        spans = [[first, last, first, None] for first, last in zip(starts, stops)]
        for span in (spans[0], spans[-1]):     # the ones that may go on in the file of another day
            count = run("SELECT count(*) AS n FROM samples WHERE tag=? AND recorded_at BETWEEN ? AND ?", (tag, span[0], span[1]))[0]["n"]
            if count > 1:
                span[3] = (span[1] - span[0]) / (count - 1)
        return [tuple(span) for span in spans]
