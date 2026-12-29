"""Images that are not worth drawing: they would stop the program. No GUI dependencies.

A drawing of two kilobytes can ask for millions of elements, because a group may be repeated by
another one that is repeated in turn (``<use>``, and in the same way patterns, masks and markers).
Qt draws them all, in the thread of the interface and at every repaint, so the cost of an image is
known here, by adding up what each part repeats, before Qt sees it.
"""
import codecs
import re
from pathlib import Path
from xml.parsers import expat
from .i18n import tr

MAX_BYTES = 20_000_000
MAX_ELEMENTS = 20_000       # once everything that is repeated has been counted each time
MAX_OUTLINE = 1_000_000     # characters of the outlines, also counted each time
MAX_DEPTH = 100
# What an element costs because of its effects, in plain elements (measured with Qt 6.11).
_EFFECTS = {"mask": 50, "filter": 500}

_URL = re.compile(r"""url\(\s*['"]?\s*#([^'")]+?)\s*['"]?\s*\)""")
_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_SIMPLE = re.compile(r"[.#]?[\w-]+|\*")
_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_BOMS = (codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)


class ImageRefused(ValueError):
    pass


def read_image(path):
    """The content of an image of a project or a library, if it can be drawn. Raises ImageRefused."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    with open(path, "rb") as stream:
        content = stream.read(MAX_BYTES + 1)
    check_image(path.name, content)
    return content


def check_image(name, content):
    """Raise ImageRefused, with the reason for the user, if that content should not be drawn."""
    if len(content) > MAX_BYTES:
        raise ImageRefused(tr("La imagen {name} es demasiado grande: el máximo es {limit} MB", name=name, limit=MAX_BYTES // 1_000_000))
    if content.startswith(b"\x1f\x8b"):
        raise ImageRefused(tr("La imagen {name} es un SVG comprimido: guárdala como SVG normal", name=name))
    # By its content too: Qt draws an SVG whatever the extension of the file.
    if name.lower().endswith(".svg") or _looks_like_xml(content):
        _check_svg(name, content)


def _looks_like_xml(content):
    start = content[:200]
    for mark in _BOMS:
        start = start.removeprefix(mark)
    return start.replace(b"\0", b"").lstrip().startswith(b"<")


class _Element:
    __slots__ = ("parts", "references", "elements", "outline", "tag", "classes", "identifier", "vertices")

    def __init__(self, tag, attributes):
        self.tag, self.identifier = tag, attributes.get("id")
        self.classes = attributes.get("class", "").split()
        self.parts, self.references, self.elements = [], [], 1
        shape = attributes.get("d") or attributes.get("points") or ""
        self.outline = len(shape)
        self.vertices = 2
        if any(key.startswith("marker") for key in attributes) or "marker" in attributes.get("style", ""):
            self.vertices += len(_NUMBER.findall(shape)) // 2

    def refer(self, prop, target):
        self.elements += _EFFECTS.get(prop, 0)
        self.references.append((target, self.vertices if prop.startswith("marker") else 1))

    def style(self, declarations):
        for declaration in declarations.split(";"):
            prop, _, value = declaration.partition(":")
            for target in _URL.findall(value):
                self.refer(prop.strip().lower(), target)


def _check_svg(name, content):
    too_much = ImageRefused(tr("La imagen {name} es demasiado compleja para dibujarla en pantalla: contando lo que repite, supera {elements} "
                               "elementos o {outline} caracteres de trazado. Simplifícala o conviértela en PNG",
                               name=name, elements=MAX_ELEMENTS, outline=MAX_OUTLINE))
    too_deep = ImageRefused(tr("La imagen {name} anida más de {limit} grupos: simplifícala o conviértela en PNG", name=name, limit=MAX_DEPTH))
    found, open_elements, sheets = [], [], []

    def start(tag, attributes):
        tag = tag.rpartition(":")[2]
        element = _Element(tag, attributes)
        if len(found) >= MAX_ELEMENTS:
            raise too_much
        if len(open_elements) >= MAX_DEPTH:
            raise too_deep
        if open_elements:
            open_elements[-1].parts.append(element)
        open_elements.append(element)
        found.append(element)
        for key, value in attributes.items():
            if key in ("href", "xlink:href"):
                link = value.strip()
                if link.startswith("#"):
                    element.refer("href", link[1:])
                elif link.replace("\\", "/").startswith("//"):
                    raise ImageRefused(tr("La imagen {name} enlaza un archivo de otro equipo: incrústalo en ella", name=name))
            elif key == "style":
                element.style(value)
            elif "url(" in value:
                element.style(f"{key}:{value}")

    def text(data):
        if open_elements and open_elements[-1].tag == "style":
            sheets.append(data)

    parser = expat.ParserCreate()
    parser.StartElementHandler, parser.CharacterDataHandler = start, text
    parser.EndElementHandler = lambda tag: open_elements.pop()
    try:
        parser.Parse(content, True)
    except (expat.ExpatError, LookupError, UnicodeError) as exc:
        raise ImageRefused(tr("La imagen {name} no es un SVG válido: {reason}", name=name, reason=exc)) from None
    _apply_sheets("".join(sheets), found)
    targets = {}
    for element in found:
        if element.identifier:
            targets.setdefault(element.identifier, []).append(element)
    elements, outline, depth = _expanded(found[0], targets, name)
    if elements > MAX_ELEMENTS or outline > MAX_OUTLINE:
        raise too_much
    if depth > MAX_DEPTH:
        raise too_deep


def _apply_sheets(sheet, found):
    rules = {}
    for selectors, declarations in _RULE.findall(re.sub(r"/\*.*?\*/", "", sheet, flags=re.S)) if "url(" in sheet else ():
        if "url(" in declarations:
            for selector in selectors.split(","):
                # The last part is the element itself; what it has to be inside of is not looked at.
                for simple in _SIMPLE.findall(selector.split()[-1] if selector.split() else ""):
                    rules.setdefault(simple, []).append(declarations)
    if rules:
        for element in found:
            for simple in ("*", element.tag, f"#{element.identifier}", *(f".{name}" for name in element.classes)):
                for declarations in rules.get(simple, ()):
                    element.style(declarations)


def _expanded(root, targets, name):
    """(elements, characters of outline, depth) of the drawing, each part counted as often as it is
    drawn. Each element is added up once, after everything it contains or repeats."""
    totals, pending = {}, [(root, False)]
    running = set()
    while pending:
        element, ready = pending.pop()
        key = id(element)
        if key in totals:
            continue
        inside = [(part, 1) for part in element.parts]
        inside += [(part, times) for target, times in element.references for part in targets.get(target, ())]
        if not ready:
            if key in running:
                raise ImageRefused(tr("La imagen {name} se repite a sí misma sin fin", name=name))
            running.add(key)
            pending.append((element, True))
            pending.extend((part, False) for part, _ in inside)
            continue
        running.discard(key)
        amounts = [(totals[id(part)], times) for part, times in inside]
        # Past the limit the exact number does not matter, and it could have thousands of digits.
        totals[key] = (min(element.elements + sum(total[0] * times for total, times in amounts), MAX_ELEMENTS + 1),
                       min(element.outline + sum(total[1] * times for total, times in amounts), MAX_OUTLINE + 1),
                       1 + max((total[2] for total, _ in amounts), default=0))
    return totals[id(root)]
