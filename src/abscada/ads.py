"""Beckhoff TwinCAT ADS over AMS/TCP, implemented without the TwinCAT router.

Talks directly to the PLC on TCP 48898. The PLC must hold a static route for this
PC (its AMS Net ID and IP), as with any ADS client that does not run through a
local TwinCAT router.

A binding names either a PLC symbol ("MAIN.bStart", "GVL.rTemp") or a raw
index group / offset ("0x4020:0" = %MB0 on TwinCAT 2, "0xF030:4" = %QB4).
Symbol handles are cached per connection and refreshed once if the PLC
program changed underneath them.
"""
from __future__ import annotations

import re
import socket
import struct
import time

from .block_reads import describe_chunks
from .protocol_definition import AddressError, AddressNotation, Extent, Field, ProtocolDefinition, ValueRangeError, pack
from .i18n import tr

AMS_TCP_PORT = 48898
SOURCE_PORT = 32905

CMD_READ_DEVICE_INFO, CMD_READ, CMD_WRITE, CMD_READ_STATE, CMD_READ_WRITE = 1, 2, 3, 4, 9
STATE_REQUEST, STATE_RESPONSE = 0x0004, 0x0005
IG_SYM_HANDLE_BY_NAME, IG_SYM_VALUE_BY_HANDLE, IG_SYM_RELEASE_HANDLE = 0xF003, 0xF005, 0xF006
# Sum read: many (group, offset, length) reads in one request; TwinCAT accepts up to 500.
IG_SUM_READ, SUM_READ_MAX = 0xF080, 500
# Symbols resolved, or variables read one by one, before letting the orders in.
SLICE = 25
# A symbol that does not exist is looked up again after this time, not every cycle.
MISSING_RETRY = 10
# Handles are given back on close for this long at most; the PLC keeps the rest until it restarts.
RELEASE_SECONDS = 1.0
# Longest answer accepted: 500 STRING(255) are 130 kB. A longer length is a corrupt frame.
MAX_FRAME = 4 * 1024 * 1024

# PLC type -> (struct format, size, SCADA kind). Little endian, like the PLC.
TYPES = {
    "BOOL": ("?", 1, "bool"),
    "INT": ("h", 2, "int"), "DINT": ("i", 4, "int"), "SINT": ("b", 1, "int"), "USINT": ("B", 1, "int"),
    "BYTE": ("B", 1, "int"), "UINT": ("H", 2, "int"), "WORD": ("H", 2, "int"), "UDINT": ("I", 4, "int"),
    "DWORD": ("I", 4, "int"), "LINT": ("q", 8, "int"), "ULINT": ("Q", 8, "int"),
    "REAL": ("f", 4, "float"), "LREAL": ("d", 8, "float"),
    "STRING": (None, None, "string"),
}

ERRORS = {
    0x6: tr("puerto ADS de destino no encontrado (¿runtime PLC parado o puerto 851/801 incorrecto?)"),
    0x7: tr("AMS Net ID de destino no encontrado"),
    0x700: tr("error general del dispositivo"), 0x701: tr("servicio no soportado"), 0x702: tr("grupo de índice no válido"),
    0x703: tr("offset no válido"), 0x704: tr("lectura/escritura no permitida"), 0x705: tr("tamaño de datos incorrecto"),
    0x706: tr("valor de datos no válido"), 0x707: tr("dispositivo no preparado"), 0x708: "dispositivo ocupado",
    0x710: tr("símbolo no encontrado"), 0x711: tr("versión de símbolos no válida (programa del PLC cambiado)"),
    0x745: tr("tiempo de espera agotado"), 0x74C: "acceso denegado",
}
STALE_HANDLE = {0x710, 0x711, 0x702}
# Errors about one address (the symbol, its offset, its size or its access), not about the link.
ADDRESS_ERRORS = {0x702, 0x703, 0x704, 0x705, 0x706, 0x710, 0x711, 0x74C}

_RAW_ADDRESS = re.compile(r"^(0x[0-9a-fA-F]+|\d+):(0x[0-9a-fA-F]+|\d+)$")
_SYMBOL = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\[[0-9, ]+\])?(\.[A-Za-z_][A-Za-z0-9_]*(\[[0-9, ]+\])?)*$")
_NET_ID = re.compile(r"^\d{1,3}(\.\d{1,3}){5}$")


class AdsError(ConnectionError):
    def __init__(self, code, context=""):
        self.code = code
        detail = ERRORS.get(code, "error ADS")
        super().__init__(f"ADS 0x{code:X}: {detail}{' · ' + context if context else ''}")


def net_id_bytes(text):
    if not _NET_ID.match(text or "") or any(int(p) > 255 for p in text.split(".")):
        raise ValueError(tr("AMS Net ID inválido: {text!r} (ejemplo 5.80.201.232.1.1)", text=text))
    return bytes(int(p) for p in text.split("."))


def size_of(address):
    fmt, size, _ = TYPES[address["encoding"]]
    return address.get("length", 80) + 1 if address["encoding"] == "STRING" else size


def encode(address, kind, value):
    encoding = address["encoding"]
    if encoding == "STRING":
        length = address.get("length", 80)
        try:
            data = str(value).encode("cp1252")
        except UnicodeEncodeError:
            raise ValueRangeError(tr("El PLC no admite estos caracteres: {value}", value=value)) from None
        if len(data) > length:
            raise ValueRangeError(tr("{value} no cabe en {encoding}", value=value, encoding=f"STRING({length})"))
        return data + b"\x00" * (size_of(address) - len(data))
    return pack("<" + TYPES[encoding][0], value, encoding)


def decode(address, data):
    if address["encoding"] == "STRING":
        return data.split(b"\x00", 1)[0].decode("cp1252", errors="replace")
    size = size_of(address)
    if len(data) < size:
        raise AddressError(tr("Respuesta incompleta: {got} de {size} bytes", got=len(data), size=size))
    return struct.unpack("<" + TYPES[address["encoding"]][0], data[:size])[0]


def raw_address(symbol):
    match = _RAW_ADDRESS.match(symbol)
    return (int(match.group(1), 0), int(match.group(2), 0)) if match else None


# --------------------------------------------------------------------------
# Protocol definition used by Studio forms and project validation
# --------------------------------------------------------------------------
def normalize(address, kind):
    if isinstance(address, str):
        return {"symbol": address}
    if not isinstance(address, dict):
        raise ValueError(tr("ADS necesita un símbolo o grupo:offset"))
    return dict(address)


def check_binding(address, kind, writable):
    symbol = address["symbol"].strip()
    if not (raw_address(symbol) or _SYMBOL.match(symbol)):
        raise ValueError(tr("Símbolo ADS inválido: {symbol!r}; ejemplos MAIN.bMarcha, GVL.aDatos[3] o 0x4020:0", symbol=symbol))
    if TYPES[address["encoding"]][2] != kind:
        raise ValueError(tr("Tipo SCADA incompatible con el tipo del PLC"))


def describe(address, kind):
    a = normalize(address, kind)
    detail = f"STRING({a.get('length', 80)})" if a.get("encoding") == "STRING" else a.get("encoding", "")
    return f"{a.get('symbol', '?')} · {detail}"


def extent(address, kind):
    """Bytes of a group:offset; a symbol has no position."""
    raw = raw_address(address["symbol"].strip())
    if raw is None:
        return None
    group, start = raw
    return Extent((group,), start, start + size_of(address), f"0x{group:X} · {start}…{start + size_of(address) - 1}")


def place(address, kind, position):
    """The next address written like this one, group in the same base."""
    group = address["symbol"].partition(":")[0].strip()
    align = 1 if address["encoding"] == "STRING" else size_of(address)
    return {**address, "symbol": f"{group}:{-(-position // align) * align}"}


SYMBOL = Field("symbol", tr("Símbolo o grupo:offset"), "MAIN.variable")
DEFINITION = ProtocolDefinition(
    tr("Beckhoff TwinCAT ADS"),
    (Field("host", tr("IP del PLC"), "192.168.1.100"),
     Field("port", tr("Puerto TCP"), AMS_TCP_PORT, 1, 65535),
     Field("ams_net_id", tr("AMS Net ID del PLC"), "192.168.1.100.1.1"),
     Field("ams_port", tr("Puerto ADS (851 TC3 · 801 TC2)"), 851, 1, 65535),
     Field("local_ams_net_id", tr("AMS Net ID local (auto = IP + .1.1)"), "auto"),
     Field("timeout_ms", tr("Timeout (ms)"), 1000, 100, 10000)),
    (SYMBOL,
     Field("encoding", tr("Tipo PLC"), "REAL", choices=tuple((name, name, (spec[2],)) for name, spec in TYPES.items())),
     Field("length", tr("Longitud STRING"), 80, 1, 255, kinds=("string",))),
    normalize, check_binding, describe, notation=AddressNotation.of(SYMBOL), extent=extent, place=place)


# --------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------
class AdsClient:
    """Minimal synchronous AMS/TCP client: one request in flight at a time."""

    def __init__(self, host, target_net_id, target_port=851, tcp_port=AMS_TCP_PORT, local_net_id="auto", timeout=1.0):
        self.host, self.tcp_port, self.timeout = host, tcp_port, timeout
        self.target = net_id_bytes(target_net_id)
        self.target_port = target_port
        self.local_net_id = local_net_id
        self.source = None
        self.sock = None
        self.invoke = 0
        self.requests = 0

    def open(self):
        self.sock = socket.create_connection((self.host, self.tcp_port), timeout=self.timeout)
        self.sock.settimeout(self.timeout)
        local = self.local_net_id
        if not local or local == "auto":
            local = self.sock.getsockname()[0] + ".1.1"
        self.source = net_id_bytes(local)

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def _recv(self, count, deadline):
        chunks = bytearray()
        while len(chunks) < count:
            self.sock.settimeout(max(0.001, deadline - time.monotonic()))
            chunk = self.sock.recv(count - len(chunks))
            if not chunk:
                raise ConnectionError(tr("El PLC cerró la conexión ADS"))
            chunks += chunk
        return bytes(chunks)

    def request(self, command, payload=b""):
        if not self.sock:
            raise ConnectionError(tr("Conexión ADS no abierta"))
        self.invoke = (self.invoke + 1) & 0xFFFFFFFF
        self.requests += 1
        header = struct.pack("<6sH6sHHHIII", self.target, self.target_port, self.source, SOURCE_PORT,
                             command, STATE_REQUEST, len(payload), 0, self.invoke)
        try:
            self.sock.settimeout(self.timeout)
            self.sock.sendall(struct.pack("<HI", 0, len(header) + len(payload)) + header + payload)
            error, data = self._answer(command, time.monotonic() + self.timeout)
        except OSError:
            # Half an answer may be left in the stream: what follows cannot be trusted.
            self.close()
            raise
        if error:
            raise AdsError(error)
        return data

    def _answer(self, command, deadline):
        while True:
            _, length = struct.unpack("<HI", self._recv(6, deadline))
            if not 32 <= length <= MAX_FRAME:
                raise ConnectionError(tr("Respuesta ADS no válida: trama de {length} bytes", length=length))
            frame = self._recv(length, deadline)
            (_, _, _, _, cmd, _, data_length, error, invoke) = struct.unpack("<6sH6sHHHIII", frame[:32])
            if invoke != self.invoke or cmd != command:
                continue  # stale answer to an earlier request
            data = frame[32:]
            if len(data) != data_length or (not error and len(data) < 4):
                raise ConnectionError(tr("Respuesta ADS incompleta"))
            return error, data

    @staticmethod
    def _result(data, context=""):
        code = struct.unpack_from("<I", data)[0]
        if code:
            raise AdsError(code, context)

    @staticmethod
    def _content(data):
        """The bytes of a read: length and data after the result code."""
        if len(data) < 8 or len(data) < 8 + struct.unpack_from("<I", data, 4)[0]:
            raise ConnectionError(tr("Respuesta ADS incompleta"))
        return data[8:8 + struct.unpack_from("<I", data, 4)[0]]

    def read(self, group, offset, size, context=""):
        data = self.request(CMD_READ, struct.pack("<III", group, offset, size))
        self._result(data, context)
        return self._content(data)

    def write(self, group, offset, payload, context=""):
        data = self.request(CMD_WRITE, struct.pack("<III", group, offset, len(payload)) + payload)
        self._result(data, context)

    def read_write(self, group, offset, read_size, payload, context=""):
        data = self.request(CMD_READ_WRITE, struct.pack("<IIII", group, offset, read_size, len(payload)) + payload)
        self._result(data, context)
        return self._content(data)

    def read_state(self):
        data = self.request(CMD_READ_STATE)
        self._result(data)
        if len(data) < 8:
            raise ConnectionError(tr("Respuesta ADS incompleta"))
        return struct.unpack_from("<HH", data, 4)  # (ADS state, device state); 5 = RUN

    def handle(self, symbol):
        data = self.read_write(IG_SYM_HANDLE_BY_NAME, 0, 4, symbol.encode("cp1252") + b"\x00", symbol)
        if len(data) < 4:
            raise ConnectionError(tr("Respuesta ADS incompleta"))
        return struct.unpack_from("<I", data)[0]

    def release(self, handle):
        self.write(IG_SYM_RELEASE_HANDLE, 0, struct.pack("<I", handle))


class TwinCatADS:
    """Connector contract (connect/read/write/close) on top of AdsClient."""
    definition = DEFINITION

    def __init__(self, config):
        self.config = config
        self.client = None
        self.handles = {}
        self.missing = {}   # symbol -> (monotonic time of the next look-up, error)

    @property
    def transport_requests(self):
        return self.client.requests if self.client else 0

    def connect(self):
        c = self.config
        self.client = AdsClient(c["host"], c.get("ams_net_id", "") or c["host"] + ".1.1", c.get("ams_port", 851),
                                c.get("port", AMS_TCP_PORT), c.get("local_ams_net_id", "auto"), c.get("timeout_ms", 1000) / 1000)
        self.client.open()
        ads_state, _ = self.client.read_state()
        if ads_state != 5:
            raise ConnectionError(tr("El PLC no está en RUN (estado ADS {ads_state})", ads_state=ads_state))

    # -- where a variable is ----------------------------------------------
    def _location(self, a):
        """Index group and offset of a variable. A symbol that does not exist is an AddressError."""
        symbol = a["symbol"].strip()
        raw = raw_address(symbol)
        if raw:
            return raw
        key = symbol.lower()  # TwinCAT symbol names are case-insensitive
        if key not in self.handles:
            missing = self.missing.get(key)
            if missing and time.monotonic() < missing[0]:
                raise AddressError(missing[1])
            try:
                self.handles[key] = self.client.handle(symbol)
            except AdsError as error:
                if error.code not in ADDRESS_ERRORS:
                    raise
                self.missing[key] = (time.monotonic() + MISSING_RETRY, str(error))
                raise AddressError(str(error)) from None
            self.missing.pop(key, None)
        return IG_SYM_VALUE_BY_HANDLE, self.handles[key]

    def _access(self, a, operation):
        """Run operation(group, offset) on a variable, resolving its symbol once more if the
        handle is stale (the PLC program changed)."""
        for attempt in (0, 1):
            location = self._location(a)
            try:
                return operation(*location)
            except AdsError as error:
                stale = self.handles.pop(a["symbol"].strip().lower(), None) is not None and error.code in STALE_HANDLE
                if stale and not attempt:
                    continue
                if error.code in ADDRESS_ERRORS:
                    raise AddressError(str(error)) from None
                raise

    # -- reads -------------------------------------------------------------
    def _read(self, a):
        return decode(a, self._access(a, lambda group, offset: self.client.read(group, offset, size_of(a), a["symbol"])))

    def read(self, address, kind):
        return self._read(self.definition.validate_binding(address, kind, False))

    def prepare_reads(self, requests):
        """Sum reads of up to 500 variables per request, after resolving their symbols in slices;
        a PLC without sum reads gets one request per variable, in slices too. Orders enter
        between slices. A missing symbol only fails its own variable."""
        addresses = [self.definition.validate_binding(address, kind, False) for address, kind in requests]
        everything = range(len(addresses))
        if len(addresses) < 2 or not self._sums_reads():
            return [lambda chunk=everything[start:start + SLICE]: self._read_each(addresses, chunk)
                    for start in range(0, len(addresses), SLICE)]
        symbols = list({a["symbol"].strip().lower(): a for a in addresses if not raw_address(a["symbol"].strip())}.values())
        return ([lambda chunk=symbols[start:start + SLICE]: self._resolve(chunk) for start in range(0, len(symbols), SLICE)]
                + [lambda chunk=everything[start:start + SUM_READ_MAX]: self._sum_read(addresses, chunk)
                   for start in range(0, len(addresses), SUM_READ_MAX)])

    @classmethod
    def plan_reads(cls, config, requests):
        for address, kind in requests:
            cls.definition.validate_binding(address, kind, False)
        return describe_chunks(len(requests), SUM_READ_MAX, tr("lectura agrupada ADS")), \
            [tr("Un PLC sin lecturas agrupadas (sum commands) recibe una petición por variable")]

    def _sums_reads(self):
        """Ask for one byte with a sum read: the runtime answers it or does not know the service."""
        try:
            self.client.read_write(IG_SUM_READ, 1, 5, struct.pack("<III", 0x4020, 0, 1))
        except AdsError as error:
            if error.code not in ADDRESS_ERRORS | {0x701}:
                raise
            return False
        return True

    def _resolve(self, addresses):
        """Get the handles still unknown. It reads no variable; no request once all are known."""
        for a in addresses:
            try:
                self._location(a)
            except AddressError:
                pass   # reported by the read of its variables
        return {}

    def _read_each(self, addresses, chunk):
        result = {}
        for index in chunk:
            try:
                result[index] = self._read(addresses[index])
            except AddressError as error:
                result[index] = error
        return result

    def _sum_read(self, addresses, chunk):
        result, items = {}, []
        for index in chunk:
            try:
                items.append((index, self._location(addresses[index]), size_of(addresses[index])))
            except AddressError as error:
                result[index] = error
        if not items:
            return result
        payload = b"".join(struct.pack("<III", *location, size) for _, location, size in items)
        expected = 4 * len(items) + sum(size for _, _, size in items)
        data = self.client.read_write(IG_SUM_READ, len(items), expected, payload)
        if len(data) != expected:
            raise ConnectionError(tr("Respuesta ADS incompleta"))
        position = 4 * len(items)
        for number, (index, _, size) in enumerate(items):
            code, a = struct.unpack_from("<I", data, 4 * number)[0], addresses[index]
            if code:
                if code in STALE_HANDLE:
                    self.handles.pop(a["symbol"].strip().lower(), None)  # resolved again next cycle
                result[index] = AddressError(str(AdsError(code, a["symbol"])))
            else:
                result[index] = decode(a, data[position:position + size])
            position += size
        return result

    def write(self, address, kind, value):
        a = self.definition.validate_binding(address, kind, True)
        payload = encode(a, kind, value)
        self._access(a, lambda group, offset: self.client.write(group, offset, payload, a["symbol"]))

    def close(self):
        if not self.client:
            return
        try:
            deadline = time.monotonic() + RELEASE_SECONDS
            for handle in self.handles.values():
                if time.monotonic() >= deadline:
                    break
                try:
                    self.client.release(handle)
                except OSError:
                    break
        finally:
            self.handles.clear()
            self.client.close()
            self.client = None
