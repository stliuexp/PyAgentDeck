"""Editing of JSONC files that leaves everything but the changed entries as it is.

JSONC is JSON with comments and trailing commas, the format of OpenCode's opencode.jsonc.  Doc
parses the text, replaces or removes only the span of the entry that changes, then checks that
the result still parses to what was intended.
"""
import copy
import json

from i18n import tr


class ConfigError(Exception):
    """Something in the form or in the file that the user has to fix."""


class JsoncError(ConfigError):
    """The file is not JSONC this app can read."""


# ---------------------------------------------------------------- JSONC text handling

def jsonc_to_json(text):
    """The text without // and /* */ comments and without trailing commas, for json.loads."""
    out = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif c == ",":
            k = i + 1
            while True:
                while k < n and text[k] in " \t\r\n":
                    k += 1
                if text.startswith("//", k):
                    k = text.find("\n", k)
                    k = n if k < 0 else k
                elif text.startswith("/*", k):
                    k = text.find("*/", k + 2)
                    k = n if k < 0 else k + 2
                else:
                    break
            if k < n and text[k] in "}]":
                i += 1  # trailing comma
            else:
                out.append(c)
                i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


class _Parser:
    """Recursive descent over JSONC text.  Every node is a dict holding the Python value in
    "value", its [start, end) offsets in "span" and, for objects, the members in "members"
    (key -> {start, value, comma_end}) with their order kept in "order"."""

    def __init__(self, text):
        self.t, self.n, self.i = text, len(text), 0

    def skip(self):
        t, n = self.t, self.n
        while self.i < n:
            c = t[self.i]
            if c in " \t\r\n":
                self.i += 1
            elif t.startswith("//", self.i):
                j = t.find("\n", self.i)
                self.i = n if j < 0 else j
            elif t.startswith("/*", self.i):
                j = t.find("*/", self.i + 2)
                self.i = n if j < 0 else j + 2
            else:
                return

    def parse(self):
        node = self.value()
        self.skip()
        if self.i != self.n:
            raise JsoncError(tr("Unexpected content in the file at offset %d") % self.i)
        return node

    def string(self):
        start = self.i
        self.i += 1
        while self.i < self.n and self.t[self.i] != '"':
            self.i += 2 if self.t[self.i] == "\\" else 1
        if self.i >= self.n:
            raise JsoncError(tr("String starting at offset %d is not closed") % start)
        self.i += 1
        return json.loads(self.t[start:self.i])

    def value(self):
        self.skip()
        if self.i >= self.n:
            raise JsoncError(tr("The file ended unexpectedly"))
        start, c = self.i, self.t[self.i]
        if c == "{":
            return self.object()
        if c == "[":
            return self.array()
        if c == '"':
            s = self.string()
            return {"value": s, "span": [start, self.i]}
        end = self.i
        while end < self.n and self.t[end] not in ",]} \t\r\n/":
            end += 1
        try:
            py = json.loads(self.t[start:end])
        except ValueError as err:
            raise JsoncError(tr("Could not parse at offset %d: %s") % (start, err))
        self.i = end
        return {"value": py, "span": [start, end]}

    def array(self):
        start = self.i
        self.i += 1
        items = []
        while True:
            self.skip()
            if self.i >= self.n:
                raise JsoncError(tr("Array starting at offset %d is not closed") % start)
            if self.t[self.i] == "]":
                self.i += 1
                return {"value": items, "span": [start, self.i]}
            items.append(self.value()["value"])
            self.skip()
            if self.i < self.n and self.t[self.i] == ",":
                self.i += 1

    def object(self):
        start = self.i
        self.i += 1
        members, order = {}, []
        while True:
            self.skip()
            if self.i >= self.n:
                raise JsoncError(tr("Object starting at offset %d is not closed") % start)
            if self.t[self.i] == "}":
                self.i += 1
                return {"value": {k: members[k]["value"]["value"] for k in order},
                        "span": [start, self.i], "members": members, "order": order}
            first = self.i
            key = self.string()
            self.skip()
            if self.i >= self.n or self.t[self.i] != ":":
                raise JsoncError(tr("Missing colon at offset %d after key %r") % (first, key))
            self.i += 1
            value = self.value()
            self.skip()
            comma_end = None
            if self.i < self.n and self.t[self.i] == ",":
                self.i += 1
                comma_end = self.i
            members[key] = {"start": first, "value": value, "comma_end": comma_end}
            order.append(key)


class Doc:
    """A JSONC document whose single entries can be changed while the rest of the text stays."""

    def __init__(self, text):
        if not jsonc_to_json(text).strip():
            text = text.rstrip() + ("\n" if text.strip() else "") + "{}"  # keeps comments that are already there
        self.text = text
        self.nl = "\r\n" if "\r\n" in text else "\n"

    @classmethod
    def load(cls, path):
        """Reads path.  A missing file is an empty document."""
        try:
            with open(path, encoding="utf-8-sig") as fh:
                text = fh.read()
        except FileNotFoundError:
            text = ""
        doc = cls(text)
        if not isinstance(doc.plain(), dict):
            raise JsoncError(tr("The top-level value must be an object, e.g. { ... }"))
        return doc

    def plain(self):
        return _Parser(self.text).parse()["value"]

    def get(self, path):
        node = self.plain()
        for key in path:
            if not isinstance(node, dict) or key not in node:
                return None
            node = node[key]
        return node

    def set(self, path, value):
        """Sets path (a tuple of keys) to value, creating the objects along the way."""
        before = copy.deepcopy(self.plain())
        text = self.text
        for depth in range(1, len(path)):
            parent = self._walk(text, path[:depth - 1])
            if parent is None:
                raise JsoncError(tr("Cannot write under %s") % (".".join(path[:depth - 1]) or tr("the top level")))
            key = path[depth - 1]
            member = parent["members"].get(key)
            if member is None:
                text = self._insert(text, parent, key, {})
            elif "members" not in member["value"]:
                text = self._replace(text, parent, key, {})
        parent = self._walk(text, path[:-1])
        if parent is None:
            raise JsoncError(tr("Cannot write under %s") % (".".join(path[:-1]) or tr("the top level")))
        if path[-1] in parent["members"]:
            text = self._replace(text, parent, path[-1], value)
        else:
            text = self._insert(text, parent, path[-1], value)
        expected = copy.deepcopy(before)
        node = expected
        for key in path[:-1]:
            if not isinstance(node.get(key), dict):
                node[key] = {}  # the same thing the text edit does to a value that is in the way
            node = node[key]
        node[path[-1]] = value
        self._commit(text, expected)

    def delete(self, path):
        """Removes the member at path.  Returns False when there is none."""
        before = copy.deepcopy(self.plain())
        parent = self._walk(self.text, path[:-1])
        if parent is None or path[-1] not in parent["members"]:
            return False
        text = self._remove(self.text, parent, path[-1])
        expected = copy.deepcopy(before)
        node = expected
        for key in path[:-1]:
            node = node.get(key) if isinstance(node, dict) else None
        if isinstance(node, dict):
            node.pop(path[-1], None)
        self._commit(text, expected)
        return True

    def _commit(self, text, expected):
        try:
            ok = json.loads(jsonc_to_json(text)) == expected
        except ValueError:
            ok = False
        if not ok:
            # the in-place edit went wrong somewhere: fall back to rewriting the whole file
            text = json.dumps(expected, indent=2, ensure_ascii=False)
        if not text.endswith("\n"):
            text += self.nl
        self.text = text

    @staticmethod
    def _walk(text, keys):
        node = _Parser(text).parse()
        for key in keys:
            if "members" not in node or key not in node["members"]:
                return None
            node = node["members"][key]["value"]
        return node

    @staticmethod
    def _line_indent(text, pos):
        """The whitespace that starts the line holding pos."""
        line = text[text.rfind("\n", 0, pos) + 1:]
        return line[:len(line) - len(line.lstrip())]

    def _indent(self, text, node, member=None):
        """Indentation for a member of node: that of the last member, or one step past the brace."""
        if member is None and node["order"]:
            member = node["members"][node["order"][-1]]
        if member is not None:
            before = text[text.rfind("\n", 0, member["start"]) + 1:member["start"]]
            if not before.strip():  # the member starts its own line
                return before
        return self._line_indent(text, node["span"][0]) + "  "  # a one-line object, or an empty one

    def _pretty(self, value, indent):
        lines = json.dumps(value, indent=2, ensure_ascii=False).split("\n")
        return self.nl.join([lines[0]] + [indent + line for line in lines[1:]])

    def _insert(self, text, parent, key, value):
        member = "%s: %s" % (json.dumps(key, ensure_ascii=False),
                             self._pretty(value, self._indent(text, parent)))
        if parent["order"]:
            last = parent["members"][parent["order"][-1]]
            if last["comma_end"] is not None:
                return text[:last["comma_end"]] + self.nl + self._indent(text, parent) + member + text[last["comma_end"]:]
            end = last["value"]["span"][1]
            return text[:end] + "," + self.nl + self._indent(text, parent) + member + text[end:]
        # an empty object: put the member on its own line and move the brace to the next one
        close = parent["span"][1] - 1
        own = self._line_indent(text, parent["span"][0])
        return text[:close] + self.nl + self._indent(text, parent) + member + self.nl + own + text[close:]

    def _replace(self, text, parent, key, value):
        start, end = parent["members"][key]["value"]["span"]
        return text[:start] + self._pretty(value, self._indent(text, parent, parent["members"][key])) + text[end:]

    def _remove(self, text, parent, key):
        members, order = parent["members"], parent["order"]
        member = members[key]
        index = len(order) - 1 - order[::-1].index(key)
        prev = members[order[index - 1]] if index > 0 else None
        if member["comma_end"] is None and prev is not None and prev["comma_end"] is not None:
            # take the member together with the comma in front of it
            start, end = prev["value"]["span"][1], member["value"]["span"][1]
        else:
            start = member["start"]
            end = member["comma_end"] if member["comma_end"] is not None else member["value"]["span"][1]
            line_start = text.rfind("\n", 0, start) + 1
            stop = text.find("\n", end)
            line_end = len(text) if stop < 0 else stop + 1
            if not text[line_start:start].strip() and not text[end:line_end].strip():
                # the member was alone on its line: its indentation and line break go with it
                start, end = line_start, line_end
            elif text[end:end + 1] == " " and text[start - 1:start] == " ":
                end += 1  # members on one line are separated by one space, not two
        return text[:start] + text[end:]
