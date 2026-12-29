"""Alarms, audit trail and recording of a Runtime.

Three separate paths, none of which can delay or push out another:

- **Alarms** are evaluated at the moment each change is stored (see ``tag_store`` and ``alarms``).
  Only what comes out of that, the few entries and returns, waits here to be written.
- **Audit** lines wait in their own list, dated when the action happened.
- **Recording** takes the current samples at each period, in its own thread and files
  (see ``recorder``). It never goes through here.

One thread writes alarms and audit to ``scada.sqlite3`` and serves the acknowledgements. If the
disk fails or stalls, nothing that produces events waits: they are kept and written later. The
room is bounded; if it runs out, orders still go ahead (stopping something matters more than
noting it), what could not be kept is counted apart for alarms and audit, the operator sees it
as long as it lasts, and an ``archive_overflow`` line records it afterwards.
"""
from __future__ import annotations

from collections import deque
from concurrent.futures import Future
from itertools import islice
import logging
import sqlite3
from threading import Condition, Event, Thread
import time
from .alarms import AlarmEngine
from . import recording
from .recorder import Recorder
from .storage import Repository, RuntimeLease, database_path
from .i18n import tr

log = logging.getLogger("abscada.archive")

# Opening the archive syncs SQLite to disk and recovers the alarm state; on a slow disk, or with
# an antivirus scanning new files, that can take several seconds without anything being wrong.
START_TIMEOUT = 30
# Events are grouped into one transaction at most this often (acknowledgements do not wait).
COMMIT_SECONDS = 0.2
# Alarm occurrences and audit lines that can wait for the disk.
ALARM_CAPACITY = 50_000
AUDIT_CAPACITY = 20_000
COMMAND_CAPACITY = 100
WRITE_BATCH = 5000
RETRY_SECONDS = 1
# The operator is told when something has been waiting this long to be written.
BEHIND_SECONDS = 5
# How long a loss stays on screen after the archive has recovered.
LOSS_NOTICE_SECONDS = 30
PRUNE_SECONDS = 3600


def needed(project, audited):
    """Whether this project has anything to archive."""
    return (audited or bool(project.alarms["items"]) or any(f["variables"] for f in recording.files(project))
            or database_path(project).exists())


class Operations:
    def __init__(self, project, store, read=None):
        """``read(names)``: the present samples for recording (see Recorder)."""
        self.project, self.store = project, store
        self.path = database_path(project)
        self.recorder = Recorder(project, store, self.audit, read)
        self.thread = None
        self.ready, self.stopping = Event(), Event()
        self.error = ""    # the archive has stopped
        self.fault = ""    # the archive cannot write now and keeps trying
        self.engine = None
        self._attached = False   # the engine is being told the changes (guarded by store.lock)
        # Rises when an alarm entry, return or acknowledgement is in the archive: viewers skip
        # queries otherwise.
        self.alarm_revision = 0
        self.last_commit = None
        # Producers may hold ``store.lock`` when they take this one; never the other way round.
        self._work = Condition()
        self._events, self._audits, self._commands = deque(), deque(), deque()
        self._unqueued = {}      # occurrences active now that did not fit (at most one per alarm)
        self.lost_alarms = self.lost_audits = 0
        self._reported = (0, 0)  # losses already noted in the audit trail
        self._loss_since, self._loss_until, self._loss_shown = 0.0, 0.0, 0.0
        self._waiting_since = None

    # -- lifecycle ---------------------------------------------------------
    def start(self):
        if self.running():
            return
        self.stopping.clear(); self.ready.clear(); self.error = self.fault = ""
        self.thread = Thread(target=self._run, name="abscada-archive", daemon=True)
        self.thread.start()
        if not self.ready.wait(START_TIMEOUT) or self.error:
            raise RuntimeError(self.error or tr("El archivo no responde"))
        self.recorder.start()

    def stop(self, timeout=5):
        """Recording first, then the archive, which still notes how recording ended."""
        deadline = time.monotonic() + timeout
        try:
            self.recorder.stop(timeout)
        finally:
            with self._work:
                self.stopping.set()
                self._work.notify_all()
            if self.thread:
                self.thread.join(max(0, deadline - time.monotonic()))
                if self.thread.is_alive():
                    raise TimeoutError(tr("El archivo sigue cerrando"))
            with self.store.lock:
                self._detach()   # still attached if the archive had stopped on its own

    def threads(self):
        """The threads that still write to the project."""
        return [t for t in (self.thread, self.recorder.thread) if t is not None and t.is_alive()]

    def running(self):
        return not self.error and not self.stopping.is_set() and self.thread is not None and self.thread.is_alive()

    # -- for the rest of the Runtime ---------------------------------------
    @property
    def alarm_summary(self):
        """Active and unacknowledged alarms now, also those not written yet."""
        with self.store.lock:
            if self.engine is None:
                return dict(active=0, unacknowledged=0)
            if self._attached:
                self.engine.advance(time.monotonic())
            return self.engine.summary()

    def notice(self):
        """Text for the operator while the archive is stopped, failing, behind or losing data."""
        if self.error:
            return self.error
        texts = []
        now = time.monotonic()
        with self._work:
            waiting = self._waiting_since
            alarms, audits = self.lost_alarms, self.lost_audits
            lossy = (alarms, audits) != self._reported or now < self._loss_shown
        if self.fault:
            texts.append(tr("El archivo no puede escribir y lo sigue intentando: {error}", error=self.fault))
        elif waiting is not None and now - waiting > BEHIND_SECONDS:
            texts.append(tr("Archivo retrasado: alarmas y auditoría llevan {seconds} s sin guardarse", seconds=round(now - waiting)))
        if lossy:
            texts.append(tr("Archivo desbordado: {alarms} alarmas y {audits} acciones de auditoría no registradas",
                            alarms=alarms, audits=audits))
        texts.append(self.recorder.notice())
        return " · ".join(text for text in texts if text)

    def diagnostics(self):
        """What waits to be written, what was lost, and each recording file (see Recorder)."""
        with self._work:
            waiting = self._waiting_since
            result = dict(waiting_alarms=len(self._events), waiting_audits=len(self._audits),
                          lost_alarms=self.lost_alarms, lost_audits=self.lost_audits)
        result.update(behind_ms=0 if waiting is None else round((time.monotonic() - waiting) * 1000),
                      last_commit=self.last_commit, error=self.error or self.fault, recording=self.recorder.diagnostics())
        return result

    def acknowledge(self, instances, actor, comment=""):
        return self._command(list(instances), actor, comment)

    def audit(self, action, target, actor="", detail=""):
        """Never waits. The line carries the time of the action, not of its writing."""
        if self.thread is None or self.stopping.is_set():
            return
        row = tuple(str(text).encode("utf-8", "replace").decode() for text in (action, target, actor, detail))
        with self._work:
            if len(self._audits) >= AUDIT_CAPACITY:
                self.lost_audits += 1
                self._lost()
                return
            self._audits.append((time.time(), *row))
            self._queued()

    # -- queues ------------------------------------------------------------
    def _queued(self):
        if self._waiting_since is None:
            self._waiting_since = time.monotonic()
            self._work.notify_all()

    def _lost(self):
        now = time.time()
        if (self.lost_alarms + self.lost_audits) == sum(self._reported) + 1:
            self._loss_since = now
        self._loss_until = now

    def _observe(self, sequence, name, sample, monotonic):
        self.engine.observe(name, sample, monotonic, sample.timestamp)

    def _emit(self, event, occurrence):
        """An alarm entered or returned. Called by the engine, inside the store's section."""
        with self._work:
            if event == "incoming" and len(self._events) >= ALARM_CAPACITY:
                # It is written later, with its own time, if it is still active when there is room.
                occurrence.unqueued = True
                self._unqueued[occurrence.alarm["id"]] = occurrence
                return
            if occurrence.unqueued:
                # It came and went with no room for it.
                del self._unqueued[occurrence.alarm["id"]]
                self.engine.unacknowledged.discard(occurrence)
                self.lost_alarms += 1
                self._lost()
                return
            # A return always fits: there is at most one for each entry accepted.
            self._events.append((event, occurrence))
            self._queued()

    def _command(self, *args):
        future = Future()
        with self._work:
            if not self.running():
                raise RuntimeError(self.error or tr("El archivo está detenido"))
            if len(self._commands) >= COMMAND_CAPACITY:
                raise RuntimeError(tr("El archivo está sobrecargado; inténtalo de nuevo en unos segundos"))
            self._commands.append((args, future))
            self._work.notify_all()
        try:
            return future.result(timeout=3)
        except TimeoutError:
            if future.cancel():
                raise TimeoutError(tr("El archivo no responde; la orden no se ha aplicado")) from None
            # Already being applied: its real outcome is what the operator must see.
            return future.result(timeout=30)

    # -- writer thread -----------------------------------------------------
    def _run(self):
        lease = RuntimeLease(self.path.with_suffix(".lock"))
        repository = None
        try:
            lease.acquire()
            repository = Repository(self.path)
            self._open(repository)
            self.ready.set()
            next_commit = next_prune = 0.0
            while True:
                stopping = self._wait(next_commit)
                with self.store.lock:
                    self.engine.advance(time.monotonic())
                    if stopping:
                        self._detach()
                try:
                    while self._write(repository) and stopping:
                        pass
                    self._serve(repository)
                    if time.monotonic() >= next_prune and not stopping:
                        self._prune(repository)
                        next_prune = time.monotonic() + PRUNE_SECONDS
                    self.fault = ""
                except (sqlite3.OperationalError, OSError) as exc:
                    # Locked, disk full, folder unreachable: keep everything and try again.
                    repository.connection.rollback()
                    if not self.fault:
                        log.error("El archivo no puede escribir: %s", exc)
                    self.fault = str(exc)
                    if stopping:
                        raise
                    self.stopping.wait(RETRY_SECONDS)
                if stopping:
                    break
                next_commit = time.monotonic() + COMMIT_SECONDS
            repository.audit(time.time(), "runtime_stop", self.project.manifest["name"])
            repository.connection.commit()
            self.alarm_revision += 1
        except Exception as exc:
            log.exception("Archivo detenido con %d alarmas y %d líneas de auditoría sin guardar", len(self._events), len(self._audits))
            self.error = tr("Archivo SQLite: {exc}", exc=exc)
        finally:
            # If it ends because of an error, alarms are still evaluated (the operator keeps seeing
            # how many there are) and what comes out waits, within its limits, for the next start.
            try:
                if repository:
                    repository.close()
            except Exception as exc:
                self.error = tr("Archivo SQLite: {exc}", exc=exc)
            finally:
                lease.close()
            with self._work:
                commands, self._commands = self._commands, deque()
            for _, future in commands:
                if not future.done():
                    future.set_exception(RuntimeError(self.error or tr("Archivo cerrado")))
            self.ready.set()

    def _open(self, repository):
        now = time.time()
        repository.connection.executemany("INSERT OR IGNORE INTO recording_sources(tag,file_id) VALUES(?,?)",
            [(tag, file["id"]) for file in recording.files(self.project) for tag in file["variables"]])
        repository.connection.commit()
        while self._write(repository):   # left by a previous run that could not write it
            pass
        enabled = {a["id"] for a in self.project.alarms["items"] if a.get("enabled", True)}
        repository.retire(enabled, now)
        repository.audit(now, "runtime_start", self.project.manifest["name"])
        repository.connection.commit()
        self.last_commit = now
        engine = AlarmEngine(self.project.alarms["items"], self._emit, repository.open_occurrences())
        with self.store.lock:
            # From here on no change is missed. What already holds is taken as starting now.
            self.engine = engine
            now, monotonic = time.time(), time.monotonic()
            for name in engine.by_tag:
                engine.observe(name, self.store.samples[name], monotonic, now)
            self.store.watch(engine.by_tag, self._observe)
            self._attached = True

    def _detach(self):
        if self._attached:
            self._attached = False
            self.store.unwatch(self.engine.by_tag, self._observe)

    def _wait(self, next_commit):
        """Until there is something to do. True when the archive has to finish."""
        with self._work:
            while not self.stopping.is_set() and not self._commands:
                now = time.monotonic()
                if self._waiting_since is not None:
                    pause = next_commit - now
                else:
                    pause = min(COMMIT_SECONDS, self.engine.next_due - now)
                if pause <= 0:
                    break
                self._work.wait(pause)
                if self._waiting_since is None:
                    break
            return self.stopping.is_set()

    def _write(self, repository):
        """One transaction with what is waiting; True if more is left. It is only taken out of
        the queues once committed."""
        with self.store.lock, self._work:
            if self._unqueued and len(self._events) < ALARM_CAPACITY:
                for occurrence in self._unqueued.values():
                    occurrence.unqueued = False
                    self._events.append(("incoming", occurrence))
                self._unqueued.clear()
            events, audits = list(islice(self._events, WRITE_BATCH)), list(islice(self._audits, WRITE_BATCH))
            losses = (self.lost_alarms, self.lost_audits)
            span = (self._loss_since, self._loss_until)
        if not events and not audits and losses == self._reported:
            return False
        started = time.monotonic()
        with repository.connection:
            repository.record(events)
            repository.audits(audits)
            if losses != self._reported:
                since, until = (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)) for at in span)
                repository.audit(time.time(), "archive_overflow", self.project.manifest["name"],
                                 detail=f"alarms={losses[0] - self._reported[0]}; audit={losses[1] - self._reported[1]}; from={since}; to={until}")
        with self._work:
            for queue, written in ((self._events, events), (self._audits, audits)):
                for _ in written:
                    queue.popleft()
            if losses != self._reported:
                self._reported = losses
                self._loss_shown = time.monotonic() + LOSS_NOTICE_SECONDS
            left = bool(self._events or self._audits)
            self._waiting_since = started if left else None
        self.last_commit = time.time()
        if events:
            self.alarm_revision += 1
        return left

    def _serve(self, repository):
        while True:
            with self._work:
                if not self._commands:
                    return
                (instances, actor, comment), future = self._commands.popleft()
            if not future.set_running_or_notify_cancel():
                continue
            # A failed command (database locked, missing operator) affects only itself.
            try:
                with repository.connection:
                    result = repository.acknowledge(instances, time.time(), actor, comment)
                with self.store.lock:
                    self.engine.acknowledged(instances)
                self.alarm_revision += 1
                future.set_result(result)
            except Exception as exc:
                future.set_exception(exc)

    def _prune(self, repository):
        now = time.time()
        days = self.project.historian.get("retention_days", 90)
        repository.prune(now, days, self.project.alarms.get("retention_days", 365))
        known = {row[0] for row in repository.connection.execute("SELECT DISTINCT file_id FROM recording_sources")}
        recording.prune(self.project, known, now, days)
