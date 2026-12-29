"""A line whose answers do not say what they answer: a late one is never taken for another."""
import random
import socket
import struct
import threading
import time
import pytest
from abscada import modbus_rtu, serial_link
from abscada.modbus_rtu import ModbusRTU, SlaveSilent, frame
from abscada.protocol_definition import DeviceError
from abscada.serial_ascii import SerialAscii
from abscada.serial_link import Answer, NoAnswer, OutOfStep, Turns
from test_serial import Device, tcp

TIMEOUT = 0.3


class Time:
    """The clock of the simulated bus; sleeping only moves it."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Bus:
    """Slaves that answer in order, each at its own pace. Register n of slave u is worth u*1000+n,
    so the value says what was asked. ``delay(unit, idle)`` gives the seconds of the next answer
    (None: the request is lost); ``damage()`` whether it arrives broken."""

    def __init__(self, time, delay, damage=lambda: False):
        self.time, self.delay, self.damage = time, delay, damage
        self.arrivals, self.free, self.written, self.requests = [], {}, {}, []

    def write(self, data):
        now, unit = self.time.now, data[0]
        self.requests.append((now, unit, data[1]))
        idle = self.free.get(unit, 0) <= now
        delay = self.delay(unit, idle)
        if delay is None:
            return
        start, count = struct.unpack(">HH", data[2:6])
        if data[1] == 3:
            payload = bytes([count * 2]) + struct.pack(f">{count}H", *range(unit * 1000 + start, unit * 1000 + start + count))
        else:
            payload = data[2:6]
        answer = frame(unit, data[1], payload)
        if self.damage():
            answer = answer[:-1] + bytes([answer[-1] ^ 0x55])
        self.free[unit] = max(now, self.free.get(unit, 0)) + delay
        self.arrivals.append((self.free[unit], answer))
        self.arrivals.sort()

    def read(self, timeout):
        if self.arrivals and self.arrivals[0][0] <= self.time.now + timeout:
            at, data = self.arrivals.pop(0)
            self.time.now = max(self.time.now, at)
            return data
        self.time.now += timeout
        return b""

    def discard_input(self):
        dropped = 0
        while self.arrivals and self.arrivals[0][0] <= self.time.now:
            dropped += len(self.arrivals.pop(0)[1])
        return dropped

    def close(self):
        pass


@pytest.fixture
def rtu(monkeypatch):
    """``rtu(delay)``: (adapter on a simulated bus, the bus)."""
    clock = Time()
    monkeypatch.setattr(serial_link, "time", clock)
    monkeypatch.setattr(modbus_rtu, "time", clock)

    def make(delay, damage=lambda: False):
        bus = Bus(clock, delay, damage)
        monkeypatch.setattr(modbus_rtu, "Link", lambda config: bus)
        bus.open = lambda: None
        adapter = ModbusRTU(dict(timeout_ms=round(TIMEOUT * 1000), baudrate=115200))
        adapter.turns.clock = clock.monotonic
        adapter.connect()
        return adapter, bus
    return make


def address(offset, unit=1, encoding="uint16"):
    return dict(unit_id=unit, offset=offset, encoding=encoding)


@pytest.mark.parametrize("seed", range(40))
def test_no_value_of_another_variable_whatever_the_delays(rtu, seed):
    """Delays, losses and damage at random: a value is right or it is not delivered."""
    chance = random.Random(seed)

    def delay(unit, idle):
        dice = chance.random()
        if dice < 0.04:
            return None
        if dice < 0.10:                       # an answer as late as it likes
            return chance.uniform(1, 60 if idle else 4.8) * TIMEOUT
        if dice < 0.20:
            return chance.uniform(0.9, 2.2) * TIMEOUT
        return chance.uniform(0.02, 0.6) * TIMEOUT
    adapter, bus = rtu(delay, lambda: chance.random() < 0.03)
    single = [(offset, unit) for unit in (1, 2, 3) for offset in (0, 10, 20, 30)]
    good = {unit: 0 for unit in (1, 2, 3)}
    for _ in range(400):
        for offset, unit in single:
            try:
                value = adapter.read(address(offset, unit), "int")
            except DeviceError:
                continue
            assert value == unit * 1000 + offset
            good[unit] += 1
        if chance.random() < 0.1:
            try:
                adapter.write(address(chance.randrange(40), chance.randrange(1, 4)), "int", 7)
            except DeviceError:
                pass
        bus.time.now += chance.uniform(0, 0.5)
    assert min(good.values()) > 30     # and it does not stop reading: one in four answers is faulty


@pytest.mark.parametrize("factor", [1.1, 1.9, 2.5, 4, 7, 12, 40, 150])
def test_a_slave_always_slower_than_the_timeout_is_never_good(rtu, factor):
    """The bus goes on with the others, and nothing it says is given to another variable."""
    adapter, bus = rtu(lambda unit, idle: factor * TIMEOUT if unit == 1 else 0.02)
    good = 0
    started = bus.time.now
    for _ in range(300):
        for offset in (0, 10, 20):
            try:
                assert adapter.read(address(offset), "int") == 1000 + offset
            except DeviceError:
                pass
        good += adapter.read(address(5, unit=2), "int") == 2005
        bus.time.now += 0.25
    assert good == 300
    if factor < 2:
        with pytest.raises(DeviceError, match="timeout"):
            adapter.read(address(0), "int")


def test_a_late_answer_only_costs_its_own_variable(rtu):
    delays = iter([0.05, 1.1 * TIMEOUT, 0.05, 0.05])
    adapter, bus = rtu(lambda unit, idle: next(delays))
    assert adapter.read(address(0), "int") == 1000
    with pytest.raises(DeviceError, match="330 ms, más que el timeout de 300 ms"):
        adapter.read(address(10), "int")
    assert [adapter.read(address(offset), "int") for offset in (20, 10)] == [1020, 1010]
    assert len(bus.requests) == 4


def test_a_late_confirmation_still_confirms_the_order(rtu):
    adapter, bus = rtu(lambda unit, idle: 1.5 * TIMEOUT)
    adapter.write(address(0), "int", 7)
    assert not adapter.turns.owed


def test_orders_and_other_slaves_do_not_wait_for_a_debt(rtu):
    lost = {1}
    adapter, bus = rtu(lambda unit, idle: None if unit in lost else 0.02)
    started = bus.time.now
    with pytest.raises(SlaveSilent):
        adapter.read(address(0), "int")
    assert bus.time.now - started == pytest.approx(2 * TIMEOUT)      # the timeout and the silence
    lost.clear()
    started = bus.time.now
    assert adapter.read(address(0, unit=2), "int") == 2000
    adapter.write(address(0), "int", 7)           # its confirmation cannot be the reading owed
    assert bus.time.now - started < 0.1
    assert not adapter.turns.owed                 # ...and it proves that nothing else will come


def test_an_equal_answer_after_a_debt_is_dropped_and_then_silence_is_needed(rtu):
    lost = [None]
    adapter, bus = rtu(lambda unit, idle: lost.pop() if lost else 0.02)
    with pytest.raises(SlaveSilent):
        adapter.read(address(0), "int")
    bus.time.now += 1
    with pytest.raises(DeviceError, match="petición anterior"):
        adapter.read(address(10), "int")
    asked = len(bus.requests)
    with pytest.raises(DeviceError, match="sin preguntar"):
        adapter.read(address(0), "int")
    assert len(bus.requests) == asked
    bus.time.now += Turns.PATIENCE * TIMEOUT
    assert adapter.read(address(0), "int") == 1000


def test_an_answer_from_another_slave_is_not_accepted(rtu):
    adapter, bus = rtu(lambda unit, idle: 0.02)
    send = bus.write

    def other(data):
        send(data)
        at, answer = bus.arrivals.pop()
        bus.arrivals.append((at, frame(9, answer[1], answer[2:-2])))
    bus.write = other
    with pytest.raises(DeviceError):
        adapter.read(address(0), "int")
    with pytest.raises(DeviceError):
        adapter.write(address(0), "int", 5)


def test_a_line_that_never_falls_silent_fails_the_connection(rtu):
    adapter, bus = rtu(lambda unit, idle: None)
    bus.read = lambda timeout: (bus.time.sleep(min(timeout, 0.1)), b"\x00" * 8)[1]
    with pytest.raises(ConnectionError, match="silencio"):
        adapter.read(address(0), "int")


# --- Raw serial/TCP ----------------------------------------------------------------------

class Echo:
    """Answers "R" + command, in order, on its own thread; ``delay(command)`` seconds each
    (None: no answer)."""

    def __init__(self, delay):
        self.pending, self.buffer, self.sent = [], b"", []
        self.ready = threading.Condition()

        def handle(data, send):
            self.buffer += data
            *commands, self.buffer = self.buffer.split(b"\r\n")
            with self.ready:
                self.pending += [(command, send) for command in commands]
                self.ready.notify()

        def work():
            while True:
                with self.ready:
                    while not self.pending:
                        self.ready.wait()
                    command, send = self.pending.pop(0)
                if command is None:
                    return
                wait = delay(command.decode())
                if wait is not None:
                    time.sleep(wait)
                    send(b"R" + command + b"\r\n")
        self.device = Device(handle)
        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()

    def stop(self):
        with self.ready:
            self.pending.append((None, None))
            self.ready.notify()
        self.device.stop()


@pytest.mark.parametrize("seed", range(3))
def test_raw_answers_are_never_shifted(seed):
    chance = random.Random(seed)

    orders = []

    def delay(command):
        dice = chance.random()
        if command == "T" and not orders:
            orders.append(command)
            return 0          # the connector learns that this device acknowledges orders
        if dice < 0.05:
            return None
        return (chance.uniform(1.1, 4) if dice < 0.15 else chance.uniform(0, 0.4)) * 0.04
    echo = Echo(delay)
    adapter = SerialAscii(tcp(echo.device.port, suffix="\\r\\n", timeout_ms=40))
    adapter.rests.FIRST = adapter.rests.MAX = 0.05
    adapter.connect()
    good, until = 0, time.monotonic() + 5
    try:
        adapter.write(dict(function="send"), "string", "T")
        while time.monotonic() < until:
            for number in range(5):
                try:
                    value = adapter.read(dict(function="request", command=f"{number}"), "string")
                except Exception as exc:
                    assert not isinstance(exc, ConnectionError)
                    continue
                assert value == f"R{number}"
                good += 1
            if chance.random() < 0.05:
                adapter.write(dict(function="send"), "string", "T")
            time.sleep(0.02)      # the pause of the cycle
        assert good > 20
    finally:
        adapter.close()
        echo.stop()


def test_the_answer_to_an_order_is_not_the_next_value():
    """A device acknowledges the text that is sent to it; the next request is not answered by it."""
    echo = Echo(lambda command: 0.05)
    adapter = SerialAscii(tcp(echo.device.port, suffix="\\r\\n", timeout_ms=1000, on_connect="O1"))
    adapter.connect()
    try:
        assert adapter.read(dict(function="request", command="O8"), "string") == "RO8"
        adapter.write(dict(function="send"), "string", "T")
        assert adapter.read(dict(function="request", command="O8"), "string") == "RO8"
    finally:
        adapter.close()
        echo.stop()


def test_a_command_without_answer_is_asked_less_and_less(monkeypatch):
    echo = Echo(lambda command: None if command == "SIN" else 0)
    adapter = SerialAscii(tcp(echo.device.port, suffix="\\r\\n", timeout_ms=50))
    adapter.connect()
    try:
        for _ in range(3):
            with pytest.raises(Exception, match="Sin respuesta a «SIN»"):
                adapter.read(dict(function="request", command="SIN"), "string")
        assert echo.device.received.count(b"SIN") == 1
    finally:
        adapter.close()
        echo.stop()
