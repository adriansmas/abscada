"""Links of a variable to a PLC. No GUI dependencies.

There is one way to write each case, so what the engineer reads in the file is what runs:

* a simple variable (bool, int, float, string) uses ``binding``: {connection, version, address};
* a structure or an array uses ``bindings``: {full name of the field: link};
* a variable or field without that key is local. An empty or incomplete link is an error, never
  a local variable.
"""
import difflib
from .structures import PRIMITIVES
from .i18n import tr

_KEYS = {"name", "type", "initial", "writable", "binding", "bindings", "overrides", "folder", "description"}


def links(variable):
    """{full name of the leaf: link}, for either kind of variable."""
    if variable["type"] in PRIMITIVES:
        return {variable["name"]: variable["binding"]} if "binding" in variable else {}
    return variable.get("bindings", {})


def put(variable, path, link):
    """Write the link of the variable or of one of its fields; None makes it local."""
    if path == variable["name"]:
        if link is None:
            variable.pop("binding", None)
        else:
            variable["binding"] = link
        return
    found = variable.setdefault("bindings", {})
    if link is None:
        found.pop(path, None)
    else:
        found[path] = link
    if not found:
        del variable["bindings"]


def check_link(name, link):
    """A link that says where it goes. Whether it exists there is up to the protocol."""
    if (not isinstance(link, dict) or not isinstance(link.get("connection"), str) or not link["connection"].strip()
            or link.get("address") is None):
        raise ValueError(tr("{name}: enlace vacío o incompleto. Indica «connection» y «address», o quita el enlace si la "
                            "variable es local", name=name))


def check(variable):
    """The links of one variable, on their own: before expanding it and without its connections."""
    name = variable["name"]
    # «bindng» or «Binding» would silently leave the variable local.
    for key in variable.keys() - _KEYS:
        if str(key).casefold() in ("connection", "address") or difflib.get_close_matches(str(key).casefold(), ("binding", "bindings"), 1, 0.8):
            raise ValueError(tr("{name}: propiedad desconocida «{key}». Un enlace se escribe en «binding» (variable simple) o "
                                "«bindings» (campos)", name=name, key=key))
    if variable["type"] in PRIMITIVES:
        if "bindings" in variable:
            raise ValueError(tr("{name}: una variable simple se enlaza con «binding»; «bindings» es para los campos de una "
                                "estructura o un array", name=name))
    elif "binding" in variable:
        raise ValueError(tr("{name}: una variable estructurada se enlaza campo a campo, no entera", name=name))
    if not isinstance(variable.get("bindings", {}), dict):
        raise ValueError(tr("{name}: «bindings» debe ser un objeto con un enlace por campo", name=name))
    for leaf, link in links(variable).items():
        check_link(leaf, link)


def check_address(name, protocol, link, kind, writable):
    """The address of a link for its protocol. An address that leaves out the text or the numbers
    that identify the data would otherwise take the example values of the form."""
    protocol.validate_binding(link["address"], kind, writable)
    given = protocol.normalize(link["address"], kind)
    needed = [field for field in protocol.fields_for(kind) if not field.choices and not field.optional]
    missing = needed if not given else [field for field in needed if isinstance(field.default, str) and field.key not in given]
    if missing:
        raise ValueError(tr("{name}: dirección incompleta, falta {fields}", name=name,
                            fields=", ".join(field.label for field in missing)))


def migrate(project):
    """Bring what older versions accepted to the rules above, only when it has one meaning."""
    for variable in project.variables:
        if variable.get("binding", 0) is None:
            del variable["binding"]                 # null: explicitly without a link
        if variable.get("bindings", 0) is None:
            del variable["bindings"]
        found = variable.get("bindings")
        if not isinstance(found, dict):
            continue
        for leaf in [leaf for leaf, link in found.items() if link is None]:
            del found[leaf]
        name = variable.get("name")
        if variable.get("type") not in PRIMITIVES or set(found) - {name}:
            continue
        # A simple variable linked under its own name in «bindings» worked that way.
        if found and variable.get("binding", found[name]) != found[name]:
            raise ValueError(tr("{name}: tiene dos enlaces distintos, en «binding» y en «bindings». Deja en «binding» el correcto "
                                "y borra «bindings»", name=name))
        if found:
            variable["binding"] = found[name]
        del variable["bindings"]
