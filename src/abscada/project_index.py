"""What Studio asks about the variables all the time, worked out once per change. No Qt.

The expansion of structures into tags, the kind of each variable, its recording file and the
text the filter looks at are derived from the project. They are computed when first asked for
and belong to one state of the undo history: Studio invalidates them whenever a step that
touches ``SOURCES`` is recorded, refused, undone or redone, and a change to anything else leaves
them valid. Read the results, do not change them.
"""
from . import recording
from .checked_variables import CheckedVariables
from .structures import PRIMITIVES, composite_paths, split_kind, root as root_of

# Collections of the project that the index is derived from.
SOURCES = {"variables", "types", "connections", "historian"}


class ProjectIndex:
    def __init__(self, project):
        self.project = project
        self.checked = CheckedVariables()      # kept through the changes: it depends on the content only
        self.invalidate()

    def invalidate(self, fields=SOURCES):
        if SOURCES & set(fields):
            self._values, self._expanded = {}, {}
            self._state = self._identity()

    def _identity(self):
        project = self.project
        return (id(project.variables), len(project.variables), id(project.types), len(project.types),
                id(project.historian), len(project.connections))

    def _once(self, key, build):
        if self._state != self._identity():
            self.invalidate()
        if key not in self._values:
            self._values[key] = build()
        return self._values[key]

    def tags(self):
        """Every leaf by its path (see Project.tags)."""
        return self._once("tags", lambda: self.checked.tags(self.project))

    def kinds(self):
        """Declared kind of each variable, by name."""
        return self._once("kinds", lambda: {v["name"]: v["type"] for v in self.project.variables})

    def variables(self):
        """Position in the project of each variable, by name."""
        return self._once("positions", lambda: {v["name"]: i for i, v in enumerate(self.project.variables)})

    def recordings(self):
        """Identifier of the recording file of each recorded tag."""
        return self._once("recordings", lambda: recording.assignments(self.project))

    def composites(self):
        """Kind of every structure, array or part of one that a variable has."""
        return self._once("composites", lambda: composite_paths(self.project.types, self.project.variables))

    def tag(self, path):
        """One leaf, expanding only its own variable; None if there is no such leaf."""
        positions = self.variables()
        if "tags" in self._values:
            return self._values["tags"].get(path)
        name = root_of(path)
        if name not in positions:
            return None
        if name not in self._expanded:
            self._expanded[name] = self.project.tags_of(self.project.variables[positions[name]])
        return self._expanded[name].get(path)

    def leaf_count(self, kind):
        """How many leaves a variable of this kind has."""
        counts = self._once("counts", dict)
        if kind not in counts:
            base, length = split_kind(kind)
            if kind in PRIMITIVES:
                counts[kind] = 1
            elif length is not None:
                counts[kind] = length * self.leaf_count(base)
            else:
                counts[kind] = sum(self.leaf_count(sub) for sub in self.project.types[kind].values())
        return counts[kind]

    def search_texts(self):
        """(variable, leaf, text the filter looks at) of every leaf, in the order of the project."""
        def build():
            kinds, result = self.kinds(), []
            for path, tag in self.tags().items():
                name, binding = root_of(path), tag.get("binding", {})
                result.append((name, path, f"{path} {kinds[name]} {tag['type']} {tag['initial']} "
                                           f"{binding.get('connection', '')} {binding.get('address', '')}".casefold()))
            return result
        return self._once("texts", build)

    def matching(self, query):
        """Leaves that contain ``query``, by variable; variables without any are absent."""
        query, result = query.casefold(), {}
        for name, path, text in self.search_texts():
            if query in text:
                result.setdefault(name, []).append(path)
        return result
