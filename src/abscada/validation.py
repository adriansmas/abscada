"""Names that work as files on Windows and Linux: the only rules, for the model, the dialogs,
the location of a project and the recording files. Each of them adds its own restrictions.

Also ``located``, which says in which document of the project a check failed."""
import re
from .i18n import tr


# Characters Windows does not admit in a file name.
INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_DEVICES = frozenset({"con", "prn", "aux", "nul", "conin$", "conout$",
                      *(f"{port}{digit}" for port in ("com", "lpt") for digit in "123456789¹²³")})


def is_reserved(name):
    """A Windows device, with any extension: «CON», «nul.txt», «com1.a.b»."""
    return name.split(".")[0].rstrip().casefold() in _DEVICES


def filename(name):
    if (not isinstance(name, str) or not name.strip() or name in {".", ".."} or INVALID.search(name)
            or name.endswith((" ", ".")) or is_reserved(name)):
        raise ValueError(tr('Nombre de archivo inválido o reservado: {name}', name=name))


def filenames(names):
    seen=set()
    for name in names:
        filename(name)
        if name.casefold() in seen:
            raise ValueError(tr('Nombres de archivo duplicados (mayúsculas/minúsculas): {name}', name=name))
        seen.add(name.casefold())


class RuleError(ValueError):
    """A rule that one property breaks: ``key`` says which, so that a form can point at it."""
    def __init__(self, message, key):
        super().__init__(message)
        self.key = key


class located:
    """``with located("variables.json") as place:`` around the checks of one document.

    An error leaves with ``exc.document`` set to that file and ``exc.item`` to what was being
    checked in it (an element, a variable, a connection; may be empty). ``exc.part`` says which row of
    which list inside of it, as ("curves", id), when there is one. Data with another shape (a missing
    key, a list where a text goes) gives the same kind of error, naming ``place.item``, instead of
    a KeyError or a TypeError that says nothing to whoever wrote the file."""
    def __init__(self, document):
        self.document, self.item, self.part = document, "", None

    def __enter__(self):
        return self

    def __exit__(self, kind, exc, traceback):
        if isinstance(exc, ValueError):
            if not hasattr(exc, "document"):
                exc.document, exc.item, exc.part = self.document, self.item, self.part
        elif isinstance(exc, (KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError)):
            reason = tr("falta o no existe «{key}»", key=exc.args[0]) if isinstance(exc, KeyError) and exc.args else \
                tr("dato de un tipo inesperado ({reason})", reason=exc)
            error = ValueError(f"{self.item}: {reason}" if self.item else reason)
            error.document, error.item, error.part = self.document, self.item, self.part
            raise error from exc
        return False
