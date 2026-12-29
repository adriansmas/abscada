"""Grouped reads for protocols that read address ranges (S7, Modbus TCP, Modbus RTU).

One planner and one reader for all of them. A protocol says where each variable is (``Span``),
how much fits in a request and how to read and decode a range; everything else is here:

- ``plan_blocks`` packs the variables into as few requests as possible and remembers why each
  block was not joined to the one before (Studio shows it).
- ``BlockReader`` reads those blocks. When the device refuses the *address* of a block it finds
  the variables to blame by halves, keeps the pieces that do work for the next cycles, and asks
  again for the refused ones from time to time. A link failure never splits anything.

Requests per pass over the groups: the readable pieces, plus at most ``EXTRA_PER_PASS`` spent
on finding out (halves, retries and attempts to join pieces back). Pieces left over for the next
pass deliver their last value as uncertain: they were not read, and nobody refused them.

A general fault (``DoubtfulError``) may also mean a missing address in some devices. The same
search decides: if some piece can be read, the address is to blame; if every piece down to the
last variable fails, the device is. A search that does not fit in a pass goes on 5 s later where
it was; meanwhile, and between searches (5, 10... 60 s), the group is asked for once per pass as it
was before, so a device that recovers is noticed at once.
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass

from .protocol_definition import AddressError, DeviceError, DoubtfulError, GroupError, Uncertain
from .i18n import tr

# Requests per pass spent on finding refused addresses, for the whole connection. One bad
# address among 125 registers takes at most 14: it is isolated in the same pass.
EXTRA_PER_PASS = 16
# A refused address is asked again after 5, 10, 20, 40 and then every 60 s.
RETRY_FIRST, RETRY_MAX = 5, 60


@dataclass(frozen=True)
class Span:
    """Units [start, end) of ``area`` (whatever a single request can cover) for request ``index``."""
    area: object
    start: int
    end: int
    index: int


@dataclass(frozen=True)
class Block:
    """One request. ``split`` says why it is apart from the previous block: ``area``, ``gap``
    (``detail`` units not asked for in between), ``limit`` (``detail`` units per request) or ""."""
    area: object
    spans: tuple
    split: str = ""
    detail: int = 0

    @property
    def start(self):
        return self.spans[0].start

    @property
    def end(self):
        return max(span.end for span in self.spans)

    @property
    def size(self):
        return self.end - self.start

    @property
    def indices(self):
        return [span.index for span in self.spans]


def plan_blocks(spans, limit, gap=0):
    """Group spans into blocks of one area. Ranges that overlap, touch or are at most ``gap``
    units apart share a block while it stays within ``limit(area)`` units. A value is never split."""
    blocks, members, end = [], [], 0
    split, detail = "", 0

    def close():
        if members:
            blocks.append(Block(members[0].area, tuple(members), split, detail))

    for span in sorted(spans, key=lambda s: (s.area, s.start, s.end, s.index)):
        if members:
            size = limit(span.area)
            if span.area != members[0].area:
                reason = "area", 0
            elif span.start > end + gap:
                reason = "gap", span.start - end
            elif max(end, span.end) - members[0].start > size:
                reason = "limit", size
            else:
                members.append(span)
                end = max(end, span.end)
                continue
            close()
            split, detail = reason
        members, end = [span], span.end
    close()
    return blocks


@dataclass
class _Refusal:
    error: Exception
    retry_at: float
    wait: float


class _Budget:
    """Requests left for finding out in this pass. A pass visits the groups in increasing order."""
    def __init__(self):
        self.left, self.group = 0, None

    def enter(self, group):
        if self.group is None or group <= self.group:
            self.left = EXTRA_PER_PASS
        self.group = group


class _Group:
    """What is known of one planned block.

    The block is a row of *cells*: variables with exactly the same range (the bits of a byte),
    which cannot be told apart. ``parts`` are the runs of cells the device accepts in one
    request, ``pending`` the runs still to be read, ``refused`` the cells it does not accept and
    ``cuts`` the borders between two good parts that it refuses to serve together."""

    def __init__(self, number, block, reader):
        self.number, self.area, self.reader = number, block.area, reader
        self.indices = block.indices
        self.cells = []
        for span in block.spans:
            if self.cells and self.cells[-1][:2] == (span.start, span.end):
                self.cells[-1][2].append(span.index)
            else:
                self.cells.append((span.start, span.end, [span.index]))
        self.parts = [(0, len(self.cells) - 1)]
        self.pending = deque()
        self.refused = {}
        self.cuts = {}
        self.previous = {}
        # Doubtful faults: whether this pass has seen an answer that is about addresses, how
        # many doubtful ones, and when the next search is allowed.
        self.evidence, self.doubts = False, 0
        self.search_at, self.search_wait = 0.0, 0
        self.unfinished = None   # (pending, refused) of a search that nothing has answered yet

    def _read(self, part, result):
        """Read one run of cells into ``result``; the device's refusal, or None."""
        cells = self.cells[part[0]:part[1] + 1]
        start = cells[0][0]
        try:
            data = self.reader.read(self.area, start, max(end for _, end, _ in cells) - start)
        except AddressError as exc:
            self.evidence = True
            return exc
        except DoubtfulError as exc:
            # Start a search only when it is due and there are requests for it.
            if not self.evidence and not self.doubts and (
                    self.reader.clock() < self.search_at or not self.reader.budget.left):
                raise
            self.doubts += 1
            self.fault = str(exc)
            return exc
        self.evidence = True
        for _, _, indices in cells:
            for index in indices:
                result[index] = self.reader.decode(index, self.area, start, data)
        return None

    def _refuse(self, part, error):
        """The run was refused: blame its only cell, or look into its halves."""
        first, last = part
        if first < last:
            middle = (first + last) // 2
            self.pending.extend([(first, middle), (middle + 1, last)])
            return
        known = self.refused.get(first)
        wait = min(RETRY_MAX, known.wait * 2) if known else RETRY_FIRST
        if not isinstance(error, AddressError):
            error = AddressError(str(error))
        self.refused[first] = _Refusal(error, self.reader.clock() + wait, wait)

    def read(self):
        """One pass over the block: {request index: value or error}."""
        budget = self.reader.budget
        budget.enter(self.number)
        self.evidence, self.doubts = False, 0
        known = list(self.parts), deque(self.pending), dict(self.refused), dict(self.cuts)
        try:
            result = {}
            self._read_parts(result, budget)
            if self.unfinished and self.doubts and not self.evidence:
                self.pending, self.refused = self.unfinished
            else:
                self._retry_refused()
            self.unfinished = None
            self._read_pending(result, budget)
            if self.doubts and not self.evidence:
                raise DeviceError(self.fault)
        except DeviceError as exc:
            # The device is busy, faulty, silent or lacks the function: no address is to blame.
            if self.doubts and not self.evidence:
                self._pause_search()
            self.parts, self.pending, self.refused, self.cuts = known
            raise GroupError(self.indices, str(exc)) from None
        if self.doubts == 0:
            self.search_wait = 0
        for cell, refusal in self.refused.items():
            for index in self.cells[cell][2]:
                result[index] = refusal.error
        for first, last in self.pending:
            for _, _, indices in self.cells[first:last + 1]:
                for index in indices:
                    self._postpone(index, result)
        self.previous = result
        return result

    def _pause_search(self):
        """The pass ends and nothing has been read: nobody knows yet whom to blame."""
        if self.unfinished:   # interrupted before going on with it
            wait = RETRY_FIRST
        elif self.pending:
            self.unfinished, wait = (self.pending, self.refused), RETRY_FIRST
        else:   # every variable was tried by itself: it is the device
            wait = self.search_wait = min(RETRY_MAX, self.search_wait * 2) or RETRY_FIRST
        self.search_at = self.reader.clock() + wait

    def _read_parts(self, result, budget):
        now, position = self.reader.clock(), 0
        while position < len(self.parts):
            part = self.parts[position]
            following = self.parts[position + 1] if position + 1 < len(self.parts) else None
            if following and following[0] == part[1] + 1 and budget.left and now >= self.cuts.get(part[1], 0):
                # Two good neighbours: one request for both, unless the device refuses it.
                if self._read((part[0], following[1]), result) is None:
                    self.parts[position:position + 2] = [(part[0], following[1])]
                    self.cuts.pop(part[1], None)
                    position += 1
                    continue
                budget.left -= 1
                self.cuts[part[1]] = now + RETRY_MAX
            error = self._read(part, result)
            if error is None:
                position += 1
            else:
                del self.parts[position]
                self._refuse(part, error)

    def _retry_refused(self):
        now = self.reader.clock()
        waiting = {first for first, _ in self.pending}
        self.pending.extend((cell, cell) for cell, refusal in sorted(self.refused.items())
                            if refusal.retry_at <= now and cell not in waiting)

    def _read_pending(self, result, budget):
        while self.pending and budget.left:
            part = self.pending[0]
            budget.left -= 1
            error = self._read(part, result)
            self.pending.popleft()
            if error is not None:
                self._refuse(part, error)
                continue
            self.parts.append(part)
            self.parts.sort()
            if part[0] == part[1] and self.refused.pop(part[0], None):
                # The device got it back (a longer DB, a restarted module): so may the others.
                self.refused = {cell: _Refusal(refusal.error, 0, RETRY_FIRST) for cell, refusal in self.refused.items()}

    def _postpone(self, index, result):
        value = self.previous.get(index)
        if index in result or value is None or isinstance(value, Exception):
            return   # refused before, or never read: its quality already says so
        if not isinstance(value, Uncertain):
            value = Uncertain(value, tr("Sin leer en este ciclo: buscando la dirección que rechaza el equipo"))
        result[index] = value


class BlockReader:
    """Reads the planned blocks of one connection.

    ``read(area, start, size)`` returns the data of a range; it raises ``AddressError`` when the
    device refuses the address, ``DeviceError`` when it cannot answer for another reason, and
    anything else when the link fails. ``decode(index, area, start, data)`` gives one value."""

    def __init__(self, blocks, read, decode, clock=time.monotonic):
        self.read, self.decode, self.clock = read, decode, clock
        self.budget = _Budget()
        self.blocks = [_Group(number, block, self) for number, block in enumerate(blocks)]

    def groups(self):
        """One callable per block, for ``connectors.read_groups``."""
        return [block.read for block in self.blocks]


# --------------------------------------------------------------------------
# Requests per cycle, before deploying (Studio)
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class PlannedRead:
    """One request per cycle: positions of its variables, what it reads and why it is apart."""
    indices: tuple
    description: str
    split: str = ""     # "", "area", "gap" or "limit"
    reason: str = ""    # the same for people


@dataclass(frozen=True)
class ReadPlan:
    """What a connection asks for every cycle. ``variables`` are the names, by position."""
    variables: tuple
    reads: tuple
    notes: tuple = ()

    @property
    def requests(self):
        return len(self.reads)


def describe_blocks(blocks, describe, unit, gap):
    """``PlannedRead`` of each block; ``describe(block)`` and ``unit(area)`` name the protocol's things."""
    reads = []
    for block in blocks:
        reason = {"": "", "area": tr("otra zona de memoria"),
                  "gap": tr("hueco de {size} {unit}; se leen huecos de hasta {gap}", size=block.detail, unit=unit(block.area), gap=gap),
                  "limit": tr("una petición admite {size} {unit}", size=block.detail, unit=unit(block.area))}[block.split]
        reads.append(PlannedRead(tuple(block.indices), describe(block), block.split, reason))
    return reads


def describe_chunks(count, size, description):
    """Requests of up to ``size`` variables each, wherever they are."""
    return [PlannedRead(tuple(range(start, min(start + size, count))), description, "limit" if start else "",
                        tr("una petición admite {size} {unit}", size=size, unit=tr("variables")) if start else "")
            for start in range(0, count, size)]
