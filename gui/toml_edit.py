"""Editing of TOML files that leaves everything but the changed entries as it is.

TOML is the format of Codex's config files.  TomlDoc works like jsonc.Doc: parse the text,
replace or remove only the span of the entry that changes, then check with tomllib that the
result still parses to what was intended.
"""
import copy
import json
import re

from i18n import tr

try:
    import tomllib
except ImportError:  # pragma: no cover - Python before 3.11 has no tomllib
    tomllib = None

from jsonc import ConfigError


class TomlError(ConfigError):
    """The file is not TOML this app can read, or the change could not be made in place."""


_HEADER = re.compile(r"^\s*\[\[?(.*?)\]\]?\s*(?:#.*)?$")
_KEY = re.compile(r"""^\s*([A-Za-z0-9_-]+|"(?:[^"\\]|\\.)*"|'[^']*')\s*=""")


def toml_value(value):
    """value as it is written in a TOML file."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)  # a JSON string is a valid basic string
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    return str(value)


def _bare(key):
    """A key without the quotes a quoted key is written with."""
    return json.loads(key) if key.startswith('"') else key.strip("'")


def _scan_value(text):
    """After walking a TOML value: bracket depth, whether a string is still open, and where a
    comment starts (outside strings and brackets), or -1."""
    depth, comment = 0, -1
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if text.startswith('"""', i) or text.startswith("'''", i):
            j = text.find(text[i:i + 3], i + 3)
            if j < 0:
                return depth, True, comment
            i = j + 3
        elif c in "\"'":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if c == '"' and text[j] == "\\" else 1
            if j >= n:
                return depth, True, comment
            i = j + 1
        elif c == "#" and depth == 0:
            if comment < 0:
                comment = i
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif c in "[{":
            depth += 1
            i += 1
        elif c in "]}":
            depth -= 1
            i += 1
        else:
            i += 1
    return depth, False, comment


def _scan(text):
    """The header lines and key entries of a TOML text with their [start, end) offsets."""
    records = []
    section = ""
    pos = 0
    lines = text.splitlines(keepends=True)
    i = 0
    while i < len(lines):
        line = lines[i]
        header = _HEADER.match(line)
        if header:
            section = ".".join(part.strip() for part in header.group(1).split("."))
            records.append({"kind": "table", "name": section, "start": pos, "end": pos + len(line)})
            pos += len(line)
        else:
            key = _KEY.match(line)
            if key:
                start, end = pos, pos + len(line)
                chunk = line
                depth, open_string, _ = _scan_value(chunk[key.end():])
                while (depth or open_string) and i + 1 < len(lines):  # the value goes on in the next lines
                    i += 1
                    chunk += lines[i]
                    end += len(lines[i])
                    depth, open_string, _ = _scan_value(chunk[key.end():])
                records.append({"kind": "key", "section": section, "key": _bare(key.group(1)),
                                "start": start, "end": end})
                pos = end
            else:
                pos += len(line)
        i += 1
    return records


def _find(records, kind, **wanted):
    for record in records:
        if record["kind"] == kind and all(record.get(k) == v for k, v in wanted.items()):
            return record
    return None


class TomlDoc:
    """A TOML document whose top-level keys and tables can be changed while the rest of the text stays."""

    def __init__(self, text):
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
        doc.plain()  # an unreadable file is reported here, before anything is changed
        return doc

    def plain(self):
        if tomllib is None:
            raise TomlError(tr("Reading/writing TOML files requires Python 3.11 or newer"))
        try:
            return tomllib.loads(self.text)
        except tomllib.TOMLDecodeError as err:
            raise TomlError(tr("File is not valid TOML: %s") % err)

    def get(self, path):
        node = self.plain()
        for key in path:
            if not isinstance(node, dict) or key not in node:
                return None
            node = node[key]
        return node

    def set_key(self, key, value):
        """Sets a key in the top-level table."""
        expected = dict(self.plain())
        records = _scan(self.text)
        entry = _find(records, "key", section="", key=key)
        if entry:
            old = self.text[entry["start"]:entry["end"]]
            text = self.text[:entry["start"]] + self._key_line(key, value, old) + self.text[entry["end"]:]
        else:
            tops = [r for r in records if r["kind"] == "key" and r["section"] == ""]
            if tops:  # behind the last top-level key
                at = tops[-1]["end"]
                text = self.text[:at] + self._key_line(key, value, None) + self.text[at:]
            else:     # top-level keys have to come before the first table
                at = next((r["start"] for r in records if r["kind"] == "table"), len(self.text))
                head = self.text[:at]
                if head and not head.endswith("\n"):
                    head += self.nl
                gap = self.nl if _HEADER.match(self.text[at:]) else ""  # a blank line before the table
                text = head + self._key_line(key, value, None) + gap + self.text[at:]
        expected[key] = value
        self._commit(text, expected)

    def delete_key(self, key):
        """Removes a key from the top-level table.  Returns False when there is none."""
        expected = dict(self.plain())
        entry = _find(_scan(self.text), "key", section="", key=key)
        if entry is None:
            return False
        del expected[key]
        self._commit(self.text[:entry["start"]] + self.text[entry["end"]:], expected)
        return True

    def delete_table_key(self, name, key):
        """Removes a key from the table called name.  Returns False when there is none."""
        expected = copy.deepcopy(self.plain())
        node = expected
        for part in name.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        if not isinstance(node, dict) or key not in node:
            return False
        records = _scan(self.text)
        header = _find(records, "table", name=name)
        if header is None:
            return False
        end = self._table_end(records, header)
        entry = _find(records, "key", section=name, key=key)
        if entry is None or not header["end"] <= entry["start"] < end:
            return False
        del node[key]
        self._commit(self.text[:entry["start"]] + self.text[entry["end"]:], expected)
        return True

    def set_table(self, name, mapping):
        """Sets the keys of mapping in the table called name; the other keys of the table stay."""
        expected = copy.deepcopy(self.plain())
        node = expected
        for part in name.split("."):
            node = node.setdefault(part, {})
        node.update(mapping)
        records = _scan(self.text)
        header = _find(records, "table", name=name)
        if header is None:
            text = self.text
            if text and not text.endswith("\n"):
                text += self.nl
            if text.strip():
                text += self.nl
            text += "[%s]%s" % (name, self.nl)
            text += "".join(self._key_line(key, value, None) for key, value in mapping.items())
            self._commit(text, expected)
            return
        end = self._table_end(records, header)
        edits = []
        for key, value in mapping.items():
            entry = _find(records, "key", section=name, key=key)
            if entry and header["end"] <= entry["start"] < end:
                old = self.text[entry["start"]:entry["end"]]
                edits.append((entry["start"], entry["end"], self._key_line(key, value, old)))
            else:
                prefix = "" if self.text[:end].endswith("\n") else self.nl
                edits.append((end, end, prefix + self._key_line(key, value, None)))
        text = self.text
        for start, stop, replacement in sorted(edits, reverse=True):  # from the back, so offsets stay valid
            text = text[:start] + replacement + text[stop:]
        self._commit(text, expected)

    def delete_table(self, name):
        """Removes the table with that name.  Returns False when there is none."""
        expected = copy.deepcopy(self.plain())
        chain = [expected]
        for part in name.split(".")[:-1]:
            chain.append(chain[-1].get(part) if isinstance(chain[-1], dict) else None)
        last = name.split(".")[-1]
        if not isinstance(chain[-1], dict) or last not in chain[-1]:
            return False
        del chain[-1][last]
        while len(chain) > 1 and chain[-1] == {}:
            # a table exists in the text only through its own header or its children
            del chain[-2][name.split(".")[len(chain) - 2]]
            chain.pop()
        records = _scan(self.text)
        header = _find(records, "table", name=name)
        end = self._table_end(records, header)
        text = self.text[:header["start"]] + self.text[end:]
        if end == len(self.text):  # the table was the last one: no blank line left at the end
            text = text.rstrip("\r\n") + self.nl if text.strip() else ""
        self._commit(text, expected)
        return True

    def _table_end(self, records, header):
        """Where the table ends: the next table header, or the end of the text."""
        return next((r["start"] for r in records if r["kind"] == "table" and r["start"] >= header["end"]),
                    len(self.text))

    def _key_line(self, key, value, old):
        """`key = value` on one line, keeping the comment the first line of the old entry had."""
        comment = ""
        if old:
            first = old.split(self.nl, 1)[0]
            match = _KEY.match(first)
            at = _scan_value(first[match.end():])[2]
            if at >= 0:
                comment = " " + first[match.end() + at:].rstrip("\r\n")
        return "%s = %s%s%s" % (key, toml_value(value), comment, self.nl)

    def _commit(self, text, expected):
        if tomllib is None:
            raise TomlError(tr("Reading/writing TOML files requires Python 3.11 or newer"))
        try:
            ok = tomllib.loads(text) == expected
        except tomllib.TOMLDecodeError:
            ok = False
        if not ok:
            raise TomlError(tr("Cannot write while preserving the rest of the file; edit it manually"))
        if not text.endswith("\n"):
            text += self.nl
        self.text = text
