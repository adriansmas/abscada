"""Protocol-owned configuration schemas, independent of Qt and network libraries."""
import re
import struct
from dataclasses import dataclass, field as dataclass_field
from typing import Callable
from .i18n import tr


class GroupError(Exception):
    """A grouped read failed for its own requests only (``DeviceError`` in the whole group);
    the connection stays open and the other groups keep their values."""
    def __init__(self, indices, message):
        super().__init__(message)
        self.indices = list(indices)


class AddressError(Exception):
    """One address cannot be read or written (it does not exist, is refused, holds no valid
    value): only its variable goes bad; the connection is fine and stays open.

    ``adapter.read`` raises it; a grouped read may also return it as the value of an index."""


class DeviceError(Exception):
    """The device cannot serve a request now, whatever its address (busy, internal fault, silent
    on a shared bus, function not supported). The link is fine and stays open."""


class NotYet(DeviceError):
    """Nothing can be said for the moment, with the device working: asking again later will do."""


class DoubtfulError(DeviceError):
    """The device answered with a general fault that some makers also use for an address that
    does not exist (Modbus exception 4). A grouped read finds out which of the two it is."""


class ValueRangeError(ValueError):
    """The value of an order does not fit in the type the device stores."""


def pack(fmt, value, encoding):
    """``struct.pack`` for an order: a value that does not fit is a ``ValueRangeError``."""
    try:
        return struct.pack(fmt, value)
    except (struct.error, OverflowError):
        raise ValueRangeError(tr("{value} no cabe en {encoding}", value=value, encoding=encoding)) from None


@dataclass(frozen=True)
class Uncertain:
    """A value the device delivers with a doubtful quality (OPC UA ``Uncertain*``)."""
    value: object
    reason: str = ""


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    default: object
    minimum: int | None = None
    maximum: int | None = None
    choices: tuple = ()  # (stored value, display label, compatible logical types)
    kinds: tuple = ()
    optional: bool = False  # text fields only: an empty value is allowed

    def options(self, kind=None):
        return [(value, label) for value, label, kinds in self.choices
                if kind is None or not kinds or kind in kinds]

    def usual(self, kind=None):
        """The value of a field that is not indicated."""
        options = [value for value, _ in self.options(kind)]
        return self.default if not options or self.default in options else options[0]

    def parse(self, text, kind=None):
        """The value written in a cell: a number, or an option by its value or its label."""
        if self.choices:
            text = text.strip()
            options = self.options(kind)
            for match in (lambda value, label: text == str(value),
                          lambda value, label: text.casefold() in (str(value).casefold(), label.casefold())):
                found = [value for value, label in options if match(value, label)]
                if found:
                    return found[0]
            raise ValueError(tr("{label}: «{text}» no vale; se admite {options}", label=self.label, text=text,
                                options=", ".join(label for _, label in options)))
        if isinstance(self.default, int):
            if not re.fullmatch(r"\s*[0-9]+\s*", text):
                raise ValueError(tr("{label}: se esperaba un entero", label=self.label))
            value = int(text)
        else:
            value = text
        self.validate(value, kind)
        return value

    def validate(self, value, kind=None):
        if isinstance(self.default, int):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(tr("{label}: se esperaba un entero", label=self.label))
            if not self.minimum <= value <= self.maximum:
                raise ValueError(tr("{label}: fuera de rango", label=self.label))
        elif not isinstance(value, str) or (not value.strip() and not self.optional):
            raise ValueError(tr("{label}: valor vacío o inválido", label=self.label))
        if self.choices and value not in [v for v, _ in self.options(kind)]:
            raise ValueError(tr("{label}: valor incompatible con {kind_or_el_protocolo}", label=self.label, kind_or_el_protocolo=kind or 'el protocolo'))


@dataclass(frozen=True)
class AddressNotation:
    """How the address of a link is written in one cell of a table of variables.

    ``write(address, kind)`` gives the text and ``read(text, kind)`` the fields in ``keys`` it
    settles (``ValueError`` if it is malformed). The other fields go in a column each.
    """
    keys: frozenset
    write: Callable
    read: Callable

    @classmethod
    def of(cls, field):
        """The cell is the value of one field, as it is."""
        def read(text, kind):
            return {field.key: field.parse(text, kind)}
        return cls(frozenset({field.key}), lambda address, kind: str(address[field.key]), read)


@dataclass(frozen=True)
class Extent:
    """What a datum takes in the device: positions ``start`` to ``end`` (excluded) of ``area``.

    The unit (bits, bytes, registers) is up to the protocol. Two data of one connection overlap
    when their areas are equal and their positions intersect. ``text`` is for the user."""
    area: tuple
    start: int
    end: int
    text: str = dataclass_field(default="", compare=False)


@dataclass(frozen=True)
class ProtocolDefinition:
    label: str
    connection_fields: tuple[Field, ...]
    binding_fields: tuple[Field, ...]
    normalize: Callable
    check_binding: Callable
    describe: Callable
    version: int = 1
    # Optional, for tables of variables (variable_table); addresses arrive complete and valid.
    notation: AddressNotation | None = None
    # (address, kind) -> Extent, or None when the address is a name: finds overlaps.
    extent: Callable | None = None
    # (address, kind, position) -> the address moved to the first position, from ``position`` on,
    # where the datum may begin: numbers consecutive data according to their width.
    place: Callable | None = None
    # {field: {TEXT: {field: value}}}: other usual ways to write a choice, in capitals. One text
    # may settle several fields («CDAB»). They are also recognised as the type of a variable.
    synonyms: dict = dataclass_field(default_factory=dict)

    def fields_for(self, kind):
        return tuple(f for f in self.binding_fields if not f.kinds or kind in f.kinds)

    def supports_type(self, kind):
        return all(not f.choices or bool(f.options(kind)) for f in self.fields_for(kind))

    def validate_connection(self, config):
        for field in self.connection_fields:
            field.validate(config.get(field.key, field.default))

    def validate_binding(self, address, kind, writable):
        if not self.supports_type(kind):
            raise ValueError(tr("{label}: tipo SCADA no soportado: {kind}", label=self.label, kind=kind))
        address = self.normalize(address, kind)
        fields = self.fields_for(kind)
        if not isinstance(address, dict) or set(address) - {f.key for f in fields}:
            raise ValueError(tr("Campos de enlace desconocidos o incompatibles"))
        for field in fields:
            address.setdefault(field.key, field.usual(kind))
            field.validate(address.get(field.key, field.default), kind)
        self.check_binding(address, kind, writable)
        return address
