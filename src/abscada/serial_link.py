"""What the serial connectors share: the byte transport (``Link``: serial port or raw TCP to a
serial-to-Ethernet converter), how frames are cut (``Framer``) and whose turn it is to speak
(``Turns``). It knows nothing about the device."""
import codecs
import select
import socket
import time
from dataclasses import dataclass, field
from .protocol_definition import DeviceError, Field
from .i18n import tr


def transport_fields(baudrate=9600):
    """Connection fields of the link. Studio shows all of them; each transport uses its own."""
    return (
        Field("transport", tr("Medio"), "serial", choices=(
            ("serial", tr("Puerto serie"), ()), ("tcp", tr("TCP (conversor serie-Ethernet)"), ()))),
        Field("port", tr("Puerto serie (COM3, /dev/ttyUSB0…)"), "COM1"),
        Field("baudrate", tr("Baudios"), baudrate, 50, 4000000),
        Field("bytesize", tr("Bits de datos"), 8, 5, 8, choices=tuple((n, str(n), ()) for n in (7, 8))),
        Field("parity", tr("Paridad"), "N", choices=(("N", tr("Ninguna"), ()), ("E", tr("Par"), ()),
                                                    ("O", tr("Impar"), ()), ("M", tr("Marca"), ()), ("S", tr("Espacio"), ()))),
        Field("stopbits", tr("Bits de parada"), 1, 1, 2, choices=((1, "1", ()), (2, "2", ()))),
        Field("host", tr("IP / host (TCP)"), "127.0.0.1"),
        Field("tcp_port", tr("Puerto TCP"), 4001, 1, 65535),
        Field("timeout_ms", tr("Timeout de respuesta (ms)"), 1000, 10, 60000))


def unescape(text):
    """Text typed in Studio with escapes (``\\r``, ``\\n``, ``\\t``, ``\\x02``) as characters."""
    try:
        return codecs.decode(text.encode("latin-1", "backslashreplace"), "unicode_escape")
    except (UnicodeError, ValueError) as exc:
        raise ValueError(tr("Secuencia de escape inválida: {text}", text=text)) from exc


def encode(text, encoding):
    """Text to send. ``hex`` takes byte pairs ("01 03 00 0A"); the rest accept escapes."""
    if encoding == "hex":
        try:
            return bytes.fromhex(text)
        except ValueError as exc:
            raise ValueError(tr("Hexadecimal inválido: {text}", text=text)) from exc
    try:
        return unescape(text).encode("latin-1" if encoding == "ascii" else encoding)
    except UnicodeError as exc:
        raise ValueError(tr("El texto no se puede enviar en {encoding}: {text}", encoding=encoding, text=text)) from exc


def decode(data, encoding):
    if encoding == "hex":
        return data.hex(" ").upper()
    return data.decode(encoding, "replace")


class Framer:
    """Cut a byte stream into frames. Delimiters are not part of the frame; empty frames are dropped."""
    LIMIT = 65536

    def __init__(self, mode="terminator", start=b"", end=b"\r\n", length=16, silence=0.05):
        if mode in ("terminator", "start_end") and not end:
            raise ValueError(tr("El terminador de trama no puede estar vacío"))
        if mode == "start_end" and not start:
            raise ValueError(tr("El inicio de trama no puede estar vacío"))
        self.mode, self.start, self.end, self.length, self.silence = mode, start, end, length, silence
        self.buffer, self.last = b"", 0.0

    def feed(self, data, now):
        frames = self.expire(now) if self.mode == "silence" else []
        self.buffer += data
        self.last = now
        if self.mode == "terminator":
            *frames_, self.buffer = self.buffer.split(self.end)
            frames += frames_
        elif self.mode == "start_end":
            while True:
                begin = self.buffer.find(self.start)
                if begin < 0:
                    self.buffer = self.buffer[-(len(self.start) - 1):] if len(self.start) > 1 else b""
                    break
                finish = self.buffer.find(self.end, begin + len(self.start))
                if finish < 0:
                    self.buffer = self.buffer[begin:]
                    break
                frames.append(self.buffer[begin + len(self.start):finish])
                self.buffer = self.buffer[finish + len(self.end):]
        elif self.mode == "length":
            while len(self.buffer) >= self.length:
                frames.append(self.buffer[:self.length])
                self.buffer = self.buffer[self.length:]
        if len(self.buffer) > self.LIMIT:  # wrong terminator: never grow without bound
            self.buffer = self.buffer[-self.LIMIT:]
        return [f for f in frames if f]

    def expire(self, now):
        """In silence mode, the pending bytes are a frame once the line has been quiet long enough."""
        if self.mode == "silence" and self.buffer and now - self.last >= self.silence:
            frame, self.buffer = self.buffer, b""
            return [frame]
        return []


class Link:
    """Open byte stream. One thread may read while another writes."""

    def __init__(self, config):
        self.config = config
        self.serial = self.socket = None
        self.buffer = b""

    def open(self):
        c = self.config
        if c.get("transport", "serial") == "tcp":
            self.socket = socket.create_connection((c.get("host", "127.0.0.1"), c.get("tcp_port", 4001)),
                                                   timeout=c.get("timeout_ms", 1000) / 1000)
            self.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        else:
            import serial
            # serial_for_url also accepts pyserial URLs (loop://, socket://, rfc2217://).
            self.serial = serial.serial_for_url(
                c.get("port", "COM1"), baudrate=c.get("baudrate", 9600), bytesize=c.get("bytesize", 8),
                parity=c.get("parity", "N"), stopbits=c.get("stopbits", 1), timeout=0.02, write_timeout=2)

    def read(self, timeout):
        """Bytes received within ``timeout`` seconds; b"" when none arrived."""
        if self.buffer:
            data, self.buffer = self.buffer, b""
            return data
        if self.socket:
            ready, _, _ = select.select([self.socket], [], [], timeout)
            if not ready:
                return b""
            data = self.socket.recv(4096)
            if not data:
                raise ConnectionError(tr("El equipo ha cerrado la conexión TCP"))
            return data
        if self.serial is None:
            raise ConnectionError(tr("Puerto cerrado"))
        deadline = time.monotonic() + timeout
        while True:
            data = self.serial.read(max(1, self.serial.in_waiting))
            if data or time.monotonic() >= deadline:
                return data

    def discard_input(self):
        """Drop what has arrived and nobody has read; how many bytes there were."""
        dropped, self.buffer = len(self.buffer), b""
        if self.serial:
            dropped += self.serial.in_waiting
            self.serial.reset_input_buffer()
        elif self.socket:
            while select.select([self.socket], [], [], 0)[0]:
                data = self.socket.recv(4096)
                if not data:
                    raise ConnectionError(tr("El equipo ha cerrado la conexión TCP"))
                dropped += len(data)
        return dropped

    def write(self, data):
        if self.socket:
            self.socket.sendall(data)
        elif self.serial is not None:
            self.serial.write(data)
            self.serial.flush()
        else:
            raise ConnectionError(tr("Puerto cerrado"))

    def close(self):
        for stream in (self.serial, self.socket):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        self.serial = self.socket = None


# --------------------------------------------------------------------------
# Whose turn it is
# --------------------------------------------------------------------------
class LineError(DeviceError):
    """A request without a usable answer; the line itself works."""


class NoAnswer(LineError):
    """Nothing came, neither in time nor while waiting for silence."""


class LateAnswer(LineError):
    """The answer is certainly the one to this request, but it came after the timeout."""
    def __init__(self, message, content):
        super().__init__(message)
        self.content = content


class OutOfStep(LineError):
    """What arrived, or would arrive, may be the answer to an earlier request."""


class Garbled(LineError):
    """Bytes that are not a whole frame (CRC, unknown length)."""


@dataclass(frozen=True)
class Answer:
    """A frame from the line. ``function`` and ``detail`` are all it says about its request;
    without ``detail`` (an exception, plain text) it may answer any request of that function."""
    content: object
    peer: object = None
    function: object = None
    detail: object = None

    def fits(self, function, detail):
        return self.function == function and self.detail in (None, detail)


@dataclass
class _Owed:
    """Requests a device has not answered: it may still do it."""
    requests: set = field(default_factory=set)  # (function, detail) of each one
    quiet_until: float | None = None            # listening: in step again if nothing comes until then

    def may_be_answered_by(self, answer):
        return any(answer.fits(*request) for request in self.requests)


class Turns:
    """One request at a time over a line whose answers do not say which request they answer.

    Taking a late answer for the next one shifts every value from then on, so a value is only
    delivered when no earlier request can have caused its frame:

    1. After a timeout or a damaged frame nothing is sent until the line has been silent for
       another timeout. An answer that comes meanwhile settles it: there was only one to come.
    2. If it never came, the device *owes* an answer. The next one is believed only if it cannot
       be the one owed: devices answer in order, so another function or length proves that
       everything before it is gone. If they cannot be told apart it is dropped, and nothing that
       could be confused is asked again until the device has been silent for ``PATIENCE`` timeouts.

    Each ``peer`` (slave) has its own debts: the rest of the bus only waits for step 1. An answer
    may be as late as it likes; what this cannot see is a device that owes several and lets more
    than ``PATIENCE`` timeouts pass between two of them.

    ``line`` gives ``clear()`` (drop the input; true if there were answers in it),
    ``send(data)`` and ``receive(deadline)`` (an ``Answer``, ``TimeoutError`` or ``Garbled``)."""
    PATIENCE = 5

    def __init__(self, line, timeout, clock=time.monotonic):
        self.line, self.timeout, self.clock = line, timeout, clock
        self.owed = {}

    def ask(self, data, peer=None, function=None, detail=None):
        """Send ``data`` and return the content of its answer, or raise a ``LineError``."""
        if self.line.clear():
            self._disturbed()
        self._admit(peer, function, detail)
        self.line.send(data)
        sent = self.clock()
        deadline, late, trouble = sent + self.timeout, False, None
        while True:
            try:
                answer = self.line.receive(deadline)
            except TimeoutError:
                if late:
                    break
                late, deadline = True, self.clock() + self.timeout
                continue
            except Garbled as exc:
                trouble, late = exc, True
                self._disturbed()
            else:
                if answer.peer == peer and answer.fits(function, detail):
                    if not self._believe(peer, answer):
                        raise OutOfStep(tr("respuesta descartada: puede ser la de una petición anterior"))
                    if late:
                        raise LateAnswer(tr("respondió en {elapsed} ms, más que el timeout de {timeout} ms",
                                            elapsed=round((self.clock() - sent) * 1000), timeout=round(self.timeout * 1000)), answer.content)
                    return answer.content
                self._heard(answer.peer)
                if answer.peer == peer:
                    trouble = OutOfStep(tr("la respuesta no corresponde a la petición"))
            if late:
                if self.clock() - sent > (1 + self.PATIENCE) * self.timeout:
                    raise ConnectionError(tr("La línea no queda en silencio"))
                deadline = self.clock() + self.timeout
        if isinstance(trouble, Garbled):
            if self.owed:   # whose answer was it? With no debts there was only one to come
                self.owe(peer, function, detail)
            raise trouble
        self.owe(peer, function, detail)
        raise trouble or NoAnswer(tr("no responde"))

    def owe(self, peer=None, function=None, detail=None):
        """An answer was expected and has not come: it may still do it."""
        owed = self.owed.setdefault(peer, _Owed())
        owed.requests.add((function, detail))
        owed.quiet_until = None

    def _admit(self, peer, function, detail):
        owed = self.owed.get(peer)
        if owed is None or owed.quiet_until is None:
            return
        if self.clock() >= owed.quiet_until:
            del self.owed[peer]
        elif (function, detail) in owed.requests:
            raise OutOfStep(tr("sin preguntar: se espera a que no lleguen respuestas atrasadas"))

    def _believe(self, peer, answer):
        """The answer fits the request: whether nothing owed can have caused it."""
        owed = self.owed.get(peer)
        if owed is not None:
            if owed.may_be_answered_by(answer):
                self._heard(peer)
                return False
            del self.owed[peer]
        return True

    def _heard(self, peer):
        """``peer`` answers again: from now on, silence means that it owes nothing."""
        if peer in self.owed:
            self.owed[peer].quiet_until = self.clock() + self.PATIENCE * self.timeout

    def _disturbed(self):
        """Something came and nobody knows from whom: it was no silence for those listened to."""
        for peer, owed in self.owed.items():
            if owed.quiet_until is not None:
                self._heard(peer)


class Rests:
    """Who does not answer is left alone for 1, 2, 4... up to 30 s: each timeout delays the others."""
    FIRST, MAX = 1, 30

    def __init__(self):
        self.resting = {}   # key -> (until, wait, error)

    def check(self, key):
        """Raise the last error of ``key`` while it rests."""
        until, _, error = self.resting.get(key, (0, 0, None))
        if error is not None and time.monotonic() < until:
            raise type(error)(str(error))

    def silent(self, key, error):
        wait = min(self.MAX, self.resting[key][1] * 2) if key in self.resting else self.FIRST
        self.resting[key] = time.monotonic() + wait, wait, error

    def answered(self, key):
        self.resting.pop(key, None)
