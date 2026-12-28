"""Connectors against devices that are slow, silent, broken or hostile, and orders that do not fit."""
import os
import socket
import struct
import threading
import time
import pytest
from abscada import pki
from abscada.ads import SLICE, AdsClient, TwinCatADS
from abscada.connectors import S7, read_groups
from abscada.modbus import ModbusTCP
from abscada.modbus_rtu import ModbusRTU, frame
from abscada.opcua import OpcUaClient
from abscada.project import Project
from abscada.protocol_definition import AddressError, DeviceError, ValueRangeError
from abscada.runtime import Runtime
from plc_simulators.ads import AdsSimulator
from test_core import wait_for
from test_s7_reads import free_port
from test_serial import Device, tcp

CMD_READ, CMD_READ_STATE, CMD_READ_WRITE = 2, 4, 9


def ads_config(port, **extra):
    return dict(dict(id="plc", protocol="ads", host="127.0.0.1", port=port, ams_net_id="127.0.0.1.1.1", timeout_ms=1000, poll_ms=50), **extra)


class CountingPlc(AdsSimulator):
    """Records the commands it serves; ``sums`` says whether it knows sum reads."""
    sums = True

    def __init__(self, count):
        super().__init__({f"MAIN.x{n}": ("INT", n) for n in range(count)}, port=0)
        self.commands, self.on_command = [], lambda name: None

    def _command(self, cmd, payload):
        group = struct.unpack_from("<I", payload)[0] if payload else 0
        name = {(CMD_READ_WRITE, 0xF080): "sum", (CMD_READ_WRITE, 0xF003): "resolve"}.get((cmd, group), {2: "read", 3: "write"}.get(cmd, "state"))
        self.commands.append(name)
        self.on_command(name)
        if name == "sum" and not self.sums:
            return struct.pack("<II", 0x701, 0)
        return super()._command(cmd, payload)


def variables(count):
    return [({"symbol": f"MAIN.x{n}", "encoding": "INT"}, "int") for n in range(count)]


@pytest.mark.parametrize("sums", [True, False])
def test_ads_requests_come_in_slices_and_are_counted(sums):
    plc = CountingPlc(500)
    plc.sums = sums
    plc.start()
    adapter = TwinCatADS(ads_config(plc.port))
    adapter.connect()
    try:
        groups = read_groups(adapter, variables(500))
        for cycle in range(2):
            values, most = {}, 0
            plc.commands.clear()
            before = adapter.transport_requests
            for read in groups:
                served = len(plc.commands)
                values.update(read())
                most = max(most, len(plc.commands) - served)
            assert values == {n: n for n in range(500)}
            assert adapter.transport_requests - before == len(plc.commands)
            if sums:
                assert plc.commands == ["resolve"] * (500 if cycle == 0 else 0) + ["sum"] and most <= SLICE
            else:
                assert plc.commands.count("read") == 500 and most == (2 if cycle == 0 else 1) * SLICE
    finally:
        adapter.close()
        plc.stop()


def test_ads_orders_are_served_while_the_symbols_are_being_read(tmp_path):
    """The order enters after a slice, not after the 500 look-ups and 500 reads of the first cycle."""
    plc, started, queued = CountingPlc(500), threading.Event(), threading.Event()
    plc.sums = False

    def on_command(name):
        if name == "resolve" and not started.is_set():
            started.set()
            queued.wait(5)
    plc.on_command = on_command
    plc.start()
    tags = [dict(name=f"V{n}", type=kind, initial=0, writable=True, binding=dict(connection="plc", version=1, address=address))
            for n, (address, kind) in enumerate(variables(500))]
    project = Project(tmp_path, dict(schema_version=1, name="ADS", startup_screen="main"), {}, tags, [ads_config(plc.port, timeout_ms=9000)],
                      {"main": dict(width=100, height=100, elements=[])}, {})
    project.validate()
    runtime = Runtime(project)
    runtime.start()
    try:
        assert started.wait(5)
        # Straight into the queue: whether an order is admitted this early is up to the runtime.
        from concurrent.futures import Future
        done = Future()
        runtime._writes["plc"].put(("V499", 7, done))
        queued.set()
        done.result(5)
        assert plc.commands[:plc.commands.index("write")].count("read") <= SLICE
        assert plc.get("MAIN.x499") == 7
    finally:
        queued.set()
        runtime.stop()
        plc.stop()


def test_ads_missing_symbols_are_not_looked_up_every_cycle(monkeypatch):
    plc = CountingPlc(3)
    plc.start()
    adapter = TwinCatADS(ads_config(plc.port))
    adapter.connect()
    try:
        groups = read_groups(adapter, variables(5))
        for cycle in range(3):
            plc.commands.clear()
            values = {}
            for read in groups:
                values.update(read())
            assert [values[n] for n in range(3)] == [0, 1, 2] and all(isinstance(values[n], AddressError) for n in (3, 4))
            assert plc.commands.count("resolve") == (5 if cycle == 0 else 0)
        plc.add("MAIN.x3", "INT", 33)
        now = time.monotonic()
        monkeypatch.setattr("abscada.ads.time.monotonic", lambda: now + 11)
        values = {}
        for read in groups:
            values.update(read())
        assert values[3] == 33 and isinstance(values[4], AddressError)
    finally:
        monkeypatch.undo()
        adapter.close()
        plc.stop()


def ads_answer(request, data, length=None, invoke=None):
    """An AMS frame for ``request``, with a false length or invoke id if given."""
    target, tport, source, sport, cmd, _, _, _, number = struct.unpack("<6sH6sHHHIII", request[6:38])
    body = struct.pack("<6sH6sHHHIII", source, sport, target, tport, cmd, 5, len(data), 0, number if invoke is None else invoke) + data
    return struct.pack("<HI", 0, len(body) if length is None else length) + body


@pytest.mark.parametrize("answer", [
    lambda request: ads_answer(request, struct.pack("<II", 0, 2) + b"\x01\x00", length=0xFFFFFFFF),   # 4 GB announced
    lambda request: ads_answer(request, struct.pack("<II", 0, 2) + b"\x01\x00")[:-1],                  # cut in the middle
    lambda request: ads_answer(request, b""),                                                          # without result code
    lambda request: ads_answer(request, struct.pack("<II", 0, 200) + b"\x01"),                         # less data than it says
    lambda request: struct.pack("<HI", 0, 4) + b"\x00" * 4,                                            # shorter than a header
], ids=["huge", "cut", "empty", "short", "headless"])
def test_ads_broken_answers_fail_the_connection_in_bounded_time(answer):
    device = Device(lambda data, send: send(answer(data)))
    client = AdsClient("127.0.0.1", "127.0.0.1.1.1", tcp_port=device.port, timeout=0.3)
    client.open()
    try:
        started = time.monotonic()
        with pytest.raises(OSError):
            client.read(0x4020, 0, 2)
        assert time.monotonic() - started < 3
    finally:
        client.close()
        device.stop()


def test_ads_does_not_reuse_a_stream_after_a_timeout():
    """The rest of a late answer would be taken for the header of the next one."""
    device = Device(lambda data, send: send(ads_answer(data, struct.pack("<II", 0, 2) + b"\x01\x00")[:20]))
    client = AdsClient("127.0.0.1", "127.0.0.1.1.1", tcp_port=device.port, timeout=0.2)
    client.open()
    try:
        with pytest.raises(OSError):
            client.read(0x4020, 0, 2)
        with pytest.raises(ConnectionError, match="no abierta"):
            client.read(0x4020, 0, 2)
    finally:
        client.close()
        device.stop()


def test_ads_endless_old_answers_do_not_hold_the_request():
    stop = threading.Event()

    def flood(data, send):
        while not stop.is_set():
            send(ads_answer(data, b"\x00" * 8, invoke=0))
            time.sleep(0.01)
    device = Device(flood)
    client = AdsClient("127.0.0.1", "127.0.0.1.1.1", tcp_port=device.port, timeout=0.3)
    client.open()
    errors = []

    def read():
        try:
            client.read(0x4020, 0, 2)
        except OSError as exc:
            errors.append(exc)
    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    thread.join(5)
    stop.set()
    alive = thread.is_alive()
    device.stop()
    assert not alive and errors


def test_ads_close_does_not_wait_for_every_handle(monkeypatch):
    plc = CountingPlc(50)
    plc.start()
    adapter = TwinCatADS(ads_config(plc.port))
    adapter.connect()
    for read in read_groups(adapter, variables(50)):
        read()
    monkeypatch.setattr("abscada.ads.RELEASE_SECONDS", 0)
    plc.commands.clear()
    adapter.close()
    assert plc.commands == [] and adapter.client is None
    plc.stop()


@pytest.mark.parametrize("make,address,kind,value", [
    (S7, "%DB1.DBW0", "int", 40000), (S7, "%DB1.DBB0", "int", -1), (S7, "%DB1.DBD0", "int", 2 ** 31), (S7, "%DB1.DBD0", "float", 1e39),
    (ModbusTCP, dict(offset=0, encoding="uint16"), "int", -1), (ModbusTCP, dict(offset=0, encoding="float32"), "float", 1e39),
    (ModbusRTU, dict(unit_id=1, offset=0, encoding="int16"), "int", 40000),
    (TwinCatADS, dict(symbol="MAIN.x", encoding="REAL"), "float", 1e39), (TwinCatADS, dict(symbol="MAIN.x", encoding="INT"), "int", 40000),
    (TwinCatADS, dict(symbol="MAIN.x", encoding="STRING", length=3), "string", "abcd")])
def test_an_order_that_does_not_fit_says_so_and_is_not_sent(make, address, kind, value):
    adapter = make({})
    with pytest.raises(ValueRangeError, match="no cabe"):
        adapter.write(address, kind, value)
    assert adapter.transport_requests == 0


def test_s7_timeout_of_the_connection_is_the_configured_one():
    """python-snap7 keeps its timeout parameters without using them: it waited 5 s."""
    pytest.importorskip("snap7")
    from snap7.server import Server
    from snap7.type import SrvArea
    silent, release = threading.Event(), threading.Event()

    class Plc(Server):
        def _read_from_memory_area(self, *args):
            if silent.is_set():
                release.wait(10)
            return super()._read_from_memory_area(*args)
    plc = Plc(log=False)
    plc.host, port = "127.0.0.1", free_port()
    plc.register_area(SrvArea.DB, 1, bytearray(10))
    plc.start(tcp_port=port)
    adapter = S7(dict(host="127.0.0.1", port=port, timeout_ms=200))
    try:
        adapter.connect()
        assert adapter.read("%DB1.DBW0", "int") == 0
        silent.set()
        started = time.monotonic()
        with pytest.raises(Exception, match="(?i)timeout"):
            adapter.read("%DB1.DBW0", "int")
        assert time.monotonic() - started < 3
    finally:
        release.set()
        adapter.close()
        plc.stop()


@pytest.mark.parametrize("reply", [
    lambda data: frame(data[0], 3, b"\x02\x00\x05"),                             # late answer to a read
    lambda data: frame(data[0], data[1], struct.pack(">HH", 9, 1)),              # another address
], ids=["function", "address"])
def test_rtu_write_needs_its_own_confirmation(reply):
    device = Device(lambda data, send: send(reply(data)))
    adapter = ModbusRTU(tcp(device.port, timeout_ms=300))
    adapter.connect()
    try:
        with pytest.raises(DeviceError):
            adapter.write(dict(unit_id=1, offset=0, encoding="int16"), "int", 7)
    finally:
        adapter.close()
        device.stop()


def test_rtu_read_rejects_the_answer_to_another_function():
    device = Device(lambda data, send: send(frame(data[0], 4, b"\x02\x00\x05")))
    adapter = ModbusRTU(tcp(device.port, timeout_ms=300))
    adapter.connect()
    try:
        with pytest.raises(DeviceError, match="no corresponde"):
            adapter.read(dict(unit_id=1, offset=0, encoding="int16"), "int")
    finally:
        adapter.close()
        device.stop()


# -- OPC UA client -----------------------------------------------------------
@pytest.fixture
def ua_server():
    """Plain asyncua server with a session timeout of one second, on its own thread."""
    pytest.importorskip("asyncua")
    import asyncio
    from asyncua import Server, ua
    ready, state = threading.Event(), {}
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    async def main():
        server = Server()
        await server.init()
        server.set_endpoint(f"opc.tcp://127.0.0.1:{port}/x")
        server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
        server.iserver.min_session_timeout_ms = server.iserver.max_session_timeout_ms = 1000
        namespace = await server.register_namespace("urn:planta")
        for name, kind in (("b", ua.VariantType.Byte), ("f", ua.VariantType.Float)):
            node = await server.nodes.objects.add_variable_with_id(ua.NodeId(name, namespace), ua.QualifiedName(name, namespace), ua.Variant(1, kind))
            await node.set_writable()
        state["stop"] = asyncio.Event()
        state["loop"] = asyncio.get_running_loop()
        async with server:
            ready.set()
            await state["stop"].wait()
    thread = threading.Thread(target=lambda: asyncio.run(main()), daemon=True)
    thread.start()
    assert ready.wait(20)
    yield dict(id="ua", protocol="opcua", endpoint=f"opc.tcp://127.0.0.1:{port}/x", security="None", timeout_ms=3000)
    state["loop"].call_soon_threadsafe(state["stop"].set)
    thread.join(10)


@pytest.fixture
def ua_client(ua_server, tmp_path):
    adapter = OpcUaClient(ua_server)
    adapter.attach(tmp_path)
    adapter.connect()
    yield adapter
    adapter.close()


def test_opcua_session_survives_a_cycle_longer_than_its_timeout(ua_client):
    assert ua_client.read("nsu=urn:planta;s=b", "int") == 1
    before = ua_client.transport_requests
    wait_for(lambda: ua_client.transport_requests >= before + 6, timeout=10)   # twice the timeout
    assert ua_client.read("nsu=urn:planta;s=b", "int") == 1


def test_opcua_order_that_does_not_fit_and_unknown_nodes(ua_client):
    for address, kind, value in (("nsu=urn:planta;s=b", "int", 300), ("nsu=urn:planta;s=f", "float", 1e39)):
        with pytest.raises(ValueRangeError, match="no cabe"):
            ua_client.write(address, kind, value)
    for address in ("nsu=urn:planta;s=nada", "nsu=urn:otra;s=b"):
        with pytest.raises(AddressError):
            ua_client.write(address, "int", 1)
        with pytest.raises(AddressError):
            ua_client.read(address, "int")


def test_opcua_asks_for_the_namespaces_once(ua_client):
    requests = [(f"nsu=urn:planta;s={name}", "int") for name in ("b", *(f"x{n}" for n in range(20)))]
    requests += [(f"nsu=urn:otra;s=x{n}", "int") for n in range(20)]
    groups = read_groups(ua_client, requests)
    for expected in (2, 1):    # namespace table and Read, then only Read
        before = ua_client.transport_requests
        keep = ua_client.keep
        keep.get_loop().call_soon_threadsafe(keep.cancel)   # its own reads do not count here
        values = groups[0]()
        assert ua_client.transport_requests - before == expected
        assert values[0] == 1 and all(isinstance(values[n], AddressError) for n in range(1, 41))


def test_opcua_client_leaves_no_thread_behind(ua_server, tmp_path):
    adapter = OpcUaClient(ua_server)
    adapter.attach(tmp_path)
    adapter.connect()
    thread = adapter.thread
    adapter.close()
    adapter.close()
    assert not thread.is_alive()
    adapter = OpcUaClient(dict(ua_server, endpoint=f"opc.tcp://127.0.0.1:{free_port()}/x"))
    adapter.attach(tmp_path)
    with pytest.raises(Exception):
        adapter.connect()
    assert not adapter.thread.is_alive()


# -- certificates ------------------------------------------------------------
def test_rejected_certificates_are_limited(tmp_path):
    """Whoever reaches the port may present a new certificate every time."""
    paths = [pki.reject(tmp_path, b"certificado %d" % n) for n in range(pki.REJECTED_MAX)]
    for age, path in enumerate(paths):
        os.utime(path, (age, age))
    newest = pki.reject(tmp_path, b"otro")
    left = set((tmp_path / "pki" / "rejected").glob("*.der"))
    assert len(left) == pki.REJECTED_MAX and newest in left and paths[0] not in left and paths[1] in left


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_private_key_is_never_readable_by_others(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "chmod", lambda *_: pytest.fail("permissions must be right from the start"))
    old = os.umask(0)
    try:
        _, key = pki.ensure_own_certificate(tmp_path, "urn:abscada:x:client", "x")
    finally:
        os.umask(old)
    assert key.stat().st_mode & 0o777 == 0o600
