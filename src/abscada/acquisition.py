"""One worker per connection: its client, its orders, its schedule and what it knows about itself.

A connection goes through **sessions**: each time it connects a new one begins, with its own
number, and nothing is known of a variable in it until the device answers with its datum. That
is what admits an order for it, whatever the datum: a NaN or a BOOL holding 2 are put right by
writing. An order belongs to the session in which it was admitted. That is checked twice, when it is asked for and just
before sending it, so an order given before a cut can never reach the equipment afterwards.

A device may also go **silent** with the connection open: the thread of its connection stays
inside a call that does not return. ``AgeWatch``, a thread of its own, then publishes what is no
longer being read as uncertain, one change like any other; the next correct reading undoes it.
"""
from __future__ import annotations

from collections import deque
from concurrent.futures import Future
import logging
from queue import Empty, Queue
from statistics import median_low
from threading import Event, Thread
import time
from .connectors import binding_summary, create, read_groups
from .values import coerce
from .metrics import milliseconds as _ms, percentile
from .protocol_definition import AddressError, GroupError, Uncertain
from .tag_store import KEEP
from .i18n import tr

log = logging.getLogger("abscada.runtime")

# Reconnection waits 2, 4, 8, 16 and then 30 s between attempts.
RECONNECT_FIRST, RECONNECT_MAX = 2, 30
# Orders waiting for one connection. Releases of push buttons fit in any case.
ORDER_CAPACITY = 1000
# Seconds between performance lines in the log, per connection.
TELEMETRY_SECONDS = 300
# Cycles and orders kept for the percentiles.
HISTORY = 240
# A good value not read again for this long (or three cycles, if longer) becomes uncertain.
STALE_SECONDS = 5
# Variables that become old in one critical section; the others wait for the next one.
AGE_BLOCK = 1000


class OrderRejected(ValueError):
    """An order that is not sent: the reason, for whoever gave it."""


class Order:
    __slots__ = ("name", "value", "completion", "session", "release", "asked", "actor", "note")

    def __init__(self, name, value, session, release, actor="", note=""):
        """``actor`` and ``note`` (its origin and value) go to the audit trail with the outcome."""
        self.actor, self.note = actor, note
        self.name, self.value, self.session, self.release = name, value, session, release
        self.completion, self.asked = Future(), time.monotonic()


class ConnectionWorker:
    def __init__(self, config, tags, store, root, report):
        """``report(order, ok, text, action)`` tells the outcome of every order."""
        self.config, self.store, self.root, self.report = config, store, root, report
        self.id = config["id"]
        self.tags = tags
        self.names = list(tags)
        self.position = {name: index for index, name in enumerate(self.names)}
        self.poll = config.get("poll_ms", 250) / 1000
        self.stale_after = max(STALE_SECONDS, 3 * self.poll)
        self.stopping = Event()
        self.thread = None
        self._addresses = {}
        self.reset()

    def reset(self):
        self.orders = Queue()
        self.adapter, self.groups = None, []
        self.group_of = {}         # request index -> group number, learnt from the answers
        self.members = []          # the same by group: its request indexes
        self.urgent = set()        # groups to read again because a variable in them was written
        self.read_everything = True
        # Variables whose last reading brought no datum: name -> exception. With ``group_of`` it
        # tells whether the device has answered for a variable. Both change under store.lock.
        self.faults = {}
        self.status = ""
        self.failures = 0
        # Guarded by store.lock: whether orders are admitted, and for which session.
        self.session, self.connected, self.closed = 0, False, True
        # Monotonic clock of the last correct reading: of each group, of the variables that their
        # group left out of its last answers, and of those that stopped being good. With the
        # three, that of any variable is known without noting it one by one at every cycle.
        self.read_at, self.left_out, self.last_good = [], {}, {}
        # Guarded by store.lock: the variables published as old.
        self.old = set()
        # Guarded by store.lock: monotonic clock of the last time the device let go of the thread,
        # and that of the end of its last silence: the orders asked for before it are not sent.
        self.heard_at, self.silent_until = 0.0, 0.0
        self.typical = 0.0         # seconds of work of a normal full cycle
        # Metrics (guarded by store.lock)
        self.cycle = dict(cycle_ms=None, requests=0, errors=0, last_read=None)
        self.reconnects, self.overruns, self.connect_ms = 0, 0, None
        self.connected_since = 0.0
        self.past_requests = 0     # sent in the sessions already closed
        self.work, self.periods, self.latencies = (deque(maxlen=HISTORY) for _ in range(3))
        self.last_start = None
        self.with_data = set()     # groups whose last answer brought some valid value
        self.without_data_since = None
        self.telemetry = dict(cycles=0, busy=0.0, worst=0.0, requests=0, errors=0, since=time.monotonic())

    # -- lifecycle ---------------------------------------------------------
    def start(self):
        self.reset()
        self.stopping.clear()
        self.closed = False
        self.without_data_since = time.monotonic()
        self.thread = Thread(target=self._run, name="abscada-" + self.id, daemon=True)
        self.thread.start()

    def stop(self):
        """Ask it to finish; it does as soon as the operation in progress returns."""
        with self.store.lock:
            self.closed = True
        self.stopping.set()
        self.orders.put(None)   # wake it if it waits for orders

    def alive(self):
        return self.thread is not None and self.thread.is_alive()

    # -- orders ------------------------------------------------------------
    def refusal(self, name, release=False):
        """Why an order for ``name`` cannot be sent now, or "". The caller holds store.lock."""
        if self.closed:
            return tr("El runtime está detenido")
        if not self.connected:
            return tr("Conexión no disponible; escritura descartada")
        if release:
            # Stopping what a button started is always tried: at worst the device refuses it.
            return ""
        if self.silent(time.monotonic()):
            return tr("El equipo no contesta desde hace más de {seconds} s; escritura descartada", seconds=round(self.patience()))
        if self.position[name] not in self.group_of:
            return tr("La variable todavía no se ha leído en esta conexión")
        fault = self.faults.get(name)
        if fault is None:
            return ""   # it answered, even if its value is of no use
        if isinstance(fault, AddressError):
            return tr("Dirección con error; escritura descartada: {error}", error=fault)
        return tr("La última lectura ha fallado; escritura descartada: {error}", error=fault)

    def admit(self, name, value, release=False, actor="", note=""):
        """Queue an order for the current session or raise OrderRejected."""
        with self.store.lock:
            reason = self.refusal(name, release)
            if not reason and not release and self.orders.qsize() >= ORDER_CAPACITY:
                reason = tr("Cola de órdenes llena: la conexión {connection} no da abasto; inténtalo de nuevo", connection=self.id)
            if reason:
                raise OrderRejected(reason)
            order = Order(name, value, self.session, release, actor, note)
            self.orders.put(order)
        return order.completion

    def accepts(self, name):
        """The caller holds store.lock."""
        return not self.refusal(name) and self.orders.qsize() < ORDER_CAPACITY

    def _serve(self, order=None, limit=100):
        """Send the waiting orders, ``order`` first."""
        for _ in range(limit):
            if order is None:
                try:
                    order = self.orders.get_nowait()
                except Empty:
                    return
            if order is not None:
                if self.stopping.is_set():
                    self._reject(order, tr("Runtime detenido antes de enviar la escritura"))
                else:
                    self._send(order)
            order = None

    def _send(self, order):
        if not order.completion.set_running_or_notify_cancel():
            return
        name = order.name
        with self.store.lock:
            reason = self.refusal(name, order.release)
            if not reason and order.session != self.session:
                reason = tr("La conexión se ha restablecido después de dar la orden; escritura descartada")
            elif not reason and not order.release and order.asked < self.silent_until:
                reason = tr("El equipo ha dejado de contestar después de dar la orden; escritura descartada")
        if reason:
            self._reject(order, reason)
            return
        tag = self.tags[name]
        try:
            self.adapter.write(tag["binding"]["address"], tag["type"], order.value)
        except Exception as exc:
            with self.store.lock:
                self._heard()
            order.completion.set_exception(exc)
            self.report(order, False, str(exc), "write_failed")
            return
        with self.store.lock:
            self._heard()
            self.latencies.append(time.monotonic() - order.asked)
        order.completion.set_result(True)
        group = self.group_of.get(self.position[name])
        if group is None:
            self.read_everything = True   # its group is not known yet
        else:
            self.urgent.add(group)
        self.report(order, True, tr("Escritura enviada; pendiente de lectura"), "write_sent")

    def _reject(self, order, reason):
        if order.completion.running() or order.completion.set_running_or_notify_cancel():
            order.completion.set_exception(OrderRejected(reason))
            self.report(order, False, reason, "write_rejected")

    # -- readings ----------------------------------------------------------
    def _run(self):
        due = time.monotonic()
        try:
            while not self.stopping.is_set():
                now = time.monotonic()
                full = now >= due or (self.read_everything and self.adapter is not None)
                if full or (self.urgent and self.adapter is not None):
                    if now >= due:
                        # On a grid, so the period does not drift; late by more than one, from now.
                        due = max(due + self.poll, now)
                    try:
                        if self.adapter is None:
                            self._connect()
                        self._cycle(full)
                    except Exception as exc:
                        due = time.monotonic() + self._disconnected(exc)
                self._serve()
                self._log_telemetry()
                if (self.urgent or self.read_everything) and self.adapter is not None:
                    continue
                # Sleep until the next cycle or the next order, whichever comes first.
                try:
                    order = self.orders.get(timeout=max(0.0, min(due - time.monotonic(), 0.5)))
                except Empty:
                    continue
                self._serve(order)
        finally:
            self._finish()

    def _connect(self):
        started = time.monotonic()
        adapter = create(self.config, self.root)
        try:
            adapter.connect()
            groups = read_groups(adapter, [(tag["binding"]["address"], tag["type"]) for tag in self.tags.values()])
        except BaseException:
            _close(adapter)
            raise
        self.adapter, self.groups = adapter, groups
        self.urgent.clear()
        self.members = [set() for _ in groups]
        with self.store.lock:
            self.group_of.clear(); self.faults.clear(); self.left_out.clear()
            self.old.clear()
            self.heard_at = time.monotonic()
            self.read_at = [None] * len(groups)
            self.connect_ms = round((time.monotonic() - started) * 1000, 1)
            self.last_start = None   # the time without connection is not a period
            if self.failures:
                self.reconnects += 1
            self.session += 1
            self.connected, self.connected_since = True, time.monotonic()

    def _disconnected(self, exc):
        """The connection failed: every reading is invalid. Seconds until the next attempt."""
        with self.store.lock:
            self.connected = False   # no order is admitted from here on
            self._invalidate("bad", str(exc))
        self.status = str(exc)
        self._close_session()
        self.groups = []
        self.urgent.clear()
        self.read_everything = True
        self.failures += 1
        return min(RECONNECT_MAX, RECONNECT_FIRST * 2 ** (self.failures - 1))

    def _close_session(self):
        adapter, self.adapter = self.adapter, None
        if adapter is not None:
            _close(adapter)
            self.past_requests += _requests(adapter)

    def invalidate(self, quality, error):
        with self.store.lock:
            self._invalidate(quality, error)

    def _invalidate(self, quality, error):
        """The caller holds store.lock."""
        for name in self.names:
            if self.store.samples[name].quality == "good":
                self._note_last_good(name)
        self.old.clear()
        self.with_data.clear()
        if self.without_data_since is None:
            self.without_data_since = time.monotonic()
        self.store.apply([(name, KEEP, quality, error) for name in self.names])

    def _read_at(self, name):
        """When the present reading of ``name`` was last confirmed, or None."""
        if name in self.left_out:
            return self.left_out[name]
        group = self.group_of.get(self.position[name])
        return self.read_at[group] if group is not None and group < len(self.read_at) else None

    def _note_last_good(self, name):
        at = self._read_at(name)
        if at is not None:
            self.last_good[name] = at

    def _cycle(self, full):
        selected = range(len(self.groups)) if full else sorted(self.urgent)
        self.urgent.clear()
        if full:
            self.read_everything = False
        started, errors, requests = time.monotonic(), 0, 0
        for number in selected:
            if self.stopping.is_set():
                return
            before = _requests(self.adapter)
            errors += self._read(number)
            # An adapter that does not count its requests sends one per group.
            requests += _requests(self.adapter) - before if hasattr(self.adapter, "transport_requests") else 1
            self._serve()
        self.failures = 0
        self.status = tr("Conectado")
        if full:
            elapsed = time.monotonic() - started
            with self.store.lock:
                self.cycle = dict(cycle_ms=round(elapsed * 1000, 1), requests=requests, errors=errors, last_read=time.time())
                self.work.append(elapsed)
                self.typical = median_low(self.work)
                self.overruns += elapsed > self.poll
                if self.last_start is not None:
                    self.periods.append(started - self.last_start)
                self.last_start = started
            t = self.telemetry
            t.update(cycles=t["cycles"] + 1, busy=t["busy"] + elapsed, worst=max(t["worst"], elapsed),
                     requests=t["requests"] + requests, errors=t["errors"] + errors)

    def _read(self, number):
        """Read one group; how many of its variables have an error. Those missing from its
        answer were not read this time: nothing about them changes."""
        names, tags = self.names, self.tags
        try:
            values = self.groups[number]()
        except GroupError as exc:
            values = dict.fromkeys(exc.indices, exc)
        if self.stopping.is_set():
            return 0   # an answer that arrives after stopping is nobody's current value
        updates, invalid, faults, errors = [], [], {}, 0
        members, group_of = self.members[number], self.group_of
        moved = [index for index in values if group_of.get(index) != number]
        for index, value in values.items():
            name = names[index]
            quality, error = "good", ""
            if isinstance(value, Exception):
                faults[name] = value
                quality, error, value = "bad", str(value), KEEP
            else:
                if isinstance(value, Uncertain):
                    quality, error, value = "uncertain", value.reason, value.value
                try:
                    value = coerce(value, tags[name]["type"])
                except (ValueError, TypeError) as exc:
                    # NaN, an uninitialised REAL, a BOOL read as 2...: this variable only.
                    quality, error, value = "bad", str(exc), KEEP
            if quality != "good":
                errors += quality == "bad"
                invalid.append(name)
            updates.append((name, value, quality, error))
        # In one section: whoever sees the sample also finds the order for it admitted or not.
        with self.store.lock:
            self._heard()
            for index in moved:
                if index in group_of:
                    self.members[group_of[index]].discard(index)
                group_of[index] = number
                members.add(index)
            if self.faults:
                for name, *_ in updates:
                    self.faults.pop(name, None)
            self.faults.update(faults)
            if self.old:
                self.old.difference_update(names[index] for index in values)
            for name in invalid:
                if self.store.samples[name].quality == "good":
                    self._note_last_good(name)
            for index in members - values.keys() if len(values) < len(members) else ():
                self.left_out.setdefault(names[index], self.read_at[number])
            if self.left_out:
                for name, *_ in updates:
                    self.left_out.pop(name, None)
            if len(invalid) < len(updates):
                self.read_at[number] = time.monotonic()
                self.with_data.add(number)
                self.without_data_since = None
            elif updates:
                self.with_data.discard(number)
                if not self.with_data and self.without_data_since is None:
                    # It still answers, but nothing it says is of use: since the last value that was.
                    self.without_data_since = max((at for at in self.read_at if at is not None), default=time.monotonic())
            self.store.apply(updates)
        return errors

    def _finish(self):
        """Always the last thing the thread does."""
        with self.store.lock:
            self.closed, self.connected = True, False
        self._close_session()
        # Closed under the lock: no order can come in behind this.
        while True:
            try:
                order = self.orders.get_nowait()
            except Empty:
                break
            if order is not None:
                self._reject(order, tr("Runtime detenido antes de enviar la escritura"))
        self.invalidate("uncertain", tr("Runtime detenido"))
        self.status = tr("Detenido")

    # -- silence -----------------------------------------------------------
    def patience(self):
        """Seconds without news after which a reading is old and the device silent. A connection
        whose cycles really last longer than its period is slow, not silent."""
        return max(self.stale_after, 3 * self.typical)

    def silent(self, now):
        """The thread has been inside a call to the device for too long. Holds store.lock."""
        return now - self.heard_at > self.patience()

    def _heard(self):
        """A call to the device has returned, whatever it brought. The caller holds store.lock."""
        now = time.monotonic()
        if self.silent(now):
            self.silent_until = now
        self.heard_at = now

    def age(self):
        """Publish as uncertain the good values not read again for too long, at most AGE_BLOCK of
        them, and return the seconds until there may be more. For AgeWatch.

        It decides and publishes in the section in which readings are stored: one that arrives at
        that moment is either seen here or comes later and makes the value good again."""
        with self.store.lock:
            now, limit = time.monotonic(), self.patience()
            if self.closed or not self.connected:
                return limit
            if not self.work and not self.silent(now):
                return self.heard_at + limit - now   # what a cycle takes is not known until one ends
            samples, old, wait = self.store.samples, [], limit
            for number, at in enumerate(self.read_at):
                if at is None:
                    continue
                if now - at <= limit:
                    wait = min(wait, at + limit - now)
                    continue
                old += [self.names[index] for index in self.members[number] if samples[self.names[index]].quality == "good"]
                self.with_data.discard(number)
            chosen = set(old)
            for name, at in self.left_out.items():
                if at is None or name in chosen or samples[name].quality != "good":
                    continue
                if now - at > limit:
                    old.append(name)
                else:
                    wait = min(wait, at + limit - now)
            if not old:
                return wait
            if len(old) > AGE_BLOCK:
                del old[AGE_BLOCK:]
                wait = 0   # the rest, in another section
            for name in old:
                self._note_last_good(name)
            self.old.update(old)
            if not self.with_data and self.without_data_since is None:
                self.without_data_since = max(at for at in self.read_at if at is not None)
            reason = tr("Sin lecturas nuevas desde hace más de {seconds} s", seconds=round(limit))
            self.store.apply([(name, KEEP, "uncertain", reason) for name in old])
            return wait

    # -- what it knows about itself ----------------------------------------
    def last_good_at(self, name):
        """Monotonic clock of the last correct reading of ``name``, or None. Holds store.lock."""
        if self.store.samples[name].quality == "good":
            return self._read_at(name)
        return self.last_good.get(name)

    def invalid_names(self):
        """The variables without a valid reading now. The caller holds store.lock."""
        samples = self.store.samples
        return [name for name in self.names if samples[name].quality != "good"]

    def cause(self, name):
        """Why ``name`` has no valid reading, or "" if it has one. The caller holds store.lock."""
        quality = self.store.samples[name].quality
        if quality == "good":
            return ""
        if not self.connected:
            return "disconnected"
        if name in self.old:
            return "stale"
        fault = self.faults.get(name)
        if fault is not None:
            return "address" if isinstance(fault, AddressError) else "no_answer"
        if self.position[name] not in self.group_of:
            return "unread"
        return "uncertain" if quality == "uncertain" else "value"

    def address_text(self, name):
        if name not in self._addresses:
            tag = self.tags[name]
            self._addresses[name] = binding_summary(tag["binding"], [self.config], tag["type"])
        return self._addresses[name]

    def diagnostics(self):
        """The caller holds store.lock. See Runtime.diagnostics."""
        now = time.monotonic()
        ages = [now - at for at in self.read_at if at is not None]
        return dict(self.cycle, poll_ms=round(self.poll * 1000), groups=len(self.groups),
                    requests_total=self.past_requests + _requests(self.adapter), connected=self.connected, reconnects=self.reconnects,
                    connected_ms=_ms(now - self.connected_since) if self.connected else 0,
                    cycle_p95_ms=_ms(percentile(self.work, .95)), cycle_max_ms=_ms(max(self.work, default=None)),
                    period_p50_ms=_ms(percentile(self.periods, .5)), period_p95_ms=_ms(percentile(self.periods, .95)),
                    period_max_ms=_ms(max(self.periods, default=None)), overruns=self.overruns,
                    age_ms=_ms(max(ages, default=None)), connect_ms=self.connect_ms,
                    silent=self.connected and self.silent(now), without_data_ms=0 if self.without_data_since is None else _ms(now - self.without_data_since),
                    order_p95_ms=_ms(percentile(self.latencies, .95)), order_max_ms=_ms(max(self.latencies, default=None)))

    def _log_telemetry(self):
        t, now = self.telemetry, time.monotonic()
        if now - t["since"] < TELEMETRY_SECONDS or not t["cycles"]:
            return
        log.info("Conexión %s: %d ciclos, medio %.0f ms, peor %.0f ms (poll %d ms), %.1f peticiones/ciclo, %d errores, %d reconexiones",
                 self.id, t["cycles"], t["busy"] / t["cycles"] * 1000, t["worst"] * 1000, self.poll * 1000,
                 t["requests"] / t["cycles"], t["errors"], self.reconnects)
        t.update(cycles=0, busy=0.0, worst=0.0, requests=0, errors=0, since=now)


class AgeWatch:
    """The thread that notices what stops being read, for all the connections: that of each one
    may be precisely the one that is blocked. It sleeps until the first reading that could become
    old, so with everything working it wakes once every few seconds."""

    def __init__(self, workers):
        self.workers = [worker for worker in workers if worker.names]
        self.wake, self.stopping, self.thread = Event(), False, None

    def start(self):
        if self.workers:
            self.stopping = False
            self.wake.clear()
            self.thread = Thread(target=self._run, name="abscada-age", daemon=True)
            self.thread.start()

    def stop(self):
        thread, self.thread = self.thread, None
        if thread is not None:
            self.stopping = True
            self.wake.set()
            thread.join()   # it never waits for a device

    def _run(self):
        while not self.stopping:
            try:
                wait = min(worker.age() for worker in self.workers)
            except Exception:
                log.exception("Fallo al buscar lecturas antiguas")   # and it goes on watching
                wait = 1
            # Between two blocks, whoever waits for the store gets its turn.
            self.wake.wait(max(wait, 0.002))
            self.wake.clear()


def _requests(adapter):
    return getattr(adapter, "transport_requests", 0)


def _close(adapter):
    try:
        adapter.close()
    except Exception:
        pass
