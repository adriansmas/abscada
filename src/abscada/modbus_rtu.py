"""Modbus RTU master over a serial port or a transparent serial-to-TCP converter.

Same areas, zero-based offsets and encodings as Modbus TCP; the slave is chosen per variable,
because one port serves the whole RS-485 bus. Reads of contiguous data are grouped, and a
slave that does not answer only marks its own variables as bad.
"""
import random
import struct
import time
from . import modbus
from .protocol_definition import DeviceError, Extent, Field, NotYet, ProtocolDefinition
from .serial_link import Answer, Check, Garbled, LateAnswer, LineError, Link, NoAnswer, Request, Rests, Turns, transport_fields
from .i18n import tr

READ_FUNCTIONS = {"coils": 1, "discrete_inputs": 2, "holding_registers": 3, "input_registers": 4}
EXCEPTIONS = {1: tr("función no admitida"), 2: tr("dirección no válida"), 3: tr("valor no válido"),
              4: tr("fallo del esclavo"), 5: tr("orden aceptada, en curso"), 6: tr("esclavo ocupado"),
              8: tr("error de paridad de memoria"), 10: tr("pasarela sin ruta"), 11: tr("el equipo destino no responde")}


def crc16(data):
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def frame(unit, function, payload):
    body = bytes((unit, function)) + payload
    return body + struct.pack("<H", crc16(body))


class SlaveSilent(DeviceError):
    """No answer at all (timeout): the slave is probably off or disconnected."""


SHORTEST_FRAME = 5


def frame_size(data):
    """Length of the answer that begins with ``data``, 0 if more bytes are needed to know it."""
    if len(data) < 3:
        return 0
    if data[1] & 0x80:
        return SHORTEST_FRAME
    if data[1] in READ_FUNCTIONS.values():
        return 5 + data[2]
    if data[1] in (5, 6, 16):
        return 8
    raise Garbled(tr("respuesta con una función desconocida"))


def check_binding(address, kind, writable):
    modbus.check_binding(address, kind, writable)


def describe(address, kind):
    return f"#{address.get('unit_id', 1)} · " + modbus.describe(address, kind)


def extent(address, kind):
    """As in Modbus TCP, in each slave."""
    found = modbus.extent(address, kind)
    return Extent((address["unit_id"], *found.area), found.start, found.end, f"#{address['unit_id']} · {found.text}")


DEFINITION = ProtocolDefinition(
    tr("Modbus RTU"),
    transport_fields() + (
        Field("single_register", tr("Escribir un solo registro con"), "fc16", choices=(
            ("fc16", tr("FC16 (varios registros)"), ()), ("fc06", tr("FC06 (un registro)"), ()))),
        Field("gap_ms", tr("Pausa entre peticiones (ms)"), 0, 0, 1000),
        Field("gap_registers", tr("Leer huecos de hasta (registros)"), 0, 0, 100)),
    (Field("unit_id", tr("Esclavo (1-247)"), 1, 1, 247),) + modbus.DEFINITION.binding_fields,
    modbus.normalize, check_binding, describe, notation=modbus.DEFINITION.notation, extent=extent,
    place=modbus.place, synonyms=modbus.SYNONYMS)


class ModbusRTU:
    """``serial_link.Turns`` decides what can be sent and which answers can be believed; this
    class is the line it uses (``clear``, ``send``, ``receive``)."""
    definition = DEFINITION

    def __init__(self, config):
        self.config, self.link, self.last_io = config, None, 0.0
        self.received = b""   # beginning of a frame that has not arrived whole
        self.turns = Turns(self, config.get("timeout_ms", 1000) / 1000)
        self.rests = Rests()
        self.readable = {}    # unit -> (function, start, count) of the last correct reading
        self.transport_requests = 0

    def connect(self):
        self.link = Link(self.config)
        self._open()
        # Silence of 3.5 characters between frames (fixed 1.75 ms above 19200 baud, per the standard).
        baud = self.config.get("baudrate", 9600)
        self.gap = max(0.00175 if baud > 19200 else 3.5 * 11 / baud, self.config.get("gap_ms", 0) / 1000)
        self.last_io = 0.0

    # -- the line ----------------------------------------------------------
    def _open(self):
        self.link.open()
        self.received = b""
        self.turns.opened()

    def clear(self):
        dropped, self.received = len(self.received), b""
        try:
            dropped += self.link.discard_input()
        except ConnectionError:
            # The converter closed the connection for being idle. Nothing was sent yet: a new
            # one serves for reads and orders alike.
            self.link.close()
            self._open()
            return False
        # Fewer bytes are the noise of a transceiver that changes direction, not an answer.
        return dropped >= SHORTEST_FRAME

    def send(self, data):
        wait = self.last_io + self.gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.transport_requests += 1
        self.link.write(data)

    def receive(self, deadline):
        try:
            while True:
                size = frame_size(self.received)
                if size and len(self.received) >= size:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                self.received += self.link.read(remaining)
            message, self.received = self.received[:size], self.received[size:]
            if crc16(message[:-2]) != struct.unpack("<H", message[-2:])[0]:
                raise Garbled(tr("respuesta con CRC incorrecto"))
        except Garbled:
            self.received = b""   # nobody knows where the next frame begins
            raise
        finally:
            self.last_io = time.monotonic()
        function = message[1]
        detail = None if function & 0x80 else message[2] if function <= 4 else message[2:6]
        return Answer(message, message[0], function & 0x7F, detail)

    # -- requests ----------------------------------------------------------
    @staticmethod
    def _reading(unit, function, start, count):
        size = (count + 7) // 8 if function <= 2 else count * 2
        return Request(frame(unit, function, struct.pack(">HH", start, count)), unit, function, size)

    def _check(self, unit, function, start, count):
        """The two ways ``Turns`` has to get in step with a slave: parts of the reading, with
        other lengths, or one datum with each of the other functions, where an exception will do
        as well because it says its function. Short readings begin with the second."""
        step = 8 if function <= 2 else 1
        whole = -(-count // step)

        def lengths():
            others = [n for n in range(1, max(whole, 5)) if n != whole]
            return [self._reading(unit, function, min(start, 65536 - n * step), n * step) for n in random.sample(others, 3)]

        def functions():
            others = [other for other in READ_FUNCTIONS.values() if other != function]
            return [self._reading(unit, other, start, 1) for other in random.sample(others, 3)]
        return Check(self._reading(unit, function, start, count), (lengths, functions), 0 if whole > 3 else 1)

    def _ask(self, request, check, order=False):
        """The answer without address, function and CRC."""
        unit, function = request.peer, request.function
        try:
            message = self.turns.ask(request, check, order)
        except LateAnswer as exc:
            if function <= 4:
                raise DeviceError(tr("Esclavo {unit}: {error}", unit=unit, error=exc)) from None
            message = exc.content   # late or not, it confirms the order
        except NoAnswer:
            raise SlaveSilent(tr("El esclavo {unit} no responde", unit=unit)) from None
        except LineError as exc:
            if order:   # sent in any case: nobody should think that it was not
                raise DeviceError(tr("Esclavo {unit}: orden enviada, sin confirmar: {error}", unit=unit, error=exc)) from None
            raise (NotYet if isinstance(exc, NotYet) else DeviceError)(tr("Esclavo {unit}: {error}", unit=unit, error=exc)) from None
        if message[1] & 0x80:
            code = message[2]
            raise modbus.request_error(code, tr("Esclavo {unit}: excepción Modbus {code} ({text})",
                                                unit=unit, code=code, text=EXCEPTIONS.get(code, "?")))
        return message[2:-2]

    def _read(self, unit, area, start, count):
        self.rests.check(unit)
        function = READ_FUNCTIONS[area]
        try:
            body = self._ask(self._reading(unit, function, start, count), self._check(unit, function, start, count))
        except SlaveSilent as exc:
            self.rests.silent(unit, exc)
            raise
        except Exception:
            self.rests.answered(unit)
            raise
        self.rests.answered(unit)
        self.readable[unit] = function, start, count
        return body[1:]

    def read(self, address, kind):
        a = self.definition.validate_binding(address, kind, False)
        size = modbus.ENCODINGS[a["encoding"]][1]
        return modbus.decode(a["area"], a["offset"], self._read(a["unit_id"], a["area"], a["offset"], size), a, kind)

    def prepare_reads(self, requests):
        return modbus.block_reader(self.definition, self.config, requests, self._read).groups()

    @classmethod
    def plan_reads(cls, config, requests):
        return modbus.describe_plan(cls.definition, config, requests)

    def write(self, address, kind, value):
        a = self.definition.validate_binding(address, kind, True)
        unit, offset = a["unit_id"], a["offset"]
        if kind == "bool":
            function, payload = 5, struct.pack(">HH", offset, 0xFF00 if value else 0)
        else:
            data = modbus.encode(a, value)
            if len(data) == 2 and self.config.get("single_register", "fc16") == "fc06":
                function, payload = 6, struct.pack(">H", offset) + data
            else:
                function, payload = 16, struct.pack(">HHB", offset, len(data) // 2, len(data)) + data
        # In doubt, the check is a reading: an order is sent once and only once.
        reading = self.readable.get(unit, (READ_FUNCTIONS[a["area"]], offset, modbus.ENCODINGS[a["encoding"]][1]))
        self._ask(Request(frame(unit, function, payload), unit, function, payload[:4]), self._check(unit, *reading), True)

    def close(self):
        if self.link:
            self.link.close()
            self.link = None
