"""Protocol adapters; called only from the runtime worker thread.

An adapter offers connect(), read(address, kind), write(address, kind, value) and close().
It may also offer:

- ``prepare_reads(requests)``: grouped reads, see ``read_groups``.
- ``plan_reads(config, requests)`` (class method): the same grouping without connecting, as
  ``([PlannedRead, ...], [note, ...])``, see ``read_plan``.
- ``transport_requests``: requests sent to the device since the adapter was created, reads,
  writes and any other, as an increasing int. The difference between two moments is the real load.
"""
from __future__ import annotations
from dataclasses import dataclass
import re
import struct
from .block_reads import BlockReader, PlannedRead, ReadPlan, Span, describe_blocks, plan_blocks
from .protocol_definition import AddressError, AddressNotation, DeviceError, Extent, Field, ProtocolDefinition, pack
from .i18n import tr


@dataclass(frozen=True)
class Address:
    db: int
    offset: int
    kind: str
    bit: int = 0

    @property
    def size(self):
        return {"X": 1, "B": 1, "W": 2, "D": 4, "R": 4}[self.kind]


def parse_address(text, value_type=None):
    """Siemens absolute notation; DBD is REAL when the tag type is float."""
    if isinstance(text, dict):
        text = S7.definition.validate_binding(text, value_type, False)
        return Address(text["db"], text["offset"], {"bool": "X", "uint8": "B", "int16": "W", "int32": "D", "float32": "R"}[text["encoding"]], text.get("bit", 0))
    text = text.strip().upper()
    standard = re.fullmatch(r"%?DB(\d+)\.DB([XBWD])(\d+)(?:\.(\d))?", text)
    match = standard or re.fullmatch(r"DB(\d+)\.(X|B|W|D|R)(\d+)(?:\.(\d))?", text)
    if not match:
        raise ValueError(tr("Dirección S7 inválida: {text}; ejemplos %DB1.DBW0, %DB1.DBD4 o %DB1.DBX0.0", text=text))
    db, kind, offset, bit = match.groups()
    if int(db) < 1 or (kind == "X" and (bit is None or int(bit) > 7)) or (kind != "X" and bit is not None):
        raise ValueError(tr("Dirección S7 inválida: {text}", text=text))
    if standard and kind == "D" and value_type == "float":
        kind = "R"
    return Address(int(db), int(offset), kind, int(bit or 0))


def _decode(a, data, start):
    """Value of ``a`` inside ``data``, which begins at byte ``start`` of the DB."""
    position = a.offset - start
    if a.kind == "X":
        return bool(data[position] & (1 << a.bit))
    return struct.unpack_from(S7_FORMATS[a.kind], data, position)[0]


# Smallest PDU a S7 CPU negotiates; python-snap7 answers (pdu_length - 18) data bytes per request.
S7_MIN_PDU = 240
S7_READ_OVERHEAD = 18
# Unrequested bytes read between two variables of a DB instead of sending another request.
S7_GAP = 32


# Item codes of the CPU that blame the address: access denied, invalid address, data type not
# supported or inconsistent, object does not exist.
S7_ADDRESS_CODES = {0x03, 0x05, 0x06, 0x07, 0x0A}
S7_FORMATS = {"B": ">B", "W": ">h", "D": ">i", "R": ">f"}


def plan_s7(config, requests, pdu):
    """``(addresses, blocks)``: the parsed addresses and the requests that read them."""
    addresses = [parse_address(address, kind) for address, kind in requests]
    spans = [Span(a.db, a.offset, a.offset + a.size, index) for index, a in enumerate(addresses)]
    limit = max(4, pdu - S7_READ_OVERHEAD)
    return addresses, plan_blocks(spans, lambda db: limit, int(config.get("gap_bytes", S7_GAP)))


def s7_error(exc, message):
    """What a python-snap7 exception means: the CPU answered with an item code, or the link failed."""
    match = re.match(r"(?:Read|Write) operation failed.*\(0x([0-9a-f]{2})\)$", str(exc))
    if match:
        return (AddressError if int(match[1], 16) in S7_ADDRESS_CODES else DeviceError)(message)
    if str(exc).startswith("Write operation failed"):
        return AddressError(message)   # code in the header: S7-1200/1500 refusing a write
    return None


class S7:
    def __init__(self, config):
        self.config = config
        self.client = None
        self.transport_requests = 0

    def connect(self):
        import snap7
        self.client = snap7.Client()
        self.client.connect(self.config["host"], int(self.config.get("rack", 0)),
                            int(self.config.get("slot", 1)), int(self.config.get("port", 102)))
        # python-snap7 connects with a fixed 5 s and ignores its own timeout parameters: the
        # configured time applies to the open connection.
        connection = self.client.connection
        connection.timeout = int(self.config.get("timeout_ms", 5000)) / 1000
        connection.socket.settimeout(connection.timeout)

    def read(self, address, kind):
        a = parse_address(address, kind)
        return _decode(a, self._db_read(a.db, a.offset, a.size), a.offset)

    def prepare_reads(self, requests):
        """One read per block of nearby bytes, as large as the negotiated PDU allows."""
        addresses, blocks = plan_s7(self.config, requests, self.client.pdu_length or S7_MIN_PDU)
        return BlockReader(blocks, self._db_read,
                           lambda index, db, start, data: _decode(addresses[index], data, start)).groups()

    @classmethod
    def plan_reads(cls, config, requests):
        _, blocks = plan_s7(config, requests, S7_MIN_PDU)
        reads = describe_blocks(blocks, lambda block: f"DB{block.area} · {block.start}…{block.end - 1}",
                                lambda db: tr("bytes"), int(config.get("gap_bytes", S7_GAP)))
        notes = [tr("Calculado para el PDU más pequeño (240 bytes, S7-1200); con uno mayor pueden ser menos peticiones")] \
            if any(block.split == "limit" for block in blocks) else []
        return reads, notes

    def _db_read(self, db, start, size):
        self.transport_requests += 1
        try:
            data = self.client.db_read(db, start, size)
        except Exception as exc:
            error = s7_error(exc, tr("DB{db}, byte {start}: {error}", db=db, start=start, error=exc))
            if error is None:
                raise
            raise error from None
        if len(data) != size:
            raise ConnectionError(tr("Respuesta S7 incompleta: DB{db}, byte {start}, {got} de {size} bytes",
                                     db=db, start=start, got=len(data), size=size))
        return data

    def write(self, address, kind, value):
        a = parse_address(address, kind)
        data = bytearray([1 if value else 0] if a.kind == "X" else
                         pack(S7_FORMATS[a.kind], value, {"B": "BYTE", "W": "INT", "D": "DINT", "R": "REAL"}[a.kind]))
        self.transport_requests += 1
        try:
            if a.kind == "X":
                # One bit on its own: the PLC may change the other bits of the byte meanwhile.
                from snap7.type import Area, WordLen
                self.client.write_area(Area.DB, a.db, a.offset * 8 + a.bit, data, WordLen.Bit)
            else:
                self.client.db_write(a.db, a.offset, data)
        except Exception as exc:
            error = s7_error(exc, tr("DB{db}, byte {start}: {error}", db=a.db, start=a.offset, error=exc))
            if error is None:
                raise
            raise error from None

    def close(self):
        if self.client:
            self.client.disconnect()
            self.client.destroy()
            self.client = None


def normalize_s7(address, kind):
    if isinstance(address, dict):
        return dict(address)
    a = parse_address(address, kind)
    result = dict(db=a.db, offset=a.offset, encoding={"X": "bool", "B": "uint8", "W": "int16", "D": "int32", "R": "float32"}[a.kind])
    if a.kind == "X":
        result["bit"] = a.bit
    return result


def check_s7(address, kind, writable):
    if address["offset"] + {"bool": 1, "uint8": 1, "int16": 2, "int32": 4, "float32": 4}[address["encoding"]] > 65536:
        raise ValueError(tr("El dato excede el rango del DB"))


def extent_s7(address, kind):
    """In bits, so that the bits of a byte are told apart."""
    size = {"bool": 1, "uint8": 8, "int16": 16, "int32": 32, "float32": 32}[address["encoding"]]
    offset, bit = address["offset"], address.get("bit", 0)
    start = offset * 8 + bit
    text = f"{offset}.{bit}" if size == 1 else f"{offset}" if size == 8 else f"{offset}…{offset + size // 8 - 1}"
    return Extent((address["db"],), start, start + size, f"DB{address['db']} · {text}")


def place_s7(address, kind, position):
    """The layout of a non-optimized DB: bits together, bytes on a byte, the rest on an even byte."""
    align = {"bool": 1, "uint8": 8}.get(address["encoding"], 16)
    position = -(-position // align) * align
    return {**address, "offset": position // 8, **({"bit": position % 8} if align == 1 else {})}


def describe_s7(address, kind):
    a = normalize_s7(address, kind)
    width = {"bool": "X", "uint8": "B", "int16": "W", "int32": "D", "float32": "D"}[a["encoding"]]
    return f"%DB{a['db']}.DB{width}{a['offset']}" + (f".{a.get('bit', 0)}" if width == "X" else "")


S7.definition = ProtocolDefinition(
    tr("Siemens S7"),
    (Field("host", tr("IP / host"), "127.0.0.1"), Field("port", tr("Puerto TCP"), 102, 1, 65535),
     Field("rack", tr("Rack"), 0, 0, 7), Field("slot", tr("Slot"), 1, 0, 31),
     Field("timeout_ms", tr("Timeout (ms)"), 5000, 100, 60000),
     Field("gap_bytes", tr("Leer huecos de hasta (bytes)"), S7_GAP, 0, 200)),
    (Field("db", tr("DB"), 1, 1, 65535), Field("offset", tr("Byte"), 0, 0, 65535),
     Field("encoding", tr("Codificación"), "float32", choices=(("bool", "BOOL", ("bool",)),
          ("uint8", "BYTE", ("int",)), ("int16", "INT", ("int",)),
          ("int32", "DINT", ("int",)), ("float32", "REAL", ("float",)))),
     Field("bit", tr("Bit"), 0, 0, 7, kinds=("bool",))), normalize_s7, check_s7, describe_s7,
    notation=AddressNotation(frozenset({"db", "offset", "encoding", "bit"}), describe_s7, normalize_s7),
    extent=extent_s7, place=place_s7)

from .modbus import ModbusTCP
from .ads import TwinCatADS
from .opcua import OpcUaClient
from .modbus_rtu import ModbusRTU
from .serial_ascii import SerialAscii

REGISTRY = {"s7": S7, "modbus_tcp": ModbusTCP, "ads": TwinCatADS, "opcua": OpcUaClient,
            "modbus_rtu": ModbusRTU, "serial_ascii": SerialAscii}


def definition(protocol):
    return REGISTRY[protocol].definition


def create(config, project_root=None):
    """Instantiate an adapter. Adapters that keep per-installation files (certificates,
    passwords) receive the project folder through ``attach``."""
    adapter = REGISTRY[config["protocol"]](config)
    if project_root is not None and hasattr(adapter, "attach"):
        adapter.attach(project_root)
    return adapter


def read_groups(adapter, requests):
    """Reads for one acquisition cycle over ``requests`` = [(address, kind), ...].

    Returns callables, always the same ones for the life of the connection: prepare once and
    call them in order every cycle, or only some of them to read their variables again. Each
    returns ``{request index: value | Exception | Uncertain}``. An index that is missing was not
    read this time (its quality does not change). ``GroupError`` marks the whole group; any other
    exception is a failure of the connection. Adapters with ``prepare_reads`` group the requests
    themselves; the rest read one variable per call.
    """
    prepare = getattr(adapter, "prepare_reads", None)
    if prepare:
        return prepare(requests)
    def read(index, address, kind):
        try:
            return {index: adapter.read(address, kind)}
        except (AddressError, DeviceError) as exc:
            return {index: exc}
    return [lambda index=index, address=address, kind=kind: read(index, address, kind)
            for index, (address, kind) in enumerate(requests)]


def read_plan(connection, tags):
    """Requests that ``connection`` will send every cycle for ``tags`` (``Project.tags()``) and why
    they are not fewer. It does not connect; it uses the same planner as the acquisition.
    An invalid binding raises ``ValueError``."""
    names = [name for name, tag in tags.items() if (tag.get("binding") or {}).get("connection") == connection["id"]]
    requests = [(tags[name]["binding"]["address"], tags[name]["type"]) for name in names]
    plan = getattr(REGISTRY[connection["protocol"]], "plan_reads", None)
    if plan:
        reads, notes = plan(connection, requests)
    else:
        spec = definition(connection["protocol"])
        reads, notes = [PlannedRead((index,), spec.describe(spec.validate_binding(address, kind, False), kind))
                        for index, (address, kind) in enumerate(requests)], ()
    return ReadPlan(tuple(names), tuple(reads), tuple(notes))


def binding_summary(binding, connections, kind):
    if not binding:
        return "—"
    config = next(c for c in connections if c["id"] == binding["connection"])
    spec = definition(config["protocol"])
    return spec.describe(spec.validate_binding(binding["address"], kind, False), kind)


def register(protocol, factory):
    if protocol in REGISTRY:
        raise ValueError(tr("Protocolo ya registrado: {protocol}", protocol=protocol))
    if not isinstance(getattr(factory, "definition", None), ProtocolDefinition):
        raise ValueError(tr("El adaptador necesita una ProtocolDefinition"))
    REGISTRY[protocol] = factory
