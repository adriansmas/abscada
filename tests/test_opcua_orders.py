"""What an OPC UA client writes is an order; what clients read comes only from the source.

Real sessions of asyncua's own client against the server of the runtime. The device is a double
whose answers the test controls."""
import asyncio
import os
import threading
from dataclasses import replace
import pytest

pytest.importorskip("asyncua")
from asyncua import Client, ua
from abscada import opcua_server
from abscada.opcua_server import default_server
from abscada.protocol_definition import ValueRangeError
from abscada.runtime import Runtime
from abscada.security import UserStore, default_security, users_path
from abscada.storage import ArchiveReader, database_path
from test_core import wait_for
from test_opcua import free_port
from test_operations import operational_project  # noqa: F401  (fixture)

CODES = ua.StatusCodes
PASSWORD = "clave-del-mes-1"


class Device:
    """Holds one value per offset. ``accept`` decides what a write does."""

    def __init__(self):
        self.values = {0: 10, 1: 20, 2: 0}
        self.written, self.accept = [], lambda offset, value: value
        self.link = True

    def connect(self):
        if not self.link:
            raise ConnectionError("sin red")

    def close(self):
        pass

    def read(self, address, kind):
        if not self.link:
            raise ConnectionError("sin red")
        return self.values[address["offset"]]

    def write(self, address, kind, value):
        self.written.append((address["offset"], value))
        self.values[address["offset"]] = self.accept(address["offset"], value)

    def ignores(self, offset, value):
        return self.values[offset]


class Subscriber:
    def __init__(self):
        self.seen = []
        self.news = asyncio.Event()

    def datachange_notification(self, node, value, data):
        status = data.monitored_item.Value.StatusCode.value
        self.seen.append((node.nodeid.Identifier, value, status))
        self.news.set()

    async def until(self, name, value, timeout=5):
        async with asyncio.timeout(timeout):
            while not any(n == name and v == value for n, v, _ in self.seen):
                self.news.clear()
                await self.news.wait()

    def values(self, name):
        return [value for n, value, _ in self.seen if n == name]


class Plant:
    def __init__(self, project, runtime, device):
        self.project, self.runtime, self.device = project, runtime, device

    def client(self, user="mes"):
        client = Client(f"opc.tcp://127.0.0.1:{self.project.opcua_server['port']}/abscada", timeout=5)
        if user:
            client.set_user(user)
            client.set_password(PASSWORD)
        return client

    def node(self, client, name):
        return client.get_node(ua.NodeId(name, self.runtime.opcua.namespace))

    async def subscribe(self, client, *names):
        handler = Subscriber()
        subscription = await client.create_subscription(20, handler)
        await subscription.subscribe_data_change_many([self.node(client, name) for name in names])
        for name in names:
            await handler.until(name, self.runtime.sample(name).value)
        # Without what was published before the first reading.
        handler.seen = [item for item in handler.seen if item[1] is not None]
        return handler

    async def beat(self, *subscribers):
        """Change another variable in the device and wait for it to arrive: every notification
        caused before is already in ``seen``."""
        self.device.values[2] += 1
        for subscriber in subscribers:
            await subscriber.until("Beat", self.device.values[2])

    async def write(self, client, *orders):
        """One Write service with several nodes: the status name of each one."""
        def item(name, value, kind=ua.VariantType.Int64, **more):
            node = name if isinstance(name, ua.NodeId) else ua.NodeId(name, self.runtime.opcua.namespace)
            return ua.WriteValue(**{**dict(NodeId=node, AttributeId=ua.AttributeIds.Value,
                                           Value=ua.DataValue(ua.Variant(value, kind))), **more})
        parameters = ua.WriteParameters(NodesToWrite=[item(*order[:3], **(order[3] if len(order) > 3 else {})) for order in orders])
        return [code.name for code in await client.uaclient.write(parameters)]


@pytest.fixture
def plant(operational_project, monkeypatch):  # noqa: F811
    project = operational_project
    roles = default_security()["roles"] + [dict(id="mes", name="MES", permissions=["opcua", "operate"]),
                                           dict(id="reader", name="Lector", permissions=["opcua"])]
    project.security = dict(default_security(), enabled=True, roles=roles)
    store = UserStore(users_path(project.root))
    store.create("mes", PASSWORD, ["mes"], project.security, must_change=False)
    store.create("lector", PASSWORD, ["reader"], project.security, must_change=False)
    project.opcua_server = dict(default_server(), enabled=True, port=free_port(), security=["None"], allow_anonymous=True)
    project.connections = [dict(id="plc", protocol="modbus_tcp", host="127.0.0.1", port=1, poll_ms=50)]
    project.variables.append(dict(name="Text", type="string", initial="", writable=True))
    for offset, (name, writable) in enumerate((("Setpoint", True), ("Limit", True), ("Beat", False))):
        project.variables.append(dict(name=name, type="int", initial=0, writable=writable, binding=dict(
            connection="plc", version=1, address=dict(area="holding_registers", offset=offset, encoding="int16"))))
    project.validate()
    device = Device()
    monkeypatch.setattr("abscada.acquisition.create", lambda *_: device)
    runtime = Runtime(project)
    runtime.start()
    wait_for(lambda: runtime.sample("Setpoint").quality == "good")
    yield Plant(project, runtime, device)
    runtime.stop()


def test_nobody_sees_an_order_the_device_does_not_apply(plant):
    plant.device.accept = plant.device.ignores

    async def main():
        async with plant.client() as writer, plant.client() as other:
            mine = await plant.subscribe(writer, "Setpoint", "Beat")
            theirs = await plant.subscribe(other, "Setpoint", "Beat")
            assert await plant.write(writer, ("Setpoint", 95)) == ["Good"]
            assert plant.device.written == [(0, 95)]
            await plant.beat(mine, theirs)
            for client in (writer, other):
                assert await plant.node(client, "Setpoint").read_value() == 10
            # The same value again: the device answers 10 as before and nobody is told anything.
            assert await plant.write(writer, ("Setpoint", 10)) == ["Good"]
            await plant.beat(mine, theirs)
            assert mine.values("Setpoint") == theirs.values("Setpoint") == [10]
        async with plant.client() as newcomer:
            assert await plant.node(newcomer, "Setpoint").read_value() == 10
    asyncio.run(main())


def test_late_echo_and_limited_setpoint_publish_only_device_values(plant):
    device = plant.device

    async def main():
        async with plant.client() as writer:
            seen = await plant.subscribe(writer, "Setpoint", "Limit", "Beat")
            device.accept = lambda offset, value: min(value, 50) if offset == 1 else device.values[offset]
            assert await plant.write(writer, ("Limit", 95), ("Setpoint", 70)) == ["Good", "Good"]
            await seen.until("Limit", 50)          # the device limits the setpoint
            await plant.beat(seen)
            assert seen.values("Limit") == [20, 50] and seen.values("Setpoint") == [10]
            device.values[0] = 70                  # and applies the other one later
            await seen.until("Setpoint", 70)
            assert seen.values("Setpoint") == [10, 70]
    asyncio.run(main())


def test_a_value_that_is_not_valid_can_be_put_right_by_a_client(plant):
    plant.device.values[0] = float("nan")
    wait_for(lambda: plant.runtime.sample("Setpoint").quality == "bad")

    async def main():
        async with plant.client() as client:
            assert await plant.write(client, ("Setpoint", 30)) == ["Good"]
    asyncio.run(main())
    wait_for(lambda: plant.runtime.sample("Setpoint")[:2] == (30, "good"))


def test_an_order_dropped_by_a_cut_answers_no_communication(plant):
    """Admitted, and the connection falls before it is sent: nothing reached the device."""
    device, reading, cut, read = plant.device, threading.Event(), threading.Event(), plant.device.read

    def held(address, kind):
        reading.set()
        assert cut.wait(10)
        return read(address, kind)

    async def main():
        async with plant.client() as client:
            await plant.write(client, ("Limit", 21))
            device.read = held
            await asyncio.to_thread(reading.wait, 10)
            answer = asyncio.ensure_future(plant.write(client, ("Setpoint", 30)))
            await asyncio.to_thread(wait_for, lambda: plant.runtime._workers["plc"].orders.qsize() == 1)
            device.link = False
            cut.set()
            assert await answer == ["BadNoCommunication"]
    asyncio.run(main())
    assert device.written == [(1, 21)]


def test_order_refused_or_not_answered_by_the_device(plant):
    device, gate = plant.device, threading.Event()

    def refuse(offset, value):
        raise {1: ValueRangeError("no cabe"), 2: ConnectionError("cortado"), 3: RuntimeError("rechazado")}[value]

    async def main():
        async with plant.client() as writer:
            seen = await plant.subscribe(writer, "Setpoint", "Beat")
            device.accept = refuse
            assert [(await plant.write(writer, ("Setpoint", value)))[0] for value in (1, 2, 3)] == [
                "BadOutOfRange", "BadCommunicationError", "BadDeviceFailure"]
            device.accept = lambda offset, value: gate.wait(10) and value
            assert await plant.write(writer, ("Setpoint", 77)) == ["GoodCompletesAsynchronously"]
            assert await plant.node(writer, "Setpoint").read_value() == 10
            gate.set()
            await seen.until("Setpoint", 77)
            assert seen.values("Setpoint") == [10, 77]
    try:
        asyncio.run(main())
    finally:
        gate.set()


def test_internal_variable_is_published_before_answering_its_writer(plant):
    async def main():
        async with plant.client() as writer, plant.client() as other:
            seen = await plant.subscribe(other, "Level")
            level = ("Level", 42.5, ua.VariantType.Double)
            assert await plant.write(writer, level) == ["Good"]
            assert await plant.node(writer, "Level").read_value() == 42.5
            await seen.until("Level", 42.5)
            assert seen.values("Level") == [0.0, 42.5]
    asyncio.run(main())


def test_one_refused_node_refuses_the_whole_request_with_a_status_per_node(plant):
    async def main():
        async with plant.client() as writer:
            good = ("Setpoint", 30)
            refused = [
                (("Beat", 1), "BadNotWritable"),
                ((ua.NodeId("nada", 2), 1), "BadNodeIdUnknown"),
                ((ua.NodeId(ua.ObjectIds.Server_ServiceLevel), 1), "BadNotWritable"),
                (("Setpoint", "30", ua.VariantType.String), "BadTypeMismatch"),
                (("Setpoint", 30, ua.VariantType.Int16), "BadTypeMismatch"),
                (("Setpoint", [1, 2]), "BadTypeMismatch"),
                (("Level", float("nan"), ua.VariantType.Double), "BadOutOfRange"),
                (("Setpoint", 30, ua.VariantType.Int64, dict(IndexRange="0")), "BadIndexRangeNoData"),
                (("Setpoint", 30, ua.VariantType.Int64, dict(AttributeId=ua.AttributeIds.DisplayName)), "BadWriteNotSupported"),
                (("Setpoint", 30, ua.VariantType.Int64, dict(Value=ua.DataValue(
                    ua.Variant(30, ua.VariantType.Int64), ua.StatusCode(CODES.BadSensorFailure)))), "BadWriteNotSupported"),
            ]
            for order, code in refused:
                assert await plant.write(writer, good, order, good) == ["BadOperationAbandoned", code, "BadOperationAbandoned"], order
            assert not plant.device.written
            assert await plant.write(writer, good, ("Limit", 31)) == ["Good", "Good"]
            assert plant.device.written == [(0, 30), (1, 31)]
    asyncio.run(main())


def test_permissions_are_checked_per_session(plant):
    async def main():
        async with plant.client() as writer, plant.client("lector") as reader, plant.client(None) as anonymous:
            for client in (reader, anonymous):
                assert await plant.node(client, "Setpoint").read_value() == 10
                assert await plant.write(client, ("Setpoint", 1)) == ["BadUserAccessDenied"]
            assert not plant.device.written
            assert await plant.write(writer, ("Setpoint", 1)) == ["Good"]
    asyncio.run(main())
    archive = ArchiveReader(database_path(plant.project))
    wait_for(lambda: archive.query("SELECT 1 FROM audit WHERE action='write_sent'"))
    rows = {(row["action"], row["actor"]) for row in archive.query("SELECT action, actor FROM audit")}
    assert ("write_denied", "lector") in rows and ("write_requested", "mes") in rows


def test_bad_quality_publishes_null_and_refuses_orders(plant):
    """asyncua and the standard (Part 4, 7.7.1): a bad status carries no value."""
    async def main():
        async with plant.client() as client:
            seen = await plant.subscribe(client, "Setpoint")
            plant.device.link = False
            await seen.until("Setpoint", None)
            assert seen.seen[-1] == ("Setpoint", None, CODES.BadCommunicationError)
            read = await plant.node(client, "Setpoint").read_data_value(raise_on_bad_status=False)
            assert read.Value.Value is None and read.StatusCode.value == CODES.BadCommunicationError
            plant.device.values[0] = 11
            plant.device.link = True
            await seen.until("Setpoint", 11, timeout=8)
            assert seen.values("Setpoint") == [10, None, 11]
    asyncio.run(main())


def test_a_device_that_goes_silent_publishes_its_last_value_as_no_longer_current(plant):
    """Uncertain_LastUsableValue: who wrote the value has stopped doing it (Part 8). Subscribers
    are told when it happens and when the same value is read again."""
    held, inside, read = threading.Event(), threading.Event(), plant.device.read
    worker = plant.runtime._workers["plc"]

    def blocked(address, kind):
        inside.set()
        assert held.wait(20)
        return read(address, kind)

    async def main():
        async with plant.client() as client:
            seen = await plant.subscribe(client, "Setpoint")
            plant.device.read = blocked
            assert await asyncio.to_thread(inside.wait, 10)
            worker.stale_after = 0.05
            plant.runtime._watch.wake.set()
            async with asyncio.timeout(5):
                while seen.seen[-1][2] == CODES.Good:
                    await asyncio.sleep(0.01)
            assert seen.seen[-1] == ("Setpoint", 10, CODES.UncertainLastUsableValue)
            assert await plant.write(client, ("Setpoint", 5)) != ["Good"]
            worker.stale_after = 60
            held.set()
            async with asyncio.timeout(5):
                while seen.seen[-1][2] != CODES.Good:
                    await asyncio.sleep(0.01)
            assert seen.values("Setpoint") == [10, 10, 10] and plant.device.written == []
    try:
        asyncio.run(main())
    finally:
        held.set()


def test_value_never_read_and_value_beyond_int64(plant):
    async def main():
        plant.device.values[1] = 2 ** 63
        async with plant.client() as client:
            node = plant.node(client, "Limit")
            async with asyncio.timeout(5):
                while (await node.read_data_value(raise_on_bad_status=False)).StatusCode.value != CODES.BadOutOfRange:
                    await asyncio.sleep(0.05)
    asyncio.run(main())
    plant.runtime.stop()
    plant.device.link = False
    second = Runtime(plant.project)

    async def early():
        async with plant.client() as client:
            read = await client.get_node(ua.NodeId("Setpoint", second.opcua.namespace)).read_data_value(raise_on_bad_status=False)
            # The initial value of the project is not something the device said.
            assert read.StatusCode.value in (CODES.BadWaitingForInitialData, CODES.BadCommunicationError)
            assert read.Value.Value is None
    second.start()
    try:
        asyncio.run(early())
    finally:
        second.stop()


def test_runtime_goes_on_when_the_server_breaks_down(plant, monkeypatch, caplog):
    runtime, server = plant.runtime, plant.runtime.opcua

    monkeypatch.setattr(opcua_server, "RETRY_FIRST", 60)
    async def broken(self):
        raise RuntimeError("avería simulada")
    monkeypatch.setattr("abscada.opcua_service.Publisher.publish_changes", broken)
    wait_for(lambda: "avería simulada" in server.error)
    wait_for(lambda: any("OPC UA server stopped" in record.message for record in caplog.records))    # written just after
    archive = ArchiveReader(database_path(plant.project))
    wait_for(lambda: archive.query("SELECT 1 FROM audit WHERE action='opcua_server_failed' AND detail LIKE '%avería%'"))
    # Acquisition, orders and alarms do not depend on it.
    plant.device.values[2] = 5
    wait_for(lambda: runtime.sample("Beat").value == 5)
    runtime.write("Setpoint", 33).result(3)
    wait_for(lambda: runtime.sample("Setpoint").value == 33)
    runtime.write("Level", 90.0)
    wait_for(lambda: archive.query("SELECT 1 FROM audit WHERE action='write_requested' AND target='Level'"))
    runtime.stop()                       # stops cleanly, and the port is free for the next start
    monkeypatch.undo()
    monkeypatch.setattr("abscada.acquisition.create", lambda *_: plant.device)
    again = Runtime(plant.project)
    again.start()
    try:
        assert again.opcua.thread.is_alive() and not again.opcua.error
    finally:
        again.stop()


def test_a_server_that_breaks_down_starts_again_alone(plant, monkeypatch):
    """The port is taken by another program while it is down, so the first attempts fail too."""
    import socket
    from abscada.opcua_service import Publisher
    server, port = plant.runtime.opcua, plant.project.opcua_server["port"]
    monkeypatch.setattr(opcua_server, "RETRY_FIRST", 0.05)
    monkeypatch.setattr(opcua_server, "RETRY_MAX", 0.2)
    works, publish, main, attempts = threading.Event(), Publisher.publish_changes, server._main, []
    works.set()

    async def publish_changes(self):
        if not works.is_set():
            raise RuntimeError("avería simulada")
        await publish(self)

    async def counted():
        attempts.append(1)
        await main()
    monkeypatch.setattr(Publisher, "publish_changes", publish_changes)
    monkeypatch.setattr(server, "_main", counted)
    archive = ArchiveReader(database_path(plant.project))

    async def value():
        async with plant.client() as client:
            return await plant.node(client, "Setpoint").read_value()
    assert asyncio.run(value()) == 10 and server.restarts == 0
    works.clear()
    wait_for(lambda: len(attempts) >= 3, 20)        # one after another, never giving up
    assert "avería simulada" in server.error and server.thread.is_alive()
    with socket.socket() as other:
        if os.name != "nt":   # there it means sharing the port
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        other.bind(("0.0.0.0", port)); other.listen()
        works.set()
        count = len(attempts)
        wait_for(lambda: len(attempts) >= count + 2 and "avería" not in server.error, 20)
        assert server.error and server.restarts == 0
    wait_for(lambda: not server.error, 20)
    assert server.restarts == 1 and asyncio.run(value()) == 10
    def lines(action):
        return archive.query("SELECT detail FROM audit WHERE action=? ORDER BY id", (action,))
    wait_for(lambda: len(lines("opcua_server_start")) == 2)
    # One line per reason and not one per attempt.
    assert len(lines("opcua_server_failed")) == 2 and "avería" in lines("opcua_server_failed")[0]["detail"]


def test_stopping_does_not_wait_for_the_next_attempt_of_the_server(plant, monkeypatch):
    from abscada.opcua_service import Publisher
    monkeypatch.setattr(opcua_server, "RETRY_FIRST", 60)

    async def broken(self):
        raise RuntimeError("avería simulada")
    monkeypatch.setattr(Publisher, "publish_changes", broken)
    server = plant.runtime.opcua
    wait_for(lambda: server.error)
    plant.runtime.stop()
    assert not server.thread.is_alive() and plant.runtime.opcua is None


def test_server_certificate_about_to_expire_is_audited(plant, monkeypatch):
    from abscada import pki
    plant.runtime.stop()
    monkeypatch.setattr(pki, "_warned", {})
    root = plant.project.root
    pki.ensure_own_certificate(root, pki.application_uri(root, "server"), "x", years=0)
    plant.project.opcua_server["security"] = ["Basic256Sha256_SignAndEncrypt"]
    runtime = Runtime(plant.project)
    runtime.start()
    try:
        archive = ArchiveReader(database_path(plant.project))
        wait_for(lambda: archive.query("SELECT 1 FROM audit WHERE action='opcua_certificate_expiring'"))
    finally:
        runtime.stop()


def test_runtime_works_although_the_server_cannot_start_yet(plant, monkeypatch):
    """The port is taken when Runtime starts: the process is supervised and the server enters later."""
    import socket
    monkeypatch.setattr(opcua_server, "RETRY_FIRST", 0.05)
    monkeypatch.setattr(opcua_server, "RETRY_MAX", 0.2)
    plant.runtime.stop()
    monkeypatch.setattr("abscada.acquisition.create", lambda *_: plant.device)
    runtime = Runtime(plant.project)
    with socket.socket() as other:
        if os.name != "nt":
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        other.bind(("0.0.0.0", plant.project.opcua_server["port"])); other.listen()
        runtime.start()
        try:
            wait_for(lambda: runtime.sample("Setpoint").quality == "good")
            assert runtime.opcua.error and runtime.opcua.thread.is_alive()
        except BaseException:
            runtime.stop()
            raise
    try:
        wait_for(lambda: not runtime.opcua.error, 20)
        assert runtime.opcua.restarts == 0      # it had not worked before
    finally:
        runtime.stop()


def accounts(plant):
    """The accounts as Studio, another program, changes them."""
    return UserStore(users_path(plant.project.root))


@pytest.mark.parametrize("change", [
    lambda store, policy: store.set_disabled("mes", True), lambda store, policy: store.delete("mes"),
    lambda store, policy: store.set_roles("mes", ["operator"], policy),
    lambda store, policy: store.set_password("mes", "otra-clave-del-mes", policy),
    lambda store, policy: store.set_password("mes", PASSWORD, policy, must_change=True)],
    ids=["disabled", "deleted", "without opcua", "password", "must change"])
def test_a_revoked_account_loses_its_open_session(plant, change):
    async def main():
        async with plant.client("lector") as other:
            client = plant.client()
            await client.connect()
            try:
                subscriber = await plant.subscribe(client, "Beat")
                assert await plant.write(client, ("Setpoint", 1)) == ["Good"]
                change(accounts(plant), plant.project.security)
                try:    # refused by its permissions or, if it is closed already, by the session
                    assert await plant.write(client, ("Setpoint", 2)) == ["BadUserAccessDenied"]
                except ua.UaStatusCodeError:
                    pass
                archive = ArchiveReader(database_path(plant.project))
                async with asyncio.timeout(5):
                    while not archive.query("SELECT 1 FROM audit WHERE action='opcua_session_revoked' AND actor='mes'"):
                        await asyncio.sleep(0.02)
                with pytest.raises(ua.UaStatusCodeError):
                    await plant.node(client, "Setpoint").read_value()
                assert plant.device.written == [(0, 1)]
                seen = len(subscriber.seen)
                watcher = await plant.subscribe(other, "Beat")      # the others go on
                await plant.beat(watcher)
                assert len(subscriber.seen) == seen
            finally:
                try:
                    await client.disconnect()
                except Exception:
                    pass
    asyncio.run(main())


def test_losing_the_permission_to_operate_keeps_the_session_to_read(plant):
    async def main():
        async with plant.client() as client:
            assert await plant.write(client, ("Setpoint", 1)) == ["Good"]
            accounts(plant).set_roles("mes", ["reader"], plant.project.security)
            assert await plant.write(client, ("Setpoint", 2)) == ["BadUserAccessDenied"]
            assert await plant.node(client, "Limit").read_value() == 20
            assert plant.device.written == [(0, 1)]
    asyncio.run(main())


def test_a_client_that_only_listens_does_not_end_for_inactivity(plant):
    plant.runtime.security.policy["session_timeout_minutes"] = 1

    async def main():
        async with plant.client() as client:
            await plant.subscribe(client, "Beat")
            session = next(s.user.session for s in plant.runtime.opcua.internal.clients if s.is_activated())
            session.last_activity -= 3600
            assert await plant.write(client, ("Setpoint", 1)) == ["Good"]
            assert session.machine
    asyncio.run(main())


@pytest.mark.parametrize("account", ["nuevo", "ana"], ids=["password to be changed", "without opcua"])
def test_who_may_not_enter(plant, account):
    store, policy = accounts(plant), plant.project.security
    store.create("nuevo", PASSWORD, ["mes"], policy, must_change=True)
    store.create("ana", PASSWORD, ["operator"], policy, must_change=False)

    async def main():
        with pytest.raises(ua.UaStatusCodeError):
            async with plant.client(account):
                pass
    asyncio.run(main())
    archive = ArchiveReader(database_path(plant.project))
    wait_for(lambda: archive.query(f"SELECT 1 FROM audit WHERE action='opcua_login_denied' AND actor='{account}'"))


@pytest.mark.parametrize("name", ["x" * 1_000_000, "mes ", "no\nes", "ñu"], ids=["huge", "space", "line", "accent"])
def test_a_name_that_no_account_can_have_is_not_written_down(plant, name):
    async def main():
        with pytest.raises(ua.UaStatusCodeError):
            async with plant.client(name):
                pass
    asyncio.run(main())
    archive = ArchiveReader(database_path(plant.project))
    wait_for(lambda: archive.query("SELECT 1 FROM audit WHERE action='opcua_login_failed'"))
    rows = archive.query("SELECT target, actor, detail FROM audit WHERE action='opcua_login_failed'")
    assert [(row["target"], row["actor"]) for row in rows] == [("", "")] and len(rows[0]["detail"]) < 100


def test_a_value_that_cannot_be_published_does_not_stop_the_others(plant):
    """A text with a lone surrogate has no UTF-8: only its node goes bad."""
    good = plant.runtime.sample

    def sample(name):
        return replace(good(name), value="\ud800") if name == "Text" and broken.is_set() else good(name)
    broken = threading.Event()
    plant.runtime.sample = sample

    async def main():
        async with plant.client() as client:
            subscriber = await plant.subscribe(client, "Beat", "Text")
            broken.set()
            plant.runtime.write("Text", "cambia")
            async with asyncio.timeout(5):
                while ("Text", None, CODES.BadEncodingError) not in subscriber.seen:
                    await asyncio.sleep(0.01)
            await plant.beat(subscriber)
            async with plant.client() as late:
                await plant.beat(await plant.subscribe(late, "Beat"))
            broken.clear()
            plant.runtime.write("Text", "bien")
            await subscriber.until("Text", "bien")
    asyncio.run(main())
    assert not plant.runtime.opcua.error
