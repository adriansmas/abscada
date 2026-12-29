"""The two ways through the OPC UA server, kept apart (asyncua; imported when the server starts).

- ``Publisher`` is the only one that writes values in the address space, and it only knows the
  samples of the runtime. What a client reads or is notified of always comes from the source.
- ``Orders`` receives what clients write. It answers each node with its status and hands the
  order to the runtime; it has no access to the published values.

asyncua joins both by default: its session stores the written value and notifies every
subscriber. ``CommandServer`` creates sessions whose Write service is ``Orders`` instead. Both
classes and the ``iserver`` argument of ``Server`` are asyncua's extension points;
``tests/test_opcua_orders.py`` fails if a client write reaches the address space again.
"""
from __future__ import annotations

import asyncio
import datetime
import logging
import weakref

from asyncua import ua
from asyncua.crypto.permission_rules import USER_TYPES, User, UserRole
from asyncua.server.internal_server import InternalServer
from asyncua.server.internal_session import InternalSession

from .acquisition import OrderRejected
from .values import coerce
from .protocol_definition import ValueRangeError
from .i18n import tr

log = logging.getLogger("abscada.opcua_server")

VARIANTS = {"bool": ua.VariantType.Boolean, "int": ua.VariantType.Int64,
            "float": ua.VariantType.Double, "string": ua.VariantType.String}
# How long a Write waits for the device to accept or refuse the order. After that the answer is
# GoodCompletesAsynchronously; the published value says what happened.
ANSWER_SECONDS = 1.0


# --------------------------------------------------------------------------
# Runtime -> clients
# --------------------------------------------------------------------------
class Publisher:
    def __init__(self, server, runtime, nodes):
        self.server, self.runtime, self.nodes = server, runtime, nodes
        self.revision = None
        self.failed = set()          # nodes whose present value cannot be published
        self.lock = asyncio.Lock()   # samples are taken and notified in order

    async def publish_changes(self):
        """Publish what changed since the last call (everything the first time)."""
        self.revision, changed = self.runtime.changes(self.revision)
        await self.publish(self.nodes if changed is None else changed)

    async def publish(self, names):
        async with self.lock:
            for name in names:
                if name in self.nodes:
                    await self.server.write_attribute_value(self.nodes[name], self.safe_value(name))

    def safe_value(self, name):
        """``data_value``, or a bad status without value if the sample has no place in OPC UA. A
        value that cannot be encoded would break the subscriptions that carry it, whole."""
        try:
            data = self.data_value(name)
            if isinstance(data.Value.Value, str):
                data.Value.Value.encode("utf-8")
        except Exception as exc:
            if name not in self.failed:
                self.failed.add(name)
                log.warning("%s cannot be published: %s", name, exc)
            return ua.DataValue(ua.Variant(None), ua.StatusCode(ua.StatusCodes.BadEncodingError),
                                ServerTimestamp=datetime.datetime.now(datetime.timezone.utc))
        self.failed.discard(name)
        return data

    def data_value(self, name):
        """The sample as OPC UA sees it. With a bad status asyncua sends a null value, as the
        standard asks (Part 4, 7.7.1): the last good value is not published as if it were current."""
        tag, sample = self.runtime.tags[name], self.runtime.sample(name)
        value, code = sample.value, ua.StatusCodes.Good
        if sample.quality == "bad":
            code = ua.StatusCodes.BadCommunicationError
        elif sample.quality != "good":
            if tag.get("binding") and self.runtime.reading(name)["cause"] == "stale":
                code = ua.StatusCodes.UncertainLastUsableValue   # the device has gone silent
            elif sample.error:
                code = ua.StatusCodes.Uncertain
            elif tag.get("binding"):
                code = ua.StatusCodes.BadWaitingForInitialData   # nothing read from the device yet
            else:
                code = ua.StatusCodes.UncertainInitialValue
        if tag["type"] == "int" and not -2 ** 63 <= value < 2 ** 63:
            value, code = 0, ua.StatusCodes.BadOutOfRange   # a ULINT beyond Int64
        stamp = datetime.datetime.fromtimestamp(sample.timestamp, datetime.timezone.utc)
        return ua.DataValue(ua.Variant(value, VARIANTS[tag["type"]]), ua.StatusCode(code),
                            SourceTimestamp=stamp, ServerTimestamp=stamp)


# --------------------------------------------------------------------------
# Clients -> runtime
# --------------------------------------------------------------------------
class Refused(Exception):
    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code


class Orders:
    """The Write service. A request is checked whole before sending anything: if one node is
    refused none is sent, and the others answer BadOperationAbandoned."""

    def __init__(self, server, runtime, nodes, publisher):
        self.server, self.runtime, self.publisher = server, runtime, publisher
        self.names = {node: name for name, node in nodes.items()}

    async def write(self, user, items):
        session = getattr(user, "session", None)
        orders, refusals = [], {}
        for position, item in enumerate(items):
            try:
                orders.append(self._check(session, item))
            except Refused as exc:
                refusals[position] = exc
        if refusals:
            first = next(iter(refusals))
            if session is not None:
                target = self.names.get(items[first].NodeId) or str(items[first].NodeId)[:100]
                more = f" (+{len(refusals) - 1})" if len(refusals) > 1 else ""
                self.runtime.audit("write_denied", target, session, f"opcua: {refusals[first]}{more}")
            return [ua.StatusCode(refusals[position].code if position in refusals else ua.StatusCodes.BadOperationAbandoned)
                    for position in range(len(items))]
        return await self._send(session, orders)

    def _check(self, session, item):
        """``(name, value)`` of an acceptable order, or ``Refused`` with the status for its node."""
        codes, name = ua.StatusCodes, self.names.get(item.NodeId)
        if name is None:
            found = self.server.read_attribute_value(item.NodeId, ua.AttributeIds.NodeClass)
            raise Refused(codes.BadNotWritable if found.StatusCode.is_good() else codes.BadNodeIdUnknown, tr("nodo no escribible"))
        tag = self.runtime.tags[name]
        if item.AttributeId != ua.AttributeIds.Value:
            raise Refused(codes.BadWriteNotSupported, tr("solo se puede escribir el valor"))
        if not tag.get("writable"):
            raise Refused(codes.BadNotWritable, tr("Variable de solo lectura: {tag}", tag=name))
        permits = self.runtime.security.permits
        if session is None or not (permits(session, "operate") and permits(session, "opcua")):
            raise Refused(codes.BadUserAccessDenied, tr("sin permiso de mando"))
        if item.IndexRange:
            raise Refused(codes.BadIndexRangeNoData, tr("no se puede escribir una parte del valor"))
        data = item.Value
        if data.StatusCode is not None and data.StatusCode.value != codes.Good:
            raise Refused(codes.BadWriteNotSupported, tr("no se puede escribir la calidad"))
        variant = data.Value
        if variant is None or variant.is_array or variant.Value is None or variant.VariantType != VARIANTS[tag["type"]]:
            raise Refused(codes.BadTypeMismatch, tr("se esperaba un valor {type}", type=VARIANTS[tag["type"]].name))
        try:
            value = coerce(variant.Value, tag["type"])
        except ValueError as exc:
            raise Refused(codes.BadOutOfRange, str(exc)) from None
        if not self.runtime.accepts_writes(name):
            raise Refused(codes.BadNoCommunication, tr("{tag}: la conexión no acepta órdenes ahora", tag=name))
        return name, value

    async def _send(self, session, orders):
        sent, stopped = [], None
        for name, value in orders:
            try:
                sent.append(self.runtime.command(name, value, session, origin="opcua"))
            except PermissionError:
                stopped = ua.StatusCodes.BadUserAccessDenied
            except ValueError:   # the connection stopped or its queue filled up after the check
                stopped = ua.StatusCodes.BadNoCommunication
            if stopped is not None:
                break
        await self._answers(sent)
        # An internal variable already holds the value: publish it before answering its writer.
        await self.publisher.publish([name for name, _ in orders[:len(sent)] if not self.runtime.tags[name].get("binding")])
        results = [self._status(completion) for completion in sent]
        if stopped is not None:
            results.append(stopped)
            results += [ua.StatusCodes.BadOperationAbandoned] * (len(orders) - len(results))
        return [ua.StatusCode(code) for code in results]

    @staticmethod
    async def _answers(completions):
        """Wait until every order is answered, ANSWER_SECONDS at most. It never cancels one."""
        loop, answered = asyncio.get_running_loop(), asyncio.Event()

        def wake(_):
            try:
                loop.call_soon_threadsafe(answered.set)
            except RuntimeError:
                pass   # the server closed meanwhile

        deadline = loop.time() + ANSWER_SECONDS
        for completion in completions:
            completion.add_done_callback(wake)
        while not all(completion.done() for completion in completions):
            try:
                await asyncio.wait_for(answered.wait(), deadline - loop.time())
            except asyncio.TimeoutError:
                return
            answered.clear()

    @staticmethod
    def _status(completion):
        codes = ua.StatusCodes
        if not completion.done():
            return codes.GoodCompletesAsynchronously
        if completion.cancelled():
            return codes.BadNoCommunication
        error = completion.exception()
        if error is None:
            return codes.Good
        if isinstance(error, ValueRangeError):
            return codes.BadOutOfRange
        if isinstance(error, OrderRejected):   # never sent: the connection was lost meanwhile
            return codes.BadNoCommunication
        return codes.BadCommunicationError if isinstance(error, OSError) else codes.BadDeviceFailure


# --------------------------------------------------------------------------
# asyncua's extension points
# --------------------------------------------------------------------------
class ClientSession(InternalSession):
    async def write(self, parameters):
        if not self.external:
            return await super().write(parameters)
        return await self.iserver.orders.write(self.user, parameters.NodesToWrite)


class CommandServer(InternalServer):
    """asyncua's internal server with ``ClientSession`` for the clients. ``orders`` is set
    before the server starts listening."""
    orders = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.clients = weakref.WeakSet()

    def create_session(self, name, user=User(role=UserRole.Anonymous), external=False):
        session = ClientSession(self, self.aspace, self.subscription_service, name, user=user, external=external)
        if external:
            self.clients.add(session)
        return session

    async def close_accounts(self, ended):
        """Close the sessions whose abSCADA session ``ended(session)``, with their subscriptions;
        returns those abSCADA sessions."""
        closed = []
        for client in list(self.clients):
            session = getattr(client.user, "session", None)
            if session is not None and client.is_activated() and ended(session):
                await client.close_session()
                closed.append(session)
        return closed


class Account(User):
    """The user of one OPC UA session, with its own abSCADA session."""
    def __init__(self, session):
        super().__init__(role=UserRole.User, name=session.user)
        self.session = session


class Accounts:
    """asyncua's user manager: who may open a session."""
    def __init__(self, login, allow_anonymous):
        self.login, self.allow_anonymous = login, allow_anonymous

    def get_user(self, iserver, username=None, password=None, certificate=None):
        if username:
            session = self.login(username, password)
            return Account(session) if session else None
        return User(role=UserRole.Anonymous) if self.allow_anonymous else None


class Services:
    """asyncua's permission rules: which services exist for clients. No client may change the
    address space. What each one may write is decided by ``Orders``, node by node."""
    def __init__(self):
        self.allowed = {ua.NodeId(service) for service in USER_TYPES}

    def check_validity(self, user, action_type_id, body):
        return action_type_id in self.allowed
