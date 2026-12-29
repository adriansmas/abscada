"""Drawings that repeat their own parts are measured before Qt draws them."""
import base64
import json
import os
import time
from pathlib import Path

import pytest
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication
from abscada import graphics, image_limits
from abscada.faceplate_libraries import link, validate_package
from abscada.image_limits import ImageRefused, check_image, read_image
from test_operational_ui import operational_project, operational_studio

HEAD = '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 40 40">'
OUTLINE = "M0 0 L1 1 L2 2 L3 3 L4 4 L5 5 L6 6 L7 7 L8 8"


def svg(body):
    return f"{HEAD}{body}</svg>".encode()


def chain(levels, part, last):
    """Each level repeats the previous one: a few lines, an exponential number of elements."""
    return svg("<defs>" + "".join(part(level) for level in range(levels)) + "</defs>" + last)


def repeated(attribute):
    def part(level, tag):
        previous = f'{attribute}="url(#g{level - 1})"' if level else ""
        return f'<{tag} id="g{level}" width="9" height="9">' + f'<rect width="9" height="9" {previous}/>' * 10 + f"</{tag}>"
    return part


BOMBS = {
    "use": chain(8, lambda n: f'<g id="g{n}">' + (f'<use xlink:href="#g{n - 1}"/>' * 10 if n else "<rect/>") + "</g>", '<use href="#g7"/>'),
    "pattern": chain(7, lambda n: repeated("fill")(n, "pattern"), '<rect fill="url(#g6)" width="40" height="40"/>'),
    "mask": chain(7, lambda n: repeated("mask")(n, "mask"), '<rect style="fill:red; mask : url( \'#g6\' )" width="40" height="40"/>'),
    "marker": chain(9, lambda n: f'<marker id="g{n}"><path d="{OUTLINE}" ' + (f'marker-mid="url(#g{n - 1})"' if n else "") + "/></marker>",
                    f'<path d="{OUTLINE}" marker-mid="url(#g8)"/>'),
    "sheet": svg("<style>/* x */ " + "".join(f"g .c{n}, .d{n} {{ fill: url(#g{n - 1}) }}" for n in range(1, 7)) + "</style><defs>" + "".join(
        f'<pattern id="g{n}">' + f'<rect class="otra c{n}" width="9" height="9"/>' * 10 + "</pattern>" for n in range(7))
        + '</defs><rect fill="url(#g6)"/>'),
    "flat": svg("<rect/>" * (image_limits.MAX_ELEMENTS + 1)),
    "filters": svg('<filter id="f"/>' + '<rect filter="url(#f)"/>' * 100),
    "outline": svg(f'<path id="a" d="M0 0{" L1 1" * 40_000}"/>' + '<use href="#a"/>' * 10),
}


@pytest.mark.parametrize("name", BOMBS)
def test_a_drawing_that_multiplies_itself_is_refused_quickly(name):
    start = time.monotonic()
    with pytest.raises(ImageRefused, match="bomba.svg es demasiado compleja"):
        check_image("bomba.svg", BOMBS[name])
    assert time.monotonic() - start < 2


@pytest.mark.parametrize("content, reason", [
    (svg('<g id="a"><use href="#b"/></g><g id="b"><use href="#a"/></g>'), "sin fin"),
    (svg("<g>" * 200 + "</g>" * 200), "anida más de"),
    (svg("".join(f'<g id="g{n}"><use href="#g{n - 1}"/></g>' for n in range(120))), "anida más de"),
    (b"<svg><g></svg>", "no es un SVG válido"),
    (b"", "no es un SVG válido"),
    (b"\x1f\x8b\x08\0", "comprimido"),
    (svg('<image xlink:href="\\\\equipo\\carpeta\\x.png"/>'), "otro equipo"),
    (svg('<image href=" //equipo/carpeta/x.png"/>'), "otro equipo"),
    (b" " * (image_limits.MAX_BYTES + 1), "demasiado grande"),
])
def test_the_reason_is_told(content, reason):
    with pytest.raises(ImageRefused, match=reason):
        check_image("x.svg", content)


def test_entities_do_not_multiply_the_text():
    entities = "".join(f'<!ENTITY a{n} "{f"&a{n - 1};" * 10}">' for n in range(1, 10))
    start = time.monotonic()
    try:
        check_image("x.svg", f'<!DOCTYPE svg [<!ENTITY a0 "lol">{entities}]>{HEAD}<text>&a9;</text></svg>'.encode())
    except ImageRefused:
        pass            # the XML reader stops it, or the text goes by without being kept
    assert time.monotonic() - start < 20


@pytest.mark.parametrize("name, content", [("x.png", BOMBS["use"]), ("x.jpg", b"\xef\xbb\xbf \n" + BOMBS["use"]),
                                           ("x.bmp", BOMBS["use"].decode().encode("utf-16"))])
def test_the_extension_does_not_hide_a_drawing(name, content):
    with pytest.raises(ImageRefused):
        check_image(name, content)


def test_ordinary_images_are_accepted():
    root = Path(__file__).resolve().parents[1]
    images = [*root.glob("src/abscada/standard_library/**/*.svg"), *root.glob("examples/**/*.svg")]
    assert len(images) > 50
    for path in images:
        read_image(path)
    check_image("x.svg", b'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY ns "http://x">]><svg xmlns:a="&ns;"><rect/></svg>')
    check_image("x.svg", svg('<image href="foto.png"/><image href="data:image/png;base64,AAAA"/><use href="#nadie"/>'))
    check_image("x.svg", svg('<g id="a">' + "<path/>" * 100 + "</g>" + '<use href="#a"/>' * 100))
    check_image("foto.jpg", b"\xff\xd8\xff")


def test_the_screen_shows_why_and_does_not_stop(operational_studio, monkeypatch):
    studio = operational_studio
    assets = studio.project.root / "assets"
    assets.mkdir(exist_ok=True)
    (assets / "bomba.svg").write_bytes(BOMBS["use"])
    (assets / "bomba.png").write_bytes(BOMBS["use"])
    drawn = []

    class Painter(QPainter):
        def drawText(self, *args):
            drawn.append(args[-1])
            super().drawText(*args)
    for name in ("bomba.svg", "bomba.png"):
        picture = QImage(300, 200, QImage.Format.Format_ARGB32)
        picture.fill(QColor("white"))
        painter = Painter(picture)
        start = time.monotonic()
        graphics.draw_element(painter, dict(id="i", kind="image", x=0, y=0, w=300, h=200, source=f"assets/{name}"), studio)
        painter.end()
        assert time.monotonic() - start < 2 and f"{name} es demasiado compleja" in drawn[-1]
    assert QApplication.instance() is not None


def test_a_library_with_such_an_image_is_not_linked(tmp_path, operational_project):
    package = dict(schema_version=1, name="B", version="1", faceplates={
        "Pieza": dict(width=40, height=40, parameters={}, elements=[
            dict(id="i", kind="image", x=0, y=0, w=40, h=40, source="assets/bomba.svg")])},
        assets={"assets/bomba.svg": base64.b64encode(BOMBS["use"]).decode()})
    validate_package(package)       # a project that already has it still opens
    path = tmp_path / "b.abscada-library.json"
    path.write_text(json.dumps(package), encoding="utf-8")
    with pytest.raises(ValueError, match="demasiado compleja"):
        link(operational_project, path, "b")


def test_choosing_such_an_image_explains_it_and_copies_nothing(operational_studio, tmp_path, monkeypatch):
    from abscada import element_commands
    studio, errors = operational_studio, []
    (tmp_path / "bomba.svg").write_bytes(BOMBS["use"])
    monkeypatch.setattr(studio, "error", lambda exc: errors.append(str(exc)))
    monkeypatch.setattr(element_commands.QFileDialog, "getOpenFileName", lambda *args: (str(tmp_path / "bomba.svg"), ""))

    class Item:
        element = dict(id="i", kind="image")
    monkeypatch.setattr(studio.scene, "selectedItems", lambda: [Item])
    element_commands.choose_image(studio.inspector.element)
    assert len(errors) == 1 and "demasiado compleja" in errors[0] and "source" not in Item.element
    assert not (studio.project.root / "assets" / "bomba.svg").exists() and os.path.exists(tmp_path / "bomba.svg")
