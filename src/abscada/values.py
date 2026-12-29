"""The one way in for the value of a variable: connectors, scripts, HMI, OPC UA and projects.

Whatever ``coerce`` returns can be compared, archived, published and sent to a script without
anything failing further on. What does not fit is refused here, for that variable alone.
"""
import math
from decimal import Decimal, InvalidOperation
from .i18n import tr

# From the lowest signed to the highest unsigned 64 bits: LINT and ULINT, the widest integers of a
# PLC, fit whole.
INT_MIN, INT_MAX = -2 ** 63, 2 ** 64 - 1
# Characters of a text value. The longest frame that a serial connection delivers fits.
TEXT_MAX = 65_536


def coerce(value, kind):
    """``value`` as a ``bool``, ``int``, ``float`` or ``string`` variable holds it, or ValueError."""
    if kind == "bool":
        if isinstance(value, bool):
            return value
        if value in (0, 1, "true", "false", "True", "False"):
            return value in (1, "true", "True")
        raise ValueError(tr("Se esperaba un booleano"))
    if kind == "int":
        if type(value) is not int:     # the usual reading is; a bool is not an int here
            value = _integer(value)
        if not INT_MIN <= value <= INT_MAX:
            raise ValueError(tr("Entero fuera de rango (64 bits)"))
        return value
    if kind == "float":
        try:
            result = float(value)
        except (ValueError, TypeError, OverflowError):
            raise ValueError(tr("Se esperaba un número real")) from None
        if not math.isfinite(result):
            raise ValueError(tr("Valor numérico no finito"))
        return result
    if kind == "string":
        if not isinstance(value, str):
            raise ValueError(tr("Se esperaba un texto"))
        if len(value) > TEXT_MAX:
            raise ValueError(tr("Texto demasiado largo: {length} caracteres; el máximo es {limit}", length=len(value), limit=TEXT_MAX))
        if not encodable(value):
            raise ValueError(tr("El texto contiene caracteres que no son Unicode válido"))
        return value
    raise ValueError(tr("Tipo desconocido: {kind}", kind=kind))


def _integer(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(tr("Se esperaba un entero")) from None
    if isinstance(value, bool) or not number.is_finite():
        raise ValueError(tr("Se esperaba un entero"))
    # Before turning it into an integer: 1e30000000 would take thirty million digits.
    if number and number.adjusted() > 20:
        raise ValueError(tr("Entero fuera de rango (64 bits)"))
    if number != number.to_integral_value():
        raise ValueError(tr("Se esperaba un entero"))
    return int(number) if number else 0


def encodable(text):
    """Whether it can be written as UTF-8: not with half of a surrogate pair."""
    if text.isascii():
        return True
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def clean_text(text, limit):
    """Any object as a text that can always be stored, for notes and messages: at most ``limit``
    characters, saying how many are missing, and without NUL or halves of surrogate pairs."""
    text = str(text)
    if len(text) > limit:
        mark = f"… [+{len(text) - limit}]"
        text = text[:limit - len(mark)] + mark
    return text.encode("utf-8", "replace").decode().replace("\0", "\N{REPLACEMENT CHARACTER}")
