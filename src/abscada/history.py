"""Undo and redo as reversible edits, not as copies of the project. No Qt.

``History`` keeps the project as it was after the last recorded change, one immutable block
of bytes per document collection, and compares the live project with it. A recorded step holds
only the pieces that changed (``Splice``), as bytes: nothing in the history is ever a live
object, so editing the project cannot alter a past state and undoing cannot tie two states
together. The steps are limited by number and by memory.

``marshal`` is used because it is exact where ``==`` is not: 1, 1.0 and true are different
values, and the order of keys (fields of a type, order of the screens) is part of the state.
The bytes live in memory only and are never written to a file.
"""
import marshal
from dataclasses import dataclass, field, fields

MAX_STEPS = 100
MAX_BYTES = 64 * 1024 * 1024
# Pairs of items that differ inside a longer list: beyond this the stretch is replaced whole.
MAX_PAIRED = 64
# Not edited in Studio: where the project is and what the session knows of its files.
LOCATION = {"root", "manifest_file", "disk"}


def pack(value):
    return marshal.dumps(value, 2)   # version 2 does not depend on how objects are shared


unpack = marshal.loads


@dataclass(frozen=True)
class Splice:
    """Inside the container at ``path``, the items at ``start`` were replaced."""
    path: tuple
    start: int
    removed: bytes
    inserted: bytes

    @property
    def size(self):
        return len(self.removed) + len(self.inserted) + 200   # with the objects that hold them


@dataclass
class Changes:
    """What differs between two states: collections, entries of each one and how to go both ways."""
    splices: dict = field(default_factory=dict)      # collection -> [Splice]
    packed: dict = field(default_factory=dict)       # collection -> its bytes after the change
    entries: dict = field(default_factory=dict)      # collection -> keys whose content changed; None: the set of keys changed

    @property
    def fields(self):
        return set(self.splices)

    def __bool__(self):
        return bool(self.splices)

    def only_inside(self, collection, key):
        """Nothing changed except the content of that document."""
        return self.fields == {collection} and self.entries[collection] == {key}


def pack_collection(value):
    """A whole collection. The items of a list go each on its own: in a list of 10 000 variables
    the ones that differ are found without unpacking the others."""
    return [pack(item) for item in value] if type(value) is list else pack(value)


def unpack_collection(packed):
    return [unpack(item) for item in packed] if type(packed) is list else unpack(packed)


def _differing(a, b):
    """``(start, end of a, end of b)`` of the stretch where two lists differ."""
    shortest = min(len(a), len(b))
    start = 0
    while start < shortest and a[start] == b[start]:
        start += 1
    end = 0
    while end < shortest - start and a[-1 - end] == b[-1 - end]:
        end += 1
    return start, len(a) - end, len(b) - end


def _compare(x, y, path, out):
    """Splices that turn the value ``x``, at ``path``, into ``y``."""
    if type(x) is type(y) and type(x) in (dict, list) and x and y:
        (_compare_dicts if type(x) is dict else _compare_lists)(x, y, path, out)
    else:
        out.append(Splice(path[:-1], path[-1], pack([x]), pack([y])))


def _compare_lists(old, new, path, out):
    _compare_packed([pack(item) for item in old], [pack(item) for item in new], path, out)


def _compare_packed(a, b, path, out):
    """Two lists, given by their packed items."""
    start, stop_a, stop_b = _differing(a, b)
    if stop_a != stop_b or stop_a - start > MAX_PAIRED:
        out.append(Splice(path, start, pack([unpack(item) for item in a[start:stop_a]]), pack([unpack(item) for item in b[start:stop_b]])))
        return
    for i in range(start, stop_a):
        if a[i] != b[i]:
            _compare(unpack(a[i]), unpack(b[i]), path + (i,), out)


def _compare_dicts(old, new, path, out):
    before, after = list(old.items()), list(new.items())
    a, b = [pack(item) for item in before], [pack(item) for item in after]
    start, stop_a, stop_b = _differing(a, b)
    if stop_a != stop_b or any(before[i][0] != after[i][0] for i in range(start, stop_a)):
        out.append(Splice(path, start, pack(before[start:stop_a]), pack(after[start:stop_b])))
        return
    for i in range(start, stop_a):
        if a[i] == b[i]:
            continue
        key, x, y = before[i][0], before[i][1], after[i][1]
        if type(x) is type(y) and type(x) in (dict, list) and x and y:
            _compare(x, y, path + (key,), out)
        else:
            out.append(Splice(path, i, pack(before[i:i + 1]), pack(after[i:i + 1])))


def _apply(holder, splice, backwards):
    container = holder
    for step in splice.path:
        container = container[step]
    old, new = (splice.inserted, splice.removed) if backwards else (splice.removed, splice.inserted)
    items = list(container.items()) if type(container) is dict else container
    items[splice.start:splice.start + len(unpack(old))] = unpack(new)
    if type(container) is dict:
        container.clear()
        container.update(items)


def _apply_packed(packed, splice, backwards):
    """The packed collection after ``splice``; its path starts at the collection (0)."""
    if type(packed) is not list or not splice.path:      # the collection itself, or not a list
        holder = [unpack_collection(packed)]
        _apply(holder, splice, backwards)
        return pack_collection(holder[0])
    if len(splice.path) == 1:                            # whole items
        old, new = (splice.inserted, splice.removed) if backwards else (splice.removed, splice.inserted)
        stop = splice.start + len(unpack(old))
        return packed[:splice.start] + [pack(item) for item in unpack(new)] + packed[stop:]
    index = splice.path[1]                               # inside one item
    item = [unpack(packed[index])]
    _apply(item, Splice((0,) + splice.path[2:], splice.start, splice.removed, splice.inserted), backwards)
    return packed[:index] + [pack(item[0])] + packed[index + 1:]


@dataclass
class Step:
    splices: dict
    before: int      # identifiers of the states it joins
    after: int

    @property
    def size(self):
        return sum(splice.size for splices in self.splices.values() for splice in splices)


class History:
    def __init__(self, project, max_steps=MAX_STEPS, max_bytes=MAX_BYTES):
        self.max_steps, self.max_bytes = max_steps, max_bytes
        self.names = [f.name for f in fields(project) if f.name not in LOCATION]
        self.reset(project)

    def reset(self, project):
        """Forget every step: ``project`` is the saved state."""
        self.past, self.future = [], []
        self.packed = {name: pack_collection(getattr(project, name)) for name in self.names}
        self.state = self.saved = self._last_state = 0

    # --- comparing with the live project ----------------------------------------------------

    def changes(self, project):
        """What the live project has that is not recorded yet."""
        result = Changes()
        for name in self.names:
            value = getattr(project, name)
            packed, before = pack_collection(value), self.packed[name]
            if packed == before:
                continue
            result.packed[name] = packed
            out = result.splices[name] = []
            if type(packed) is type(before) is list:
                result.entries[name] = None
                _compare_packed(before, packed, (0,), out)
            else:
                old = unpack_collection(before)
                result.entries[name] = self._entries(old, value)
                _compare(old, value, (0,), out)
        return result

    @staticmethod
    def _entries(old, new):
        if type(old) is not dict or type(new) is not dict or list(old) != list(new):
            return None
        return {key for key in old if pack(old[key]) != pack(new[key])}

    def record(self, changes):
        """Add ``changes`` (just returned by ``changes()``) as one step."""
        self._last_state += 1
        self.past.append(Step(changes.splices, self.state, self._last_state))
        self.state = self._last_state
        self.packed.update(changes.packed)
        self.future.clear()
        self._trim()

    def restore(self, project):
        """Take the live project back to the last recorded state; returns the collections replaced."""
        replaced = set()
        for name in self.names:
            try:
                same = pack_collection(getattr(project, name)) == self.packed[name]
            except ValueError:   # something that is not project data was put in it
                same = False
            if not same:
                setattr(project, name, unpack_collection(self.packed[name]))
                replaced.add(name)
        return replaced

    def _trim(self):
        """Drop the oldest steps beyond the limits; the last one always stays."""
        size = sum(step.size for step in self.past)
        while len(self.past) > 1 and (len(self.past) > self.max_steps or size > self.max_bytes):
            size -= self.past.pop(0).size

    @property
    def size(self):
        """Bytes held by the steps, without the current state."""
        return sum(step.size for step in self.past + self.future)

    # --- moving -------------------------------------------------------------------------------

    def _move(self, project, step, backwards):
        result = Changes()
        for name, splices in step.splices.items():
            packed = before = self.packed[name]
            for splice in splices:      # in any order: they are in different places, whose paths no other moves
                packed = _apply_packed(packed, splice, backwards)
            self.packed[name] = result.packed[name] = packed
            result.splices[name] = splices
            value = unpack_collection(packed)
            result.entries[name] = None if type(packed) is list else self._entries(unpack_collection(before), value)
            setattr(project, name, value)
        self.state = step.before if backwards else step.after
        return result

    def undo(self, project):
        """Go back one step; returns the Changes, empty when there is nothing to undo."""
        if not self.past:
            return Changes()
        step = self.past.pop()
        self.future.append(step)
        return self._move(project, step, True)

    def redo(self, project):
        if not self.future:
            return Changes()
        step = self.future.pop()
        self.past.append(step)
        return self._move(project, step, False)

    # --- what is on disk ------------------------------------------------------------------------

    def mark_saved(self):
        self.saved = self.state

    @property
    def is_saved(self):
        return self.state == self.saved
