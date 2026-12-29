"""One wrong address only spoils its own variable (S7, Modbus TCP and RTU), against TCP servers."""
import struct
import pytest
from abscada.block_reads import EXTRA_PER_PASS, RETRY_FIRST, RETRY_MAX, BlockReader, Span, plan_blocks
from abscada.connectors import S7, read_groups, read_plan
from abscada.modbus import ModbusTCP
from abscada.modbus_rtu import ModbusRTU, frame
from abscada.project import Project
from abscada.protocol_definition import AddressError, DeviceError, GroupError, Uncertain
from abscada.runtime import Runtime
from test_core import wait_for
from test_s7_reads import free_port
from test_serial import Device, tcp


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(BlockReader.__init__, "__defaults__", (clock,))
    return clock


class Table:
    """Registers 0..999 worth 1000 + offset. ``bad`` do not exist; a request may not cross ``walls``."""

    def __init__(self):
        self.bad, self.walls, self.requests, self.fault = set(), set(), [], None
        self.refusal = 2

    def serve(self, start, count):
        """The values, or the Modbus exception code."""
        self.requests.append((start, count))
        if self.fault:
            return self.fault
        if self.bad & set(range(start, start + count)) or any(start < wall < start + count for wall in self.walls):
            return self.refusal
        return [1000 + offset for offset in range(start, start + count)]


class ModbusTcpDevice:
    def __init__(self, table):
        def handle(data, send):
            count = struct.unpack(">H", data[10:12])[0]
            answer = table.serve(struct.unpack(">H", data[8:10])[0], count)
            pdu = bytes((data[7] | 0x80, answer)) if isinstance(answer, int) else bytes((data[7], count * 2)) + struct.pack(f">{count}H", *answer)
            send(data[:4] + struct.pack(">H", len(pdu) + 1) + data[6:7] + pdu)
        self.device = Device(handle)
        self.adapter = ModbusTCP(dict(host="127.0.0.1", port=self.device.port, timeout_ms=2000))

    address = staticmethod(lambda offset: (dict(offset=offset, encoding="uint16"), "int"))


class ModbusRtuDevice:
    def __init__(self, table):
        def handle(data, send):
            count = struct.unpack(">H", data[4:6])[0]
            answer = table.serve(struct.unpack(">H", data[2:4])[0], count) if data[1] == 3 else 1
            send(frame(data[0], data[1] | 0x80, bytes([answer])) if isinstance(answer, int) else
                 frame(data[0], data[1], bytes([count * 2]) + struct.pack(f">{count}H", *answer)))
        self.device = Device(handle)
        self.adapter = ModbusRTU(tcp(self.device.port, timeout_ms=2000))

    def begin(self):
        self.adapter.read(*self.address(0))     # the check of a line just opened is not counted

    address = staticmethod(lambda offset: (dict(unit_id=1, offset=offset, encoding="uint16"), "int"))


class S7Device:
    """python-snap7's own server; each "register" is a word of DB1 and 2 bytes of address."""

    def __init__(self, table):
        pytest.importorskip("snap7")
        from snap7.server import Server
        from snap7.type import SrvArea

        class Plc(Server):
            def _read_from_memory_area(self, area, db_number, start, count):
                answer = table.serve(start // 2, count // 2)
                if isinstance(answer, int):
                    return {2: 0x05, 6: 0x01}[answer], bytearray()
                return 0xFF, bytearray(struct.pack(f">{count // 2}h", *answer))
        self.device = Plc(log=False)
        self.device.host = "127.0.0.1"
        self.device.register_area(SrvArea.DB, 1, bytearray(2000))
        port = free_port()
        self.device.start(tcp_port=port)
        self.adapter = S7(dict(host="127.0.0.1", port=port, timeout_ms=2000))

    address = staticmethod(lambda offset: (f"%DB1.DBW{offset * 2}", "int"))


class Bench:
    def __init__(self, kind):
        self.table = Table()
        self.server = kind(self.table)
        self.adapter = self.server.adapter
        self.adapter.connect()
        getattr(self.server, "begin", lambda: None)()

    def prepare(self, *offsets):
        self.offsets = offsets
        self.groups = read_groups(self.adapter, [self.server.address(offset) for offset in offsets])

    def cycle(self):
        """Read every group once: ({offset: value}, requests the device received)."""
        self.table.requests.clear()
        before, values = self.adapter.transport_requests, {}
        for read in self.groups:
            values.update(read())
        assert self.adapter.transport_requests - before == len(self.table.requests)
        return {self.offsets[index]: value for index, value in values.items()}, len(self.table.requests)

    def good(self, values):
        assert all(value == 1000 + offset for offset, value in values.items() if not isinstance(value, Exception))
        return {offset for offset, value in values.items() if not isinstance(value, Exception)}

    def close(self):
        self.adapter.close()
        self.server.device.stop()


@pytest.fixture(params=[ModbusTcpDevice, ModbusRtuDevice, S7Device])
def bench(request, clock):
    bench = Bench(request.param)
    yield bench
    bench.close()


def test_one_missing_address_is_found_in_the_first_pass_and_costs_one_request_more(bench):
    bench.table.bad = {37}
    bench.prepare(*range(100))
    values, requests = bench.cycle()
    assert bench.good(values) == set(range(100)) - {37}
    assert isinstance(values[37], AddressError)
    assert requests <= 1 + EXTRA_PER_PASS
    for _ in range(10):   # the pieces are joined back, never across the refused address
        values, requests = bench.cycle()
        assert bench.good(values) == set(range(100)) - {37} and isinstance(values[37], AddressError)
    assert requests == 2 and bench.table.requests == [(0, 37), (38, 62)]


def test_limits_of_the_memory_and_unreadable_gaps(bench):
    # The DB (or the table) ends at 50 and nobody can read 20..24, which no variable asks for.
    bench.adapter.config.update(gap_registers=5, gap_bytes=32)
    bench.table.bad = set(range(50, 1000)) | set(range(20, 25))
    asked = [*range(10, 20), *range(25, 55)]
    bench.prepare(*asked)
    assert len(bench.groups) == 1
    for _ in range(8):
        values, requests = bench.cycle()
        assert bench.good(values) | {o for o in values if o >= 50} == set(asked)
        assert not any(isinstance(values[offset], AddressError) for offset in asked if offset < 50 and offset in values)
    assert bench.good(values) == {offset for offset in asked if offset < 50}
    assert bench.table.requests == [(10, 10), (25, 25)]


def test_two_tables_that_cannot_be_read_in_one_request(bench, clock):
    bench.table.walls = {16}
    bench.prepare(*range(32))
    for _ in range(8):
        values, _ = bench.cycle()
        assert bench.good(values) == set(range(32))
    assert bench.table.requests == [(0, 16), (16, 16)]
    # The device is replaced by one that serves both: found out at the next retry.
    bench.table.walls = set()
    assert bench.cycle()[1] == 2
    clock.now += RETRY_MAX
    values, _ = bench.cycle()
    assert bench.good(values) == set(range(32)) and bench.table.requests == [(0, 32)]


def test_refused_addresses_are_asked_again_later_and_later_and_recover(bench, clock):
    bench.table.bad = set(range(1000))
    bench.prepare(0, 1, 2, 3)
    for _ in range(4):
        values, _ = bench.cycle()
    assert all(isinstance(value, AddressError) for value in values.values()) and len(values) == 4
    assert bench.cycle()[1] == 0            # nothing readable: nothing asked until the retry
    clock.now += RETRY_FIRST
    assert bench.cycle()[1] == 4
    clock.now += RETRY_FIRST
    assert bench.cycle()[1] == 0            # the wait doubled
    bench.table.bad = {3}
    clock.now += RETRY_FIRST
    for _ in range(4):
        values, _ = bench.cycle()
    assert bench.good(values) == {0, 1, 2} and isinstance(values[3], AddressError)
    assert bench.table.requests == [(0, 3)]


def test_exploration_is_limited_per_pass_and_never_shows_an_old_value_as_good(bench):
    offsets = [*range(100), *range(200, 300)]
    bench.prepare(*offsets)
    planned = len(bench.groups)
    assert bench.good(bench.cycle()[0]) == set(offsets)
    bench.table.bad = set(range(0, 300, 2))    # half of the memory disappears while running
    worst, uncertain = 0, 0
    for _ in range(40):
        readable = sum(len(block.parts) for block in bench.groups[0].__self__.reader.blocks)
        values, requests = bench.cycle()
        worst = max(worst, requests - readable)
        for offset, value in values.items():
            if isinstance(value, Uncertain):
                uncertain += 1
                assert value.value == 1000 + offset and value.reason
            elif not isinstance(value, Exception):
                assert offset % 2 and value == 1000 + offset
        assert set(values) == set(offsets)
    assert 0 < worst <= EXTRA_PER_PASS and uncertain
    assert {offset for offset, value in values.items() if not isinstance(value, Exception)} == {o for o in offsets if o % 2}
    assert requests == 100 and planned == len(bench.groups)


def test_a_device_fault_does_not_split_anything(bench):
    bench.prepare(*range(50))
    bench.table.fault = 6      # busy
    for _ in range(3):
        bench.table.requests.clear()
        with pytest.raises(GroupError) as failed:
            bench.groups[0]()
        assert sorted(failed.value.indices) == list(range(50)) and len(bench.table.requests) == 1
    bench.table.fault = None
    assert bench.good(bench.cycle()[0]) == set(range(50)) and bench.table.requests == [(0, 50)]


@pytest.fixture(params=[ModbusTcpDevice, ModbusRtuDevice])
def modbus(request, clock):
    bench = Bench(request.param)
    yield bench
    bench.close()


def test_general_fault_for_a_missing_register_is_told_from_a_faulty_device(modbus, clock):
    """Exception 4: some devices answer it for a register they do not have."""
    table = modbus.table
    table.bad, table.refusal = {37}, 4
    modbus.prepare(*range(100))
    values, requests = modbus.cycle()
    assert modbus.good(values) == set(range(100)) - {37} and isinstance(values[37], AddressError)
    assert requests <= 1 + EXTRA_PER_PASS
    for _ in range(8):
        values, _ = modbus.cycle()
    assert table.requests == [(0, 37), (38, 62)]

    # Now the device breaks down: everything fails and no address gets the blame.
    table.fault = 4

    def failing():
        table.requests.clear()
        with pytest.raises(GroupError) as failed:
            modbus.groups[0]()
        assert sorted(failed.value.indices) == list(range(100))
        return len(table.requests)
    assert failing() <= 2 + EXTRA_PER_PASS
    assert [failing() for _ in range(5)] == [1] * 5      # and it is not searched again...
    clock.now += RETRY_FIRST
    assert failing() > 1 and failing() == 1              # ...until it is time to go on with it
    table.fault = None
    values, _ = modbus.cycle()                           # what was learnt is still valid
    assert modbus.good(values) == set(range(100)) - {37} and (0, 37) in table.requests


def test_faulty_device_from_the_start_blames_no_address(modbus, clock):
    modbus.table.fault = 4
    modbus.prepare(*range(20))

    def failing():
        modbus.table.requests.clear()
        with pytest.raises(GroupError, match="(?i)fallo del esclavo|slave device failure"):
            modbus.groups[0]()
        return len(modbus.table.requests)
    asked = []
    for _ in range(400):
        clock.now += 0.5
        asked.append(failing())
    searches = [n for n in asked if n > 1]
    # 39 runs in the tree of 20 variables: the first is asked for in every pass anyway.
    assert searches[:3] == [17, 17, 1 + 38 - 32] and max(searches) == 17
    assert len(searches) == 3 * 6      # 6 whole searches in 200 s, 5, 10, 20, 40 and 60 s apart
    modbus.table.fault = None
    assert modbus.good(modbus.cycle()[0]) == set(range(20)) and modbus.table.requests == [(0, 20)]


@pytest.mark.parametrize("missing", [
    set(range(1, 40, 2)), set(range(40)) - {39}, set(range(40)) - {5, 6, 7}, set(range(125)) - {77}],
    ids=["one in two", "all but the last", "all but three", "all but one of 125"])
def test_general_fault_never_hides_the_variables_that_can_be_read(modbus, clock, missing):
    """However many are missing, the search goes on where it was until it finds the good ones."""
    table = modbus.table
    table.bad, table.refusal = missing, 4
    count = 125 if 77 not in missing and len(missing) == 124 else 40
    modbus.prepare(*range(count))
    values = {}
    for _ in range(240):               # two minutes
        clock.now += 0.5
        table.requests.clear()
        try:
            values = modbus.cycle()[0]
        except GroupError:
            assert not values          # once found, they are not lost again
        assert len(table.requests) <= 1 + EXTRA_PER_PASS + len(modbus.good(values))
    assert modbus.good(values) == set(range(count)) - missing
    assert all(isinstance(values[offset], AddressError) for offset in missing)


def test_a_device_that_recovers_is_noticed_in_the_middle_of_a_search(modbus, clock):
    modbus.table.fault = 4
    modbus.prepare(*range(100))
    for _ in range(3):
        with pytest.raises(GroupError):
            modbus.cycle()
        clock.now += RETRY_FIRST
    modbus.table.fault = None
    assert modbus.good(modbus.cycle()[0]) == set(range(100)) and modbus.table.requests == [(0, 100)]


def test_a_lost_link_does_not_split_anything(bench):
    bench.prepare(*range(50))
    bench.cycle()
    bench.table.requests.clear()
    bench.server.device.stop()
    failures = []

    def lost():
        try:
            bench.groups[0]()
        except Exception as exc:
            failures.append(exc)
        return failures
    wait_for(lost)    # python-snap7's server may still answer a request while it stops
    assert not isinstance(failures[0], (AddressError, DeviceError, GroupError))
    assert set(bench.table.requests) <= {(0, 50)}


def test_a_silent_slave_costs_one_timeout_and_is_not_split():
    asked = []
    device = Device(lambda data, send: asked.append(data[0]))
    adapter = ModbusRTU(tcp(device.port, timeout_ms=100))
    adapter.connect()
    try:
        address = lambda offset: (dict(unit_id=2, offset=offset, encoding="int16"), "int")
        groups = adapter.prepare_reads([address(offset) for offset in (0, 1, 2, 3, 50, 51)])
        assert len(groups) == 2
        for read in groups * 2:
            with pytest.raises(GroupError, match="no responde"):
                read()
        assert asked == [2]
    finally:
        adapter.close()
        device.stop()


def test_bits_of_one_byte_are_not_told_apart(clock):
    calls = []

    def read(area, start, size):
        calls.append((start, size))
        raise AddressError("no existe")
    spans = [Span("db", 3, 4, bit) for bit in range(8)] + [Span("db", 4, 5, 8)]
    reader = BlockReader(plan_blocks(spans, lambda area: 100), read, None)
    assert set(reader.groups()[0]()) == set(range(9))
    assert calls == [(3, 2), (3, 1), (4, 1)]


def test_runtime_marks_and_blocks_only_the_missing_variable(tmp_path):
    table = Table()
    table.bad = {2}
    server = ModbusTcpDevice(table)
    variables = [dict(name=f"V{offset}", type="int", initial=0, writable=True, binding=dict(
        connection="plc", version=1, address=dict(area="holding_registers", offset=offset, encoding="uint16"))) for offset in range(4)]
    connection = dict(id="plc", protocol="modbus_tcp", host="127.0.0.1", port=server.device.port, poll_ms=50, timeout_ms=2000)
    project = Project(tmp_path, dict(schema_version=1, name="Bloques", startup_screen="main"), {}, variables,
                      [connection], {"main": dict(width=100, height=100, elements=[])}, {})
    project.validate()
    runtime = Runtime(project)
    runtime.start()
    try:
        wait_for(lambda: runtime.sample("V2").quality == "bad")
        wait_for(lambda: all(runtime.sample(name).quality == "good" for name in ("V0", "V1", "V3")))
        assert runtime.sample("V3").value == 1003
        with pytest.raises(Exception, match="Dirección con error"):
            runtime.write("V2", 5).result(3)
        with pytest.raises(Exception, match="Escritura Modbus fallida"):   # it reaches the device
            runtime.write("V1", 5).result(3)
    finally:
        runtime.stop()
        server.device.stop()


# -- requests per cycle before deploying -------------------------------------
def tags(protocol_address, *items):
    return {f"T{n}": dict(type=kind, binding=dict(connection="c", address=protocol_address(item)))
            for n, (item, kind) in enumerate(items)} | {"Interna": dict(type="int")}


def test_plan_says_how_many_requests_and_why():
    plan = read_plan(dict(id="c", protocol="s7", gap_bytes=8), tags(str, ("%DB1.DBW0", "int"), ("%DB1.DBW8", "int"),
                     ("%DB1.DBW40", "int"), ("%DB2.DBW0", "int"), ("%DB2.DBD4", "float")))
    assert plan.requests == 3 and plan.variables == ("T0", "T1", "T2", "T3", "T4")
    assert [(read.indices, read.split) for read in plan.reads] == [((0, 1), ""), ((2,), "gap"), ((3, 4), "area")]
    assert "30 bytes" in plan.reads[1].reason and not plan.notes
    long = read_plan(dict(id="c", protocol="s7"), tags(str, *((f"%DB1.DBD{4 * n}", "float") for n in range(100))))
    assert [read.split for read in long.reads] == ["", "limit"] and "222 bytes" in long.reads[1].reason and long.notes
    register = lambda offset: dict(offset=offset, encoding="int16")
    modbus = read_plan(dict(id="c", protocol="modbus_tcp"), tags(register, (0, "int"), (1, "int"), (3, "int"), *((n, "int") for n in range(4, 200))))
    assert [read.split for read in modbus.reads] == ["", "gap", "limit"] and "125 registros" in modbus.reads[2].reason
    rtu = read_plan(dict(id="c", protocol="modbus_rtu"), tags(lambda unit: dict(unit_id=unit, offset=0, encoding="int16"), (1, "int"), (2, "int")))
    assert [read.description for read in rtu.reads] == ["#1 · holding_registers[0]", "#2 · holding_registers[0]"]
    for protocol, address in (("ads", lambda n: f"MAIN.x{n}"), ("opcua", lambda n: f"ns=2;i={n}")):
        plan = read_plan(dict(id="c", protocol=protocol), tags(address, *((n, "int" if protocol == "opcua" else "float") for n in range(501))))
        assert plan.requests == 2 and plan.notes and plan.reads[1].split == "limit"
    serial = read_plan(dict(id="c", protocol="serial_ascii"), tags(
        lambda function: dict(function=function, command="Q"), ("rx", "string"), ("request", "string")))
    assert [read.indices for read in serial.reads] == [(1,)]
    assert read_plan(dict(id="other", protocol="s7"), tags(str, ("%DB1.DBW0", "int"))).requests == 0
    with pytest.raises(ValueError):
        read_plan(dict(id="c", protocol="s7"), tags(str, ("%MW0", "int")))


def test_the_plan_is_what_the_adapter_reads(bench):
    offsets = [0, 1, 2, 60, 61, 300]
    bench.prepare(*offsets)
    protocol = {"ModbusTcpDevice": "modbus_tcp", "ModbusRtuDevice": "modbus_rtu", "S7Device": "s7"}[type(bench.server).__name__]
    requests = [bench.server.address(offset) for offset in offsets]
    plan = read_plan(dict(bench.adapter.config, id="c", protocol=protocol),
                     {f"T{n}": dict(type=kind, binding=dict(connection="c", address=address)) for n, (address, kind) in enumerate(requests)})
    assert plan.requests == len(bench.groups) == bench.cycle()[1] == 3
