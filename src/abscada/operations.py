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

If the file is damaged it is set aside, never deleted, and a new one goes on with what is known
here: the occurrences still open, with their number, and what was waiting.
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
from .recorder import DAMAGE_NOTICE_SECONDS, Recorder, damage_text
from .storage import Repository, RuntimeLease, audit_row, database_path, is_damaged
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
# The wall clock changed if it moves this much more, or less, than the monotonic one.
CLOCK_JUMP_SECONDS = 10
# After a jump forward beyond belief nothing expires during this time: enough to notice it.
CLOCK_HOLD_SECONDS = 3 * 86400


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
        self._clock = (0.0, 0.0)     # wall and monotonic clocks, at the last look
        self._held_at = None         # when the wall clock jumped forward: nothing expires for now
        self._damaged, self._damaged_at = "", 0.0
        self._alarm_fault = ""       # evaluating an alarm failed: a fault of the program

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
        if self._alarm_fault:
            texts.append(tr("Error interno al evaluar alarmas: {error}", error=self._alarm_fault))
        if self._damaged and now - self._damaged_at < DAMAGE_NOTICE_SECONDS:
            texts.append(damage_text(self._damaged))
        held = self._held_at
        if held is not None:
            until = time.strftime("%Y-%m-%d %H:%M", time.localtime(held + CLOCK_HOLD_SECONDS))
            texts.append(tr("La hora del equipo ha avanzado mucho de golpe: compruébala. Los datos caducados no se borran hasta {date}", date=until))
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
        row = audit_row(action, target, actor, detail)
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
        try:
            self.engine.observe(name, sample, monotonic, sample.timestamp)
        except Exception as exc:
            if not self._alarm_fault:
                self._alarm_fault = f"{name}: {exc}"
                self.audit("alarm_failed", name, detail=str(exc))
            raise   # the store writes it in the log and goes on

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
            repository = Repository(self.path, replace_damaged=True)
            if repository.damage:
                self._recover(repository)
            try:
                self._open(repository)
            except sqlite3.DatabaseError as exc:
                if not is_damaged(exc, repository.connection):
                    raise
                self._recover(repository, exc)
                self._open(repository)
            self.ready.set()
            next_commit = next_prune = 0.0
            replaced = False
            while True:
                stopping = self._wait(next_commit)
                with self.store.lock:
                    self.engine.advance(time.monotonic())
                    if stopping:
                        self._detach()
                self._watch_clock()
                try:
                    repository.reopen()
                    while self._write(repository) and stopping:
                        pass
                    self._serve(repository)
                    if time.monotonic() >= next_prune and not stopping:
                        self._prune(repository)
                        next_prune = time.monotonic() + PRUNE_SECONDS
                    self.fault = ""
                except (sqlite3.DatabaseError, OSError) as exc:
                    if is_damaged(exc, repository.connection) and not (stopping and replaced):
                        replaced = True
                        try:
                            self._recover(repository, exc)
                            continue
                        except OSError as failure:   # it cannot be moved now: tried again below
                            exc = failure
                    elif not isinstance(exc, (sqlite3.OperationalError, OSError)):
                        raise
                    # Locked, disk full, folder unreachable: keep everything and try again.
                    if repository.connection:
                        repository.connection.rollback()
                    if not self.fault:
                        log.error("El archivo no puede escribir: %s", exc)
                    self.fault = str(exc)
                    if stopping:
                        raise exc
                    self.stopping.wait(RETRY_SECONDS)
                if stopping:
                    break
                next_commit = time.monotonic() + COMMIT_SECONDS
            repository.audit(time.time(), "runtime_stop", self.project.manifest["name"])
            repository.set_clock(time.time(), self._held_at)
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
        self._start_clock(repository, now)
        self._catalogue(repository)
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

    def _catalogue(self, repository):
        repository.connection.executemany("INSERT OR IGNORE INTO recording_sources(tag,file_id) VALUES(?,?)",
            [(tag, file["id"]) for file in recording.files(self.project) for tag in file["variables"]])
        repository.connection.commit()

    def _recover(self, repository, exc=None):
        """Go on with a new file after a damaged one, which ``exc`` found (None: opening it did).
        The occurrences that are still open are written again, before what was waiting."""
        if exc is not None:
            repository.replace(exc)
        aside, error = repository.damage
        self._damaged, self._damaged_at = aside.name, time.monotonic()
        with self.store.lock, self._work:
            entering = {occurrence for event, occurrence in self._events if event == "incoming"}
            leaving = {occurrence for event, occurrence in self._events if event == "outgoing"}
            known = {*(self.engine.occurrences() if self.engine else ()), *leaving}
            again = []
            for occurrence in sorted(known - entering - set(self._unqueued.values()), key=lambda o: o.entered_at):
                again.append(("incoming", occurrence))
                if occurrence.acknowledged:
                    again.append(("ack", occurrence))
                if occurrence.returned_at is not None and occurrence not in leaving:
                    again.append(("outgoing", occurrence))
            self._events.extendleft(reversed(again))
        self.audit("archive_damaged", self.path.name, detail=f"file={aside.name}; error={error}")
        self._catalogue(repository)

    # -- the wall clock ----------------------------------------------------
    def _longest_gap(self):
        """Seconds the clock can advance without a Runtime before it is hard to believe: 30 days,
        or half of the shortest retention, which such an advance would halve; never less than one."""
        days = min(self.project.historian.get("retention_days", 90), self.project.alarms.get("retention_days", 365))
        return 86400 * max(1, min(30, days / 2))

    def _start_clock(self, repository, now):
        """Compare the clock with the last one the archive saw."""
        seen, held = repository.clock()
        self._held_at = held if held is not None and 0 <= now - held < CLOCK_HOLD_SECONDS else None
        if seen is not None:
            if now - seen > self._longest_gap():
                self._held_at = now
                self._note_jump(seen, now)
            elif now - seen < -CLOCK_JUMP_SECONDS:
                self._note_jump(seen, now)
        self._clock = (now, time.monotonic())
        repository.set_clock(now, self._held_at)

    def _watch_clock(self):
        now, monotonic = time.time(), time.monotonic()
        expected = self._clock[0] + monotonic - self._clock[1]
        self._clock = (now, monotonic)
        if abs(now - expected) >= CLOCK_JUMP_SECONDS:
            self._note_jump(expected, now)
            if now - expected > self._longest_gap():
                self._held_at = now
        if self._held_at is not None and not 0 <= now - self._held_at < CLOCK_HOLD_SECONDS:
            self._held_at = None   # it was put right, or it has had time to be

    def _note_jump(self, before, now):
        log.warning("La hora del equipo ha cambiado %+.0f s", now - before)
        before, after = (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)) for at in (before, now))
        self.audit("clock_jump", self.project.manifest["name"], detail=f"from={before}; to={after}")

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
                now = time.time()
                with repository.connection:
                    result = repository.acknowledge(instances, now, actor, comment)
                with self.store.lock:
                    self.engine.acknowledged(instances, now, actor)
                self.alarm_revision += 1
                future.set_result(result)
            except Exception as exc:
                future.set_exception(exc)
                if is_damaged(exc):
                    raise

    def _prune(self, repository):
        now = time.time()
        with repository.connection:
            repository.set_clock(now, self._held_at)
            for action, count in repository.trim_audit().items():
                repository.audit(now, "audit_trimmed", action, detail=f"rows={count}")
        if self._held_at is not None:
            return
        days = self.project.historian.get("retention_days", 90)
        repository.prune(now, days, self.project.alarms.get("retention_days", 365))
        known = {row[0] for row in repository.connection.execute("SELECT DISTINCT file_id FROM recording_sources")}
        recording.prune(self.project, known, now, days)
