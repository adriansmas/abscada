"""Current sample of every variable and the one sequence in which they change.

Every change, whoever makes it (a connection, a script, the HMI, an OPC UA client), is numbered,
stamped, stored and handed to its watchers inside one critical section. No consumer can see two
changes in another order than the store, so the last thing told is always the value held here.
Nothing in that section waits for a disk, a network or another thread.
"""
from __future__ import annotations

import logging
import time
from threading import Lock
from typing import NamedTuple

log = logging.getLogger("abscada.runtime")

# Changes kept for ``changes(since)``; a consumer further behind refreshes everything.
CHANGE_LOG = 100_000
# The log is trimmed in blocks of this size: the last CHANGE_LOG changes are always there.
CHANGE_BLOCK = 25_000
KEEP = object()   # keep the current value, change only quality and error


class Sample(NamedTuple):
    value: object
    quality: str
    timestamp: float   # wall clock at which this value, quality or error appeared
    error: str = ""


class Transition(NamedTuple):
    sequence: int      # position in the single sequence of changes of the Runtime
    name: str
    sample: Sample


class Transitions(NamedTuple):
    items: list        # Transition, oldest first
    lost: int = 0      # changes that did not fit since the previous read
    gap: int | None = None   # index in ``items`` of the first one after the lost ones


def same_value(a, b):
    """Equal and of the same type: 1, 1.0 and True are different readings."""
    return type(a) is type(b) and a == b


class TagStore:
    def __init__(self, tags):
        now = time.time()
        # Held for a few microseconds per variable; code called from a watcher runs inside it.
        self.lock = Lock()
        self.samples = {name: Sample(tag["initial"], "uncertain" if tag.get("binding") else "good", now)
                        for name, tag in tags.items()}
        self._log, self._log_base = [], 0
        self._watchers = {}   # name -> tuple of functions(sequence, name, sample, monotonic)
        self.watcher_failures, self._failed = 0, set()

    # -- changes -----------------------------------------------------------
    def set_many(self, updates):
        """Store ``(name, value, quality, error)`` readings. One equal to the current sample
        (value, quality and error) keeps it: nothing changed, nobody is told.
        True if something changed."""
        with self.lock:
            return self.apply(updates)

    def apply(self, updates):
        """``set_many`` for a caller that holds ``lock``, to change something else with it."""
        # Read inside the section: the order of the clocks is the order of the changes.
        now, monotonic = time.time(), time.monotonic()
        samples, log, watchers = self.samples, self._log, self._watchers
        before = len(log)
        for name, value, quality, error in updates:
            current = samples[name]
            if value is KEEP:
                value = current[0]
            if current[1] == quality and current[3] == error and same_value(current[0], value):
                continue
            sample = samples[name] = Sample(value, quality, now, error)
            log.append(name)
            if name in watchers:
                for watcher in watchers[name]:
                    try:
                        watcher(self._log_base + len(log), name, sample, monotonic)
                    except Exception as exc:   # its fault, not that of who writes nor of the other changes
                        self._watcher_failed(name, exc)
        changed = len(log) > before
        excess = len(log) - CHANGE_LOG
        if excess >= CHANGE_BLOCK:
            del log[:excess]
            self._log_base += excess
        return changed

    def _watcher_failed(self, name, exc):
        self.watcher_failures += 1
        if name not in self._failed:   # once per variable: it may fail at every change
            self._failed.add(name)
            log.error("Fallo de un observador al cambiar %s", name, exc_info=exc)

    def watch(self, names, watcher):
        """Call ``watcher(sequence, name, sample, monotonic)`` at every change of ``names``,
        inside the critical section: it must be short, never block and never use the store. If it
        fails, the error goes to the log and everybody else gets the change all the same.
        The caller holds ``lock``, so it can read the starting samples without missing a change."""
        for name in names:
            self._watchers[name] = self._watchers.get(name, ()) + (watcher,)

    def unwatch(self, names, watcher):
        """The caller holds ``lock``."""
        for name in names:
            left = tuple(w for w in self._watchers.get(name, ()) if w != watcher)
            if left:
                self._watchers[name] = left
            else:
                self._watchers.pop(name, None)

    # -- reading -----------------------------------------------------------
    def snapshot(self):
        with self.lock:
            return dict(self.samples)

    def sample(self, name):
        return self.samples[name]   # one dictionary read: atomic without the lock

    def select(self, names):
        """The samples of ``names``, all of the same instant, in their order."""
        with self.lock:
            samples = self.samples
            return [samples[name] for name in names]

    @property
    def revision(self):
        with self.lock:
            return self._log_base + len(self._log)

    def changes(self, since):
        """``(revision, names)``; ``names`` is None when ``since`` is None or too old."""
        with self.lock:
            return self._changes(since)

    def _changes(self, since):
        revision = self._log_base + len(self._log)
        if since is None or since < self._log_base:
            return revision, None
        return revision, set(self._log[since - self._log_base:])

    def updates(self, since):
        """``(revision, samples, complete)`` of one instant: the samples changed after ``since``,
        or all of them (``complete`` True) when that is no longer known."""
        with self.lock:
            revision, names = self._changes(since)
            if names is None:
                return revision, dict(self.samples), True
            return revision, {name: self.samples[name] for name in names}, False

    def subscribe(self, names, capacity=50_000):
        return Subscription(self, names, capacity)


class Subscription:
    """Every change of some variables, in order, kept until ``read()`` takes them.

    The first ``read()`` starts with the current sample of each variable. At most ``capacity``
    changes wait. When it is full the ones already waiting are kept, the following ones are
    counted as lost, and ``read()`` ends with the current sample of every variable that lost
    something: the consumer sees where the hole is and still finishes with the real value.
    ``close()`` it when it is no longer used.
    """
    def __init__(self, store, names, capacity):
        self.store, self.names, self.capacity = store, tuple(dict.fromkeys(names)), capacity
        with store.lock:
            revision = store._log_base + len(store._log)
            self._items = [Transition(revision, name, store.samples[name]) for name in self.names]
            self._missed, self._lost = set(), 0
            store.watch(self.names, self._changed)

    def _changed(self, sequence, name, sample, monotonic):
        # Once something is lost everything goes to the hole until it is read: order is kept.
        if self._missed or len(self._items) >= self.capacity:
            self._missed.add(name)
            self._lost += 1
        else:
            self._items.append(Transition(sequence, name, sample))

    def read(self):
        with self.store.lock:
            items, self._items = self._items, []
            lost, self._lost = self._lost, 0
            missed, self._missed = self._missed, set()
            if not missed:
                return Transitions(items)
            gap, revision = len(items), self.store._log_base + len(self.store._log)
            items.extend(Transition(revision, name, self.store.samples[name]) for name in self.names if name in missed)
            return Transitions(items, lost, gap)

    def close(self):
        with self.store.lock:
            self.store.unwatch(self.names, self._changed)
            self._items, self._missed, self._lost = [], set(), 0
