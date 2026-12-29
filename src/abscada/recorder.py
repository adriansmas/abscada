"""Cyclic recording: at each period of a file, the current sample of all its variables.

It takes what it needs from the Runtime when it is due, instead of receiving every change: the
work depends on what is recorded, not on how much the process moves, and there is no queue that
could push out alarms or the audit trail.

The periods lie on a fixed grid from the start, so they do not drift. A period that could not be
recorded (the previous one had not finished, or the file could not be written) is counted, shown
to the operator while it goes on and noted in the audit trail when it ends; it is never made up.
Each file also notes the spans it recorded without missing any (``Repository.cover``), so that a
trend shows the holes instead of joining what lies on both sides.
"""
from __future__ import annotations

from collections import deque
import sqlite3
from threading import Event, Thread
import time
from . import recording
from .metrics import milliseconds as _ms, percentile
from .i18n import tr

# A failing file is tried again at its next period, but not more often than this.
RETRY_SECONDS = 1
# Periods are considered well again after this long without missing one.
SETTLED_SECONDS = 10
HISTORY = 240   # cycles kept for the percentiles
# How long a damaged file that was replaced stays on screen; the audit trail keeps it.
DAMAGE_NOTICE_SECONDS = 86400


def damage_text(name):
    return tr("Base de datos dañada: se ha apartado como {name} y se ha empezado otra", name=name)


class _File:
    """Schedule and results of one recording file."""
    def __init__(self, project, config, now):
        self.id, self.name = config["id"], config["name"]
        self.names = list(config["variables"])
        self.period = config["interval_ms"] / 1000
        self.archive = recording.DailyArchive(project, self.id)
        self.due = now
        self.cycles = self.missed_total = 0
        self.last_at, self.last_start = None, None
        self.previous = None   # wall clock of the cycle just before the next one; None after a hole
        self.durations, self.periods = deque(maxlen=HISTORY), deque(maxlen=HISTORY)
        # The hole that is open now: periods missed, wall clock limits, and why.
        self.missed, self.since, self.until, self.last_miss, self.error = 0, 0.0, 0.0, 0.0, ""
        self.refused = {}      # variables whose value could not be stored in the last cycle: reason
        self.noted = set()     # those already in the audit trail
        self.damaged, self.damaged_at = "", 0.0

    def miss(self, count, mono, error=""):
        now = time.time()
        if not self.missed:
            self.since = now
        self.missed += count
        self.previous = None
        self.missed_total += count
        self.until, self.last_miss, self.error = now, mono, error


class Recorder:
    def __init__(self, project, store, audit, read=None):
        """``audit(action, target, detail=...)`` leaves a line in the audit trail. ``read(names)``
        gives the present samples; by default, those of the store as they are."""
        self.project, self.store, self.audit = project, store, audit
        self.read = read or store.select
        self.configs = [f for f in recording.files(project) if f["variables"]]
        self.files, self.thread, self.stopping = [], None, Event()

    def start(self):
        self.stopping.clear()
        now = time.monotonic()
        self.files = [_File(self.project, config, now) for config in self.configs]
        if self.files:
            self.thread = Thread(target=self._run, name="abscada-recorder", daemon=True)
            self.thread.start()

    def stop(self, timeout=5):
        self.stopping.set()
        if self.thread:
            self.thread.join(timeout)
            if self.thread.is_alive():
                raise TimeoutError(tr("El registro sigue cerrando"))

    def _run(self):
        try:
            while not self.stopping.wait(max(0.0, min(file.due for file in self.files) - time.monotonic())):
                for file in self.files:
                    if self.stopping.is_set():
                        break
                    if time.monotonic() >= file.due:
                        self._cycle(file)
        finally:
            for file in self.files:
                self._report(file)
                try:
                    file.archive.close()
                except (sqlite3.Error, OSError) as exc:
                    self.audit("recording_failed", file.id, detail=str(exc))

    def _cycle(self, file):
        started, wall = time.monotonic(), time.time()
        # Whole periods that went by without recording; the next one stays on the grid.
        late = int((started - file.due) // file.period)
        if late:
            file.miss(late, started, file.error)
        file.due += (late + 1) * file.period
        if file.previous is not None and abs((wall - file.last_at) - (started - file.last_start)) > file.period:
            file.previous = None   # the clock of the computer was changed: its times do not follow on
        try:
            refused = file.archive.write(list(zip(file.names, self.read(file.names))), wall, file.previous)
            self._note(file, refused)
        except Exception as exc:   # whatever it is, the other files and the next periods go on
            file.miss(1, started, str(exc))
            self._note(file, file.refused)
            try:
                file.archive.close()   # opened again at the next attempt
            except (sqlite3.Error, OSError):
                pass
            while file.due < started + RETRY_SECONDS:
                file.due += file.period
                file.miss(1, started, str(exc))
            return
        if file.last_start is not None:
            file.periods.append(started - file.last_start)
        file.durations.append(time.monotonic() - started)
        file.last_start, file.last_at, file.previous = started, wall, wall
        file.cycles += 1
        if file.missed and started - file.last_miss >= SETTLED_SECONDS:
            self._report(file)

    def _note(self, file, refused):
        """What the last write had to leave out or set aside."""
        file.refused = refused
        for tag in refused.keys() - file.noted:
            file.noted.add(tag)
            self.audit("recording_rejected", tag, detail=f"file={file.id}; error={refused[tag]}")
        while file.archive.damages:
            aside, error = file.archive.damages.pop(0)
            file.damaged, file.damaged_at = f"{file.id}/{aside.name}", time.monotonic()
            self.audit("archive_damaged", file.id, detail=f"file={aside.name}; error={error}")

    def _report(self, file):
        if file.missed:
            self.audit("recording_gap", file.id, detail=f"periods={file.missed}; from={_utc(file.since)}; to={_utc(file.until)}"
                       + (f"; error={file.error}" if file.error else ""))
            file.missed, file.error = 0, ""

    def notice(self):
        """Files that are missing periods or variables now, or whose database was damaged, for
        the operator; empty when all is well."""
        texts = []
        for file in self.files:
            if file.missed:
                texts.append(tr("Registro {name}: {count} periodos sin guardar", name=file.name, count=file.missed)
                             + (f" ({file.error})" if file.error else ""))
            refused = sorted(file.refused)
            if refused:
                texts.append(tr("Registro {name}: no se puede guardar el valor de {tags}", name=file.name,
                                tags=", ".join(refused[:3]) + (f" (+{len(refused) - 3})" if len(refused) > 3 else "")))
            if file.damaged and time.monotonic() - file.damaged_at < DAMAGE_NOTICE_SECONDS:
                texts.append(damage_text(file.damaged))
        return " · ".join(texts)

    def diagnostics(self):
        """Per recording file: periods written and missed, and how long they take."""
        result = {}
        for file in list(self.files):
            durations, periods = list(file.durations), list(file.periods)
            result[file.id] = dict(
                interval_ms=file.period * 1000, variables=len(file.names), cycles=file.cycles, missed=file.missed_total,
                last_at=file.last_at, error=file.error, refused=dict(file.refused),
                write_p50_ms=_ms(percentile(durations, .5)), write_p95_ms=_ms(percentile(durations, .95)),
                write_max_ms=_ms(max(durations, default=None)),
                period_p95_ms=_ms(percentile(periods, .95)), period_max_ms=_ms(max(periods, default=None)))
        return result


def _utc(timestamp):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="seconds")
