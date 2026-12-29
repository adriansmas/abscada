"""Modbus TCP plugin. Register offsets are always zero-based, never 4xxxx references."""
import struct
import time
from .block_reads import BlockReader, Span, describe_blocks, plan_blocks
from .protocol_definition import (AddressError, AddressNotation, DeviceError, DoubtfulError, Extent, Field,
                                  ProtocolDefinition, pack)
from .i18n import tr


ENCODINGS = {"uint16": ("H", 1, "int"), "int16": ("h", 1, "int"),
             "uint32": ("I", 2, "int"), "int32": ("i", 2, "int"),
             "float32": ("f", 2, "float"), "float64": ("d", 4, "float"),
             "bool": (None, 1, "bool")}
AREAS = ("coils", "discrete_inputs", "holding_registers", "input_registers")
BIT_AREAS = AREAS[:2]
# A connection quiet for longer is not trusted for an order if the device closes idle ones.
IDLE_SECONDS = 1.0
# Most units one request may ask for, and the exceptions that blame the address or the data.
BITS_LIMIT, REGISTERS_LIMIT = 2000, 125
ADDRESS_EXCEPTIONS = {2, 3}
# "Slave device failure": a fault, or what some devices answer for a register they do not have.
DOUBTFUL_EXCEPTION = 4


def normalize(address, kind):
    if not isinstance(address, dict):
        raise ValueError(tr("Modbus necesita un enlace con área y offset"))
    return dict(address)


def check_binding(address, kind, writable):
    area = address.get("area", "coils" if kind == "bool" else "holding_registers")
    encoding = address.get("encoding", {"bool": "bool", "int": "int16", "float": "float32"}.get(kind))
    if encoding not in ENCODINGS or ENCODINGS[encoding][2] != kind:
        raise ValueError(tr("Tipo SCADA incompatible con la codificación Modbus"))
    if (area in {"coils", "discrete_inputs"}) != (kind == "bool"):
        raise ValueError(tr("Coils y discrete inputs requieren bool; los registros requieren un número"))
    if writable and area in {"discrete_inputs", "input_registers"}:
        raise ValueError(tr("El área Modbus seleccionada solo permite lectura"))
    if address.get("offset", 0) + ENCODINGS[encoding][1] > 65536:
        raise ValueError(tr("El dato excede el rango Modbus"))


def describe(address, kind):
    a = normalize(address, kind)
    return f"{a['area']}[{a['offset']}] · {a['encoding']}"


def extent(address, kind):
    start, end = address["offset"], address["offset"] + ENCODINGS[address["encoding"]][1]
    return Extent((address["area"],), start, end, f"{address['area']} · {start}" + (f"…{end - 1}" if end - start > 1 else ""))


def place(address, kind, position):
    return {**address, "offset": position}


# Usual names of the formats and of the order of the four bytes of a 32-bit value.
SYNONYMS = {
    "encoding": {name: {"encoding": encoding} for encoding, names in (
        ("int16", ("INT",)), ("uint16", ("WORD", "UINT")), ("int32", ("DINT",)), ("uint32", ("DWORD", "UDINT")),
        ("float32", ("REAL",)), ("float64", ("LREAL",))) for name in names},
    "byte_order": {"ABCD": {"byte_order": "big", "word_order": "big"}, "CDAB": {"byte_order": "big", "word_order": "little"},
                   "BADC": {"byte_order": "little", "word_order": "big"}, "DCBA": {"byte_order": "little", "word_order": "little"}},
}
OFFSET = Field("offset", tr("Offset (base 0)"), 0, 0, 65535)
DEFINITION = ProtocolDefinition(
    tr("Modbus TCP"),
    (Field("host", tr("IP / host"), "127.0.0.1"), Field("port", tr("Puerto TCP"), 502, 1, 65535),
     Field("unit_id", tr("Unit ID"), 1, 0, 255), Field("timeout_ms", tr("Timeout (ms)"), 1000, 100, 10000),
     Field("gap_registers", tr("Leer huecos de hasta (registros)"), 0, 0, 100)),
    (Field("area", tr("Área"), "holding_registers", choices=tuple(
        (a, a.replace('_', ' ').title(), ("bool",) if a in AREAS[:2] else ("int", "float")) for a in AREAS)),
     OFFSET,
     Field("encoding", tr("Codificación"), "float32", choices=tuple((k, k, (v[2],)) for k, v in ENCODINGS.items())),
     Field("byte_order", tr("Orden de bytes"), "big", choices=(("big", "AB", ()), ("little", "BA", ())), kinds=("int", "float")),
     Field("word_order", tr("Orden de registros"), "big", choices=(("big", "ABCD", ()), ("little", "CDAB", ())), kinds=("int", "float"))),
    normalize, check_binding, describe, notation=AddressNotation.of(OFFSET), extent=extent, place=place, synonyms=SYNONYMS)


def reorder(data, address):
    words = [data[i:i+2] for i in range(0, len(data), 2)]
    if address.get("byte_order", "big") == "little":
        words = [word[::-1] for word in words]
    if address.get("word_order", "big") == "little":
        words.reverse()
    return b"".join(words)


def decode(area, start, data, a, kind):
    """Value of address ``a`` in ``data``, the bytes of a response that begins at ``start``."""
    position = a["offset"] - start
    if area in BIT_AREAS:
        return bool(data[position // 8] >> (position % 8) & 1)
    fmt, count, _ = ENCODINGS[a["encoding"]]
    raw = data[position * 2:(position + count) * 2]
    return struct.unpack(">" + fmt, reorder(raw, a))[0]


def encode(a, value):
    """Register bytes of ``value``, in the order of the device."""
    return reorder(pack(">" + ENCODINGS[a["encoding"]][0], value, a["encoding"]), a)


def request_error(code, message):
    """The error for a Modbus exception: only some of them are about the address."""
    if code in ADDRESS_EXCEPTIONS:
        return AddressError(message)
    return DoubtfulError(message) if code == DOUBTFUL_EXCEPTION else DeviceError(message)


def plan(definition, config, requests):
    """``(addresses, blocks)``: the validated bindings and the requests that read them."""
    addresses = [(definition.validate_binding(address, kind, False), kind) for address, kind in requests]
    spans = [Span((a.get("unit_id", 0), a["area"]), a["offset"], a["offset"] + ENCODINGS[a["encoding"]][1], index)
             for index, (a, _) in enumerate(addresses)]
    return addresses, plan_blocks(spans, lambda area: BITS_LIMIT if area[1] in BIT_AREAS else REGISTERS_LIMIT,
                                  config.get("gap_registers", 0))


def block_reader(definition, config, requests, read):
    """Reader of the blocks of a connection; ``read(unit, area, start, count)`` returns bytes."""
    addresses, blocks = plan(definition, config, requests)
    return BlockReader(blocks, lambda area, start, count: read(*area, start, count),
                       lambda index, area, start, data: decode(area[1], start, data, *addresses[index]))


def describe_plan(definition, config, requests):
    def name(block):
        unit, area = block.area
        text = f"{area}[{block.start}…{block.end - 1}]" if block.size > 1 else f"{area}[{block.start}]"
        return f"#{unit} · {text}" if unit else text
    _, blocks = plan(definition, config, requests)
    return describe_blocks(blocks, name, lambda area: tr("bits") if area[1] in BIT_AREAS else tr("registros"),
                           config.get("gap_registers", 0)), ()


class ModbusTCP:
    definition = DEFINITION

    def __init__(self, config):
        self.config, self.client = config, None
        self.transport_requests = 0
        self.closes_idle = False   # the device has closed the connection between two requests
        self.last_answer = 0.0

    def connect(self):
        from pyModbusTCP.client import ModbusClient
        self.client = ModbusClient(host=self.config["host"], port=self.config.get("port", 502),
                                   unit_id=self.config.get("unit_id", 1),
                                   timeout=self.config.get("timeout_ms", 1000)/1000, auto_open=False)
        if not self.client.open():
            raise ConnectionError(tr("No se pudo conectar con Modbus TCP"))

    def _reopen(self):
        """A new connection in place of the one the device closed for being idle."""
        self.client.close()
        return self.client.open()

    def _closed_by_device(self):
        """The last request found the connection closed: no timeout, no answer."""
        from pyModbusTCP.constants import MB_RECV_ERR, MB_SEND_ERR, MB_SOCK_CLOSE_ERR
        return self.client.last_error in (MB_RECV_ERR, MB_SEND_ERR, MB_SOCK_CLOSE_ERR) and not self.client.is_open

    def _failure(self, message):
        """The device refused this request (a Modbus exception) or the link failed."""
        from pyModbusTCP.constants import MB_EXCEPT_ERR
        if self.client.last_error == MB_EXCEPT_ERR:
            return request_error(self.client.last_except, message)
        return ConnectionError(message)

    def _read(self, unit, area, start, count):
        self.transport_requests += 1
        values = getattr(self.client, "read_" + area)(start, count)
        if values is None and self.last_answer and self._closed_by_device():
            # Many devices drop a connection idle for a few seconds. Reading again is harmless;
            # once only, and only on a connection that had answered.
            self.closes_idle, self.last_answer = True, 0.0
            if self._reopen():
                self.transport_requests += 1
                values = getattr(self.client, "read_" + area)(start, count)
        if values is None:
            raise self._failure(tr("Lectura Modbus fallida: {last_error_as_txt}; {last_except_as_txt}", last_error_as_txt=self.client.last_error_as_txt, last_except_as_txt=self.client.last_except_as_txt))
        self.last_answer = time.monotonic()
        if area not in BIT_AREAS:
            return struct.pack(f">{count}H", *values)
        data = bytearray((count + 7) // 8)
        for position, bit in enumerate(values):
            if bit:
                data[position // 8] |= 1 << (position % 8)
        return data

    def read(self, address, kind):
        a = self.definition.validate_binding(address, kind, False)
        return decode(a["area"], a["offset"], self._read(0, a["area"], a["offset"], ENCODINGS[a["encoding"]][1]), a, kind)

    def prepare_reads(self, requests):
        """Contiguous data of one area in one request (validated once, not every cycle)."""
        return block_reader(self.definition, self.config, requests, self._read).groups()

    @classmethod
    def plan_reads(cls, config, requests):
        return describe_plan(cls.definition, config, requests)

    def write(self, address, kind, value):
        a = self.definition.validate_binding(address, kind, True)
        data = None if kind == "bool" else encode(a, value)
        # An order is sent once: if the connection breaks nobody knows whether it was applied.
        # So with a device that closes idle connections, open a new one before sending.
        if self.closes_idle and time.monotonic() - self.last_answer > IDLE_SECONDS and not self._reopen():
            raise ConnectionError(tr("No se pudo conectar con Modbus TCP"))
        if kind == "bool":
            self.transport_requests += 1
            success = self.client.write_single_coil(a["offset"], value)
        else:
            self.transport_requests += 1
            success = self.client.write_multiple_registers(a["offset"], list(struct.unpack(f">{len(data) // 2}H", data)))
        if not success:
            raise self._failure(tr("Escritura Modbus fallida: {last_error_as_txt}; {last_except_as_txt}", last_error_as_txt=self.client.last_error_as_txt, last_except_as_txt=self.client.last_except_as_txt))
        self.last_answer = time.monotonic()

    def close(self):
        if self.client:
            self.client.close()
            self.client = None
