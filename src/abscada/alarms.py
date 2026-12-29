"""Alarm state machine, in memory. Acknowledgement belongs to occurrences, not PLC commands."""
import json
from .i18n import tr


def condition(alarm, value, active=False):
    op = alarm["condition"]
    threshold = alarm.get("threshold", 0)
    band = alarm.get("hysteresis", 0) if active else 0
    if op == "true":
        return value is True
    if op == "false":
        return value is False
    if op == "high":
        return value >= threshold-band
    if op == "low":
        return value <= threshold+band
    if op == "equal":
        return value == threshold
    return value != threshold


class Occurrence:
    """One activation of an alarm. ``id`` is its row in the archive once it has been written."""
    __slots__ = ("alarm", "value", "entered_at", "returned_at", "ack_required", "id", "unqueued", "started", "acknowledged")

    def __init__(self, alarm, value, entered_at, ack_required, id=None, started=None):
        self.alarm, self.value, self.entered_at, self.ack_required, self.id = alarm, value, entered_at, ack_required, id
        self.returned_at = None
        self.unqueued = False   # there was no room to write it (see Operations)
        self.started = started  # monotonic clock of its entry; None if a previous run saw it
        self.acknowledged = None   # (when, by whom)

    def end(self, monotonic, wall):
        """It returns at ``wall``. If the clock was put back meanwhile that would be before its
        entry: then what it lasted, by the clock nobody changes, is what counts."""
        if wall < self.entered_at:
            wall = self.entered_at + (0 if self.started is None else monotonic - self.started)
        self.returned_at = wall

    @classmethod
    def restored(cls, row, definition):
        """The occurrence of a row of the archive; ``definition`` is None if the alarm was removed."""
        try:
            value = json.loads(row["value"])
        except ValueError:
            value = None
        alarm = definition or dict(id=row["alarm_id"], message=row["message"], category=row["category"],
                                   priority=row["priority"], tag=row["tag"])
        occurrence = cls(alarm, value, row["entered_at"], row["ack_required"], row["id"])
        occurrence.returned_at = row["returned_at"]
        if row["ack_at"] is not None:
            occurrence.acknowledged = (row["ack_at"], row["ack_by"] or "")
        return occurrence


class AlarmEngine:
    """Evaluates every change in the order it was acquired, in memory, without waiting for anyone.

    It is told each change with its two clocks: ``monotonic`` measures the delays and ``wall``
    dates the events. Delays that ended before a change are resolved before applying it, so the
    result depends only on what was acquired and when, not on when this code or the archive ran.
    ``emit(event, occurrence)`` receives «incoming» and «outgoing».
    """
    def __init__(self, definitions, emit, open_occurrences=()):
        """``open_occurrences``: rows of the archive still active or waiting for acknowledgement."""
        self.definitions = {a["id"]: a for a in definitions if a.get("enabled", True)}
        self.emit = emit
        self.active, self.unacknowledged = {}, set()
        for row in open_occurrences:
            definition = self.definitions.get(row["alarm_id"])
            occurrence = Occurrence.restored(row, definition)
            if row["returned_at"] is None and definition:
                self.active[row["alarm_id"]] = occurrence
            if row["ack_required"] and row["ack_at"] is None:
                self.unacknowledged.add(occurrence)
        self.samples = {}
        self.pending = {}   # alarm id -> (wanted state, monotonic and wall clock when its delay ends)
        self.next_due = float("inf")   # never later than the first pending delay
        self.by_tag = {}
        for alarm in self.definitions.values():
            self.by_tag.setdefault(alarm["tag"], []).append(alarm)

    def observe(self, tag, sample, monotonic, wall):
        self.advance(monotonic)
        self.samples[tag] = sample
        for alarm in self.by_tag.get(tag, ()):
            self.evaluate(alarm, sample, monotonic, wall)

    def evaluate(self, alarm, sample, monotonic, wall):
        key = alarm["id"]
        active = key in self.active
        if alarm["condition"] == "bad_quality":
            # The only condition about the data itself: no valid value, for whatever reason.
            wanted = sample.quality != "good"
        elif sample.quality != "good":
            # Losing the data is not a return of the process: keep the state, cancel delays.
            self.pending.pop(key, None)
            return
        else:
            wanted = condition(alarm, sample.value, active)
        if wanted == active:
            self.pending.pop(key, None)
        elif key not in self.pending:   # otherwise its delay is already running
            delay = alarm.get("on_delay_ms" if wanted else "off_delay_ms", 0)/1000
            if delay <= 0:
                self.change(alarm, wanted, monotonic, wall)
            else:
                self.pending[key] = (wanted, monotonic+delay, wall+delay)
                self.next_due = min(self.next_due, monotonic+delay)

    def advance(self, monotonic):
        """Resolve the delays that ended up to ``monotonic``, each at the time it ended."""
        if monotonic < self.next_due:
            return
        for due, key in sorted((due, key) for key, (_, due, _) in self.pending.items() if due <= monotonic):
            wanted, due, wall = self.pending.pop(key)
            self.change(self.definitions[key], wanted, due, wall)
        self.next_due = min((due for _, due, _ in self.pending.values()), default=float("inf"))

    def change(self, alarm, wanted, monotonic, wall):
        if wanted:
            occurrence = Occurrence(alarm, self.samples[alarm["tag"]].value, wall, alarm.get("ack_required", True), started=monotonic)
            self.active[alarm["id"]] = occurrence
            if occurrence.ack_required:
                self.unacknowledged.add(occurrence)
            self.emit("incoming", occurrence)
        else:
            occurrence = self.active.pop(alarm["id"])
            occurrence.end(monotonic, wall)
            self.emit("outgoing", occurrence)

    def acknowledged(self, instances, at, actor):
        instances = set(instances)
        for occurrence in [o for o in self.unacknowledged if o.id is not None and o.id in instances]:
            occurrence.acknowledged = (at, actor)
            self.unacknowledged.discard(occurrence)

    def occurrences(self):
        """Those active or waiting for an acknowledgement, by order of entry."""
        return sorted({*self.active.values(), *self.unacknowledged}, key=lambda o: o.entered_at)

    def summary(self):
        return dict(active=len(self.active), unacknowledged=len(self.unacknowledged))


def state(row):
    pending = row["ack_required"] and row["ack_at"] is None
    if row["returned_at"] is not None:
        return tr("Retornada · pendiente ACK") if pending else tr("Cerrada")
    if pending:
        return tr("Activa · pendiente ACK")
    return tr("Activa") if row["ack_at"] is None else tr("Activa · reconocida")
