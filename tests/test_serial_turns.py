"""A line whose answers do not say what they answer: a late one is never taken for another."""
import random
import socket
import struct
import threading
import time
import pytest
from abscada import modbus_rtu, serial_link
from abscada.connection_diagnostics import read_once
from abscada.connectors import read_groups
from abscada.modbus_rtu import ModbusRTU, SlaveSilent, frame
from abscada.protocol_definition import AddressError, DeviceError, NotYet
from abscada.serial_ascii import SerialAscii
from abscada.serial_link import Turns
from test_core import wait_for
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
    """A converter and the slaves behind it, which answer in order, each at its own pace. What a
    slave answers reaches whoever is connected when it arrives. Register n of slave u is worth
    u*1000+n, so the value says what was asked; those in ``missing`` do not exist.
    ``delay(unit, idle)`` gives the seconds of the next answer (None: the request is lost),
    ``damage()`` whether it arrives broken, and ``others(unit)`` what a slave does with a function
    it does not know: "exception", "mute", "answer" or "always 3" (whatever it is asked)."""

    def __init__(self, time):
        self.time, self.missing, self.connection = time, set(), 0
        self.delay, self.damage = lambda unit, idle: 0.02, lambda: False
        self.others = lambda unit: "exception"
        self.arrivals, self.free, self.requests = [], {}, []

    def cut(self):
        self.connection += 1

    def answer(self, unit, function, data):
        start, count = struct.unpack(">HH", data[2:6])
        if function in (5, 6, 16):
            return frame(unit, function, data[2:6])
        if self.others(unit) == "always 3":
            function, count = 3, min(count, 125)
        if function != 3 and self.others(unit) != "answer":
            return frame(unit, function | 0x80, b"\x01") if self.others(unit) == "exception" else None
        if function == 3 and self.missing & set(range(start, start + count)):
            return frame(unit, function | 0x80, b"\x02")
        if function < 3:
            return frame(unit, function, bytes([(count + 7) // 8]) + bytes((count + 7) // 8))
        return frame(unit, function, bytes([count * 2]) + struct.pack(f">{count}H", *(value % 65536 for value in range(unit * 1000 + start, unit * 1000 + start + count))))

    def ask(self, data):
        now, unit = self.time.now, data[0]
        self.requests.append((now, unit, data[1]))
        delay = self.delay(unit, self.free.get(unit, 0) <= now)
        answer = self.answer(unit, data[1], data)
        if delay is None or answer is None:
            return
        if self.damage():
            answer = answer[:-1] + bytes([answer[-1] ^ 0x55])
        self.free[unit] = max(now, self.free.get(unit, 0)) + delay
        self.arrivals.append((self.free[unit], answer))
        self.arrivals.sort()


class Wire:
    """``serial_link.Link`` of one client of the converter."""

    def __init__(self, bus):
        self.bus, self.connection = bus, None

    def open(self):
        self.connection = self.bus.connection

    def check(self):
        if self.connection != self.bus.connection:
            raise ConnectionError("cortada")

    def write(self, data):
        self.check()
        self.bus.ask(data)

    def read(self, timeout):
        self.check()
        bus = self.bus
        if bus.arrivals and bus.arrivals[0][0] <= bus.time.now + timeout:
            at, data = bus.arrivals.pop(0)
            bus.time.now = max(bus.time.now, at)
            return data
        bus.time.now += timeout
        return b""

    def discard_input(self):
        self.check()
        dropped = 0
        while self.bus.arrivals and self.bus.arrivals[0][0] <= self.bus.time.now:
            dropped += len(self.bus.arrivals.pop(0)[1])
        return dropped

    def close(self):
        pass


class Scada:
    """What the runtime does with a connection: a new adapter for each one, and pauses."""

    def __init__(self, bus):
        self.bus, self.connect = bus, None
        self.restart()

    def restart(self):
        self.adapter = ModbusRTU(dict(timeout_ms=round(TIMEOUT * 1000), baudrate=115200))
        self.adapter.connect()

    def read(self, offset, unit=1, encoding="uint16"):
        return self.adapter.read(address(offset, unit, encoding), "int")

    def write(self, offset, unit=1, value=7):
        self.adapter.write(address(offset, unit), "int", value)


@pytest.fixture
def plant(monkeypatch):
    """A SCADA on a simulated bus, in simulated time."""
    clock = Time()
    monkeypatch.setattr(serial_link, "time", clock)
    monkeypatch.setattr(modbus_rtu, "time", clock)
    monkeypatch.setattr(Turns.__init__, "__defaults__", (clock.monotonic,))
    random.seed(1)
    bus = Bus(clock)
    monkeypatch.setattr(modbus_rtu, "Link", lambda config: Wire(bus))
    return Scada(bus)


def address(offset, unit=1, encoding="uint16"):
    return dict(unit_id=unit, offset=offset, encoding=encoding)


VARIABLES = [(offset, unit, encoding) for unit in (1, 2, 3)
             for offset, encoding in ((0, "uint16"), (10, "uint16"), (20, "uint32"), (30, "uint32"), (40, "uint16"))]


def right(value, offset, unit, encoding):
    first = unit * 1000 + offset
    return value == (first if encoding == "uint16" else first * 65536 + first + 1)


def everything(plant):
    """Read every variable once, as a cycle does: how many were delivered. None may be another's."""
    good = 0
    for offset, unit, encoding in VARIABLES:
        try:
            value = plant.read(offset, unit, encoding)
        except DeviceError:
            continue
        except AddressError:
            assert offset in plant.bus.missing
            continue
        assert right(value, offset, unit, encoding), (offset, unit, value)
        good += 1
    return good


@pytest.mark.parametrize("others", ["exception", "mute", "answer", "always 3"])
@pytest.mark.parametrize("seed", [*range(18), 43, 71])
def test_no_value_of_another_variable_whatever_happens(plant, seed, others):
    """Delays, losses, damage, cuts with answers on their way, reconnections and restarts at
    random: a value is right or it is not delivered. And when the line works again, so does all."""
    chance, bus = random.Random(seed), plant.bus
    random.seed(seed)
    bus.missing, bus.others = {40} if seed % 2 else set(), lambda unit: others
    reconnection = 2.0                      # what the runtime waits: 2 to 30 s
    hostile = seed % 3 / 2                  # from nearly healthy to one answer in four

    def delay(unit, idle):
        dice = chance.random()
        if dice < 0.04 * hostile:
            return None
        if dice < 0.10 * hostile:           # as late as it likes: up to six reconnections
            return chance.uniform(1, 40 if idle else 4.8) * TIMEOUT
        if dice < 0.20 * hostile:
            return chance.uniform(0.9, 2.2) * TIMEOUT
        return chance.uniform(0.02, 0.6) * TIMEOUT
    bus.delay, bus.damage = delay, lambda: chance.random() < 0.03 * hostile
    wire = Wire.write

    def write(self, data):
        wire(self, data)
        if chance.random() < 0.01:          # the cut comes with the answer on its way
            bus.cut()
    plant.adapter.link.__class__.write, good = write, 0
    try:
        for _ in range(250):
            try:
                good += everything(plant)
                if chance.random() < 0.2:
                    try:
                        plant.write(chance.randrange(40), chance.randrange(1, 4))
                    except DeviceError:
                        pass
            except ConnectionError:
                bus.time.now += chance.choice([0, reconnection, chance.uniform(0, 4 * reconnection)])
                plant.restart()
            if chance.random() < 0.02:
                bus.cut()                   # while nobody asks: it is opened again in silence
            if chance.random() < 0.02:
                plant.restart()             # another program, that knows nothing
            bus.time.now += chance.uniform(0, 0.5)
    finally:
        Wire.write = wire
    assert good > 50
    bus.delay, bus.damage = lambda unit, idle: 0.02, lambda: False
    deadline = bus.time.now + 90            # rests of up to 30 s, and the ways to get in step
    while bus.time.now < deadline:
        try:
            good = everything(plant)
        except ConnectionError:
            plant.restart()
        bus.time.now += 0.25
    assert good == len(VARIABLES) - (3 if bus.missing else 0)


@pytest.mark.parametrize("late", [n / 10 for n in range(0, 130, 13)])
@pytest.mark.parametrize("cuts", [1, 2, 3, 4])
def test_an_answer_of_the_connection_before(plant, late, cuts):
    """The answer that was on its way when the line was cut comes at any moment afterwards."""
    bus = plant.bus
    assert everything(plant) == len(VARIABLES)
    for _ in range(cuts):
        delays = [late]
        bus.delay = lambda unit, idle: delays.pop() if delays else 0.02
        bus.ask(frame(1, 3, struct.pack(">HH", 10, 1)))
        bus.cut()
        bus.time.now += 2
        plant.restart()
        everything(plant)
    good = 0
    for _ in range(300):
        good = everything(plant)
        bus.time.now += 0.25
    assert good == len(VARIABLES)


@pytest.mark.parametrize("pending", range(1, 9))
@pytest.mark.parametrize("wanted", ["uint16", "uint32", "float64"])
def test_what_another_program_left_pending(plant, pending, wanted):
    """Killed without a word: several equal readings are answered to the next one."""
    for seed in range(40):
        random.seed(seed)
        size = {"uint16": 1, "uint32": 2, "float64": 4}[wanted]
        for n in range(pending):
            plant.bus.ask(frame(1, 3, struct.pack(">HH", 100 + 10 * n, size)))
        plant.restart()
        for _ in range(4):
            try:
                assert plant.read(0, encoding="uint16") == 1000
                break
            except DeviceError:
                pass
        else:
            pytest.fail("never in step")


@pytest.mark.parametrize("factor", [1.1, 1.9, 2.5, 4, 7, 12, 40, 150])
def test_a_slave_always_slower_than_the_timeout_is_never_good(plant, factor):
    """The bus goes on with the others, and nothing it says is given to another variable."""
    plant.bus.delay = lambda unit, idle: factor * TIMEOUT if unit == 1 else 0.02
    good = 0
    for _ in range(300):
        for offset in (0, 10, 20):
            with pytest.raises(DeviceError):
                plant.read(offset)
        try:
            good += plant.read(5, unit=2) == 2005
        except DeviceError:
            pass
        plant.bus.time.now += 0.25
    assert good > 270
    if factor < 2:
        with pytest.raises(DeviceError, match="timeout"):
            plant.read(0)


def test_opening_costs_four_requests_per_slave(plant):
    for unit in (1, 2):
        for offset in (0, 10, 20):
            assert plant.read(offset, unit) == unit * 1000 + offset
    assert [unit for _, unit, _ in plant.bus.requests] == [1] * 7 + [2] * 7
    assert plant.bus.time.now < 1000.4


@pytest.mark.parametrize("others", ["exception", "mute", "answer", "always 3"])
def test_a_slave_that_refuses_every_reading_says_why(plant, others):
    plant.bus.others, plant.bus.missing = lambda unit: others, set(range(100))
    for _ in range(200):
        try:
            plant.read(0)
        except AddressError as exc:
            assert "excepción Modbus 2" in str(exc)
            break
        except DeviceError:
            plant.bus.time.now += 0.25
    else:
        pytest.fail("the reason never came")


def test_a_late_answer_only_costs_its_own_variable(plant):
    plant.read(0)
    delays = iter([0.05, 1.1 * TIMEOUT, 0.05, 0.05])
    plant.bus.delay, asked = lambda unit, idle: next(delays), len(plant.bus.requests)
    assert plant.read(0) == 1000
    with pytest.raises(DeviceError, match="330 ms, más que el timeout de 300 ms"):
        plant.read(10)
    assert [plant.read(offset) for offset in (20, 10)] == [1020, 1010]
    assert len(plant.bus.requests) == asked + 4


# -- orders --------------------------------------------------------------------------------

def test_a_late_confirmation_still_confirms_the_order(plant):
    plant.read(0)
    plant.bus.delay = lambda unit, idle: 1.5 * TIMEOUT
    plant.write(0)
    assert not plant.adapter.turns.doubts


def test_the_confirmation_of_an_order_never_confirms_another(plant):
    """Same function and address, another value: the first one is confirmed when the second waits."""
    plant.read(0)
    delays = [10 * TIMEOUT]
    plant.bus.delay = lambda unit, idle: delays.pop() if delays else None    # the second is lost
    with pytest.raises(DeviceError):
        plant.write(0, value=1)
    plant.bus.time.now = plant.bus.free[1] - 0.1
    with pytest.raises(DeviceError):
        plant.write(0, value=2)


@pytest.mark.parametrize("restart", [True, False], ids=["another program", "same connection"])
def test_an_order_after_opening_is_sent_once_and_confirmed_by_its_own_answer(plant, restart):
    plant.read(0)
    plant.bus.delay = lambda unit, idle: 3
    plant.bus.ask(frame(1, 16, struct.pack(">HHB", 0, 1, 2) + b"\0\1"))      # equal, and pending
    if restart:
        plant.restart()
    else:
        plant.bus.cut()
    plant.bus.delay = lambda unit, idle: 0.02 if plant.bus.requests[-1][2] != 16 else None
    plant.bus.time.now += 2.8
    with pytest.raises(DeviceError, match="orden enviada, sin confirmar|no responde"):   # not by the old one
        plant.write(0)
    assert [function for _, _, function in plant.bus.requests].count(16) == 2
    plant.bus.delay = lambda unit, idle: 0.02
    plant.write(0)
    assert [function for _, _, function in plant.bus.requests].count(16) == 3


def test_a_missing_address_does_not_delay_the_first_values(plant):
    """The block is refused: the check does not use parts of it, that might be refused as well."""
    plant.bus.missing = {37}
    values = {}
    for read in read_groups(plant.adapter, [(address(offset), "int") for offset in range(100)]):
        values.update(read())
    assert {offset for offset, value in values.items() if value == 1000 + offset} == set(range(100)) - {37}
    assert isinstance(values[37], AddressError)


def test_the_check_of_a_reading_at_the_end_of_the_area(plant):
    """There is no room for longer readings after the last register: they begin before it."""
    plant.adapter.turns.ways[1] = 0
    assert plant.read(65535) == (1000 + 65535) % 65536
    checks = [plant.adapter._check(1, 3, 65535, 1).ways[0]() for _ in range(50)]
    assert all(len({request.detail for request in check}) == 3 for check in checks)
    assert all(sum(struct.unpack(">HH", request.data[2:6])) <= 65536 for check in checks for request in check)


def test_an_order_that_cannot_be_confirmed_says_that_it_was_sent(plant):
    bus = plant.bus
    bus.others, bus.missing = lambda unit: "mute", {1, 2, 3, 4}
    with pytest.raises(DeviceError, match="orden enviada, sin confirmar"):
        plant.write(0)
    assert [function for _, _, function in bus.requests].count(16) == 1


def test_an_order_is_sent_even_if_the_slave_is_in_doubt(plant):
    """The release of a push button is always tried."""
    plant.read(0)
    plant.bus.delay = lambda unit, idle: None
    with pytest.raises(SlaveSilent):
        plant.read(0)
    with pytest.raises(DeviceError):
        plant.write(0)
    assert plant.bus.requests[-1][2] == 16


def test_orders_and_other_slaves_do_not_wait_for_a_doubt(plant):
    for unit in (1, 2):
        plant.read(0, unit)
    lost = {1}
    plant.bus.delay = lambda unit, idle: None if unit in lost else 0.02
    started = plant.bus.time.now
    with pytest.raises(SlaveSilent):
        plant.read(0)
    assert plant.bus.time.now - started == pytest.approx(2 * TIMEOUT, abs=0.01)      # the timeout and the silence
    lost.clear()
    started = plant.bus.time.now
    assert plant.read(0, unit=2) == 2000
    plant.write(0)                                # its confirmation cannot be the reading pending
    assert plant.bus.time.now - started < 0.1
    assert not plant.adapter.turns.doubts         # ...and it proves that nothing else will come


def test_a_slave_that_does_not_answer_the_check_is_listened_to(plant):
    bus = plant.bus
    bus.others, bus.missing = lambda unit: "mute", {1, 2, 3, 4}
    started = bus.time.now
    while True:
        try:
            assert plant.read(0) == 1000
            break
        except DeviceError:
            bus.time.now += 0.1
    assert bus.time.now - started < 15
    bus.cut()
    for _ in range(3):                      # both checks and the reading that begins the listening
        with pytest.raises(NotYet, match="comprobación|petición anterior"):
            plant.read(0)
    asked = len(bus.requests)
    with pytest.raises(NotYet, match="sin preguntar"):
        plant.read(0)
    assert len(bus.requests) == asked
    bus.time.now += Turns.PATIENCE * TIMEOUT
    assert plant.read(0) == 1000


def test_an_answer_from_another_slave_is_not_accepted(plant):
    answer = plant.bus.answer
    plant.read(0)
    plant.bus.answer = lambda unit, function, data: answer(9, function, data)
    with pytest.raises(DeviceError):
        plant.read(0)
    with pytest.raises(DeviceError):
        plant.write(0)


def test_a_line_that_never_falls_silent_fails_the_connection(plant):
    bus = plant.bus
    plant.adapter.link.read = lambda timeout: (bus.time.sleep(min(timeout, 0.1)), b"\x00" * 8)[1]
    with pytest.raises(ConnectionError, match="silencio"):
        plant.read(0)


# --- Raw serial/TCP ----------------------------------------------------------------------

class Echo:
    """Answers "R" + command, in order, on its own thread; ``delay(command)`` seconds each
    (None: no answer)."""

    def __init__(self, delay):
        self.pending, self.buffer = [], b""
        self.ready = threading.Condition()

        def handle(data, send):
            self.buffer += data
            *commands, self.buffer = self.buffer.split(b"\r\n")
            with self.ready:
                self.pending += commands
                self.ready.notify()

        def work():
            while True:
                with self.ready:
                    while not self.pending:
                        self.ready.wait()
                    command = self.pending.pop(0)
                if command is None:
                    return
                wait = delay(command.decode())
                if wait is not None:
                    time.sleep(wait)
                    try:              # to whoever is connected now, as a converter does
                        self.device.clients[-1].sendall(b"R" + command + b"\r\n")
                    except OSError:
                        pass
        self.device = Device(handle)
        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()

    def stop(self):
        with self.ready:
            self.pending.append(None)
            self.ready.notify()
        self.device.stop()


@pytest.mark.parametrize("seed", range(3))
def test_raw_answers_are_never_shifted(seed):
    chance = random.Random(seed)

    def delay(command):
        dice = chance.random()
        if dice < 0.05:
            return None
        return (chance.uniform(1.1, 4) if dice < 0.15 else chance.uniform(0, 0.4)) * 0.04
    echo = Echo(delay)

    def connect():
        """The runtime again, or another program: nothing is known of what was asked before."""
        adapter = SerialAscii(tcp(echo.device.port, suffix="\\r\\n", timeout_ms=40))
        adapter.rests.FIRST = adapter.rests.MAX = 0.05
        adapter.connect()
        return adapter
    adapter = connect()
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
            if chance.random() < 0.03:
                adapter.link.write(b"9\r\n")          # cut with a request on its way
                adapter.close()
                time.sleep(chance.uniform(0, 0.3))
                adapter = connect()
            time.sleep(0.02)      # the pause of the cycle
        assert good > 20
    finally:
        adapter.close()
        echo.stop()


def test_the_answer_to_an_order_is_not_the_next_value():
    """A device acknowledges the text that is sent to it; the next request is not answered by it."""
    echo = Echo(lambda command: 0.05)
    adapter = SerialAscii(tcp(echo.device.port, suffix="\\r\\n", timeout_ms=200, on_connect="O1"))
    adapter.connect()
    try:
        assert read_once(adapter, dict(address=dict(function="request", command="O8")), "string", 5) == "RO8"
        adapter.write(dict(function="send"), "string", "T")
        assert adapter.read(dict(function="request", command="O8"), "string") == "RO8"
    finally:
        adapter.close()
        echo.stop()


def test_raw_line_is_in_doubt_when_it_is_opened():
    """What the program before asked comes after connecting: it is nobody's value."""
    echo = Echo(lambda command: 0.15 if command == "OLD" else 0.01)
    before = SerialAscii(tcp(echo.device.port, suffix="\\r\\n", timeout_ms=100))
    before.connect()
    before.link.write(b"OLD\r\n")
    wait_for(lambda: b"OLD" in echo.device.received)
    before.close()
    adapter = SerialAscii(tcp(echo.device.port, suffix="\\r\\n", timeout_ms=100))
    adapter.connect()
    try:
        assert read_once(adapter, dict(address=dict(function="request", command="O8")), "string", 5) == "RO8"
    finally:
        adapter.close()
        echo.stop()


def test_a_command_without_answer_is_asked_less_and_less(monkeypatch):
    echo = Echo(lambda command: None if command == "SIN" else 0)
    adapter = SerialAscii(tcp(echo.device.port, suffix="\\r\\n", timeout_ms=50))
    adapter.connect()
    try:
        for _ in range(3):
            with pytest.raises(AddressError, match="Sin respuesta a «SIN»"):
                adapter.read(dict(function="request", command="SIN"), "string")
        assert echo.device.received.count(b"SIN") == 1
    finally:
        adapter.close()
        echo.stop()


@pytest.mark.parametrize("late", [0.25, 0.45, 0.9])
def test_the_first_late_answer_to_an_order_is_nobodys_value(late):
    """Nothing says beforehand that this device acknowledges what is sent to it."""
    echo = Echo(lambda command: late if command == "T" else 0.01)
    adapter = SerialAscii(tcp(echo.device.port, suffix="\\r\\n", timeout_ms=100))
    adapter.connect()
    try:
        assert read_once(adapter, dict(address=dict(function="request", command="0")), "string", 5) == "R0"
        adapter.write(dict(function="send"), "string", "T")
        until, good = time.monotonic() + 15, 0
        while good < 20 and time.monotonic() < until:
            for number in range(3):
                try:
                    value = adapter.read(dict(function="request", command=f"{number}"), "string")
                except (DeviceError, AddressError):
                    continue
                assert value == f"R{number}"
                good += 1
            time.sleep(0.01)
        assert good >= 20          # and they do come back
    finally:
        adapter.close()
        echo.stop()


def test_a_device_that_never_answers_orders_can_be_declared():
    """Nothing is waited for: the values go on at once after an order."""
    echo = Echo(lambda command: None if command == "T" else 0.01)
    adapter = SerialAscii(tcp(echo.device.port, suffix="\\r\\n", timeout_ms=200, sent_answer="never"))
    adapter.connect()
    try:
        address = dict(address=dict(function="request", command="0"))
        assert read_once(adapter, address, "string", 5) == "R0"
        adapter.write(dict(function="send"), "string", "T")
        started = time.monotonic()
        assert adapter.read(address["address"], "string") == "R0" and time.monotonic() - started < 0.2
    finally:
        adapter.close()
        echo.stop()
