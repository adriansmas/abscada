"""Modbus RTU master over a serial port or a transparent serial-to-TCP converter.

Same areas, zero-based offsets and encodings as Modbus TCP; the slave is chosen per variable,
because one port serves the whole RS-485 bus. Reads of contiguous data are grouped, and a
slave that does not answer only marks its own variables as bad.
"""
import struct
import time
from . import modbus
from .protocol_definition import AddressError, DeviceError, Extent, Field, ProtocolDefinition
from .serial_link import Link, transport_fields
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


# A silent slave is not asked again for 1, 2, 4... up to 30 s: on a shared bus each timeout
# delays every other slave.
SLAVE_RETRY_FIRST, SLAVE_RETRY_MAX = 1, 30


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
    definition = DEFINITION

    def __init__(self, config):
        self.config, self.link, self.last_io = config, None, 0.0
        self.silent = {}   # unit -> (monotonic time of the next attempt, current wait, message)
        self.transport_requests = 0

    def connect(self):
        self.link = Link(self.config)
        self.link.open()
        # Silence of 3.5 characters between frames (fixed 1.75 ms above 19200 baud, per the standard).
        baud = self.config.get("baudrate", 9600)
        self.gap = max(0.00175 if baud > 19200 else 3.5 * 11 / baud, self.config.get("gap_ms", 0) / 1000)
        self.last_io = 0.0
        self.silent = {}

    def _transaction(self, unit, function, payload):
        wait = self.last_io + self.gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            self.link.discard_input()
        except ConnectionError:
            # The converter closed the connection for being idle. Nothing was sent yet: a new
            # one serves for reads and orders alike.
            self.link.close()
            self.link.open()
        self.transport_requests += 1
        self.link.write(frame(unit, function, payload))
        deadline = time.monotonic() + self.config.get("timeout_ms", 1000) / 1000
        try:
            head = self.link.read_exact(2, deadline)
            if head[1] == function | 0x80:
                rest = self.link.read_exact(3, deadline)
            elif function <= 4:
                count = self.link.read_exact(1, deadline)
                rest = count + self.link.read_exact(count[0] + 2, deadline)
            else:
                rest = self.link.read_exact(6, deadline)
        except TimeoutError as exc:
            raise SlaveSilent(tr("El esclavo {unit} no responde ({error})", unit=unit, error=exc)) from None
        finally:
            self.last_io = time.monotonic()
        message = head + rest
        if crc16(message[:-2]) != struct.unpack("<H", message[-2:])[0]:
            raise DeviceError(tr("Respuesta del esclavo {unit} con CRC incorrecto", unit=unit))
        if message[0] != unit:
            raise DeviceError(tr("Respuesta del esclavo {got} en lugar del {unit}", got=message[0], unit=unit))
        if message[1] == function | 0x80:
            code = message[2]
            raise modbus.request_error(code, tr("Esclavo {unit}: excepción Modbus {code} ({text})",
                                                unit=unit, code=code, text=EXCEPTIONS.get(code, "?")))
        # A late answer to an earlier request: another function, or another address in a write.
        if message[1] != function or (function > 4 and message[2:6] != payload[:4]):
            raise DeviceError(tr("Esclavo {unit}: la respuesta no corresponde a la petición", unit=unit))
        return message[2:-2]

    def _read(self, unit, area, start, count):
        silent = self.silent.get(unit)
        if silent and time.monotonic() < silent[0]:
            raise DeviceError(silent[2])
        try:
            body = self._transaction(unit, READ_FUNCTIONS[area], struct.pack(">HH", start, count))
        except SlaveSilent as exc:
            wait = min(SLAVE_RETRY_MAX, silent[1] * 2) if silent else SLAVE_RETRY_FIRST
            self.silent[unit] = (time.monotonic() + wait, wait, str(exc))
            raise
        except (AddressError, DeviceError):
            self.silent.pop(unit, None)
            raise
        self.silent.pop(unit, None)
        expected = (count + 7) // 8 if area in modbus.BIT_AREAS else count * 2
        if body[0] != expected:
            raise DeviceError(tr("Esclavo {unit}: respuesta de longitud inesperada", unit=unit))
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
            self._transaction(unit, 5, struct.pack(">HH", offset, 0xFF00 if value else 0))
            return
        data = modbus.encode(a, value)
        if len(data) == 2 and self.config.get("single_register", "fc16") == "fc06":
            self._transaction(unit, 6, struct.pack(">H", offset) + data)
        else:
            self._transaction(unit, 16, struct.pack(">HHB", offset, len(data) // 2, len(data)) + data)

    def close(self):
        if self.link:
            self.link.close()
            self.link = None
