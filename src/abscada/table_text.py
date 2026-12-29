"""Tables as text: what a spreadsheet puts in the clipboard and the CSV files it reads. No Qt.

``read`` finds out the separator and accepts what spreadsheets write: a cell in quotes may hold
separators and new lines, and a quote anywhere else is an ordinary character (``ns=3;s="DB".V``).

``write`` produces the same in both directions: ``read(write(rows)) == rows``. A cell that a
spreadsheet would run as a formula (it begins with ``= + - @``, a tab or a return) is written with
an apostrophe before it, and reading takes that apostrophe away. Negative numbers stay as they are.
"""
import re

SEPARATORS = ("\t", ";", ",", "|")
_DANGER = ("=", "+", "-", "@", "\t", "\r")
_NEGATIVE = re.compile(r"-(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:[eE][+-]?\d+)?")


def protect(text):
    """The cell as text for any spreadsheet. Reversible: apostrophes already there are kept."""
    if text.lstrip("'").startswith(_DANGER) and not _NEGATIVE.fullmatch(text):
        return "'" + text
    return text


def unprotect(text):
    return text[1:] if text.startswith("'") and text.lstrip("'").startswith(_DANGER) else text


def write(rows, separator="\t"):
    special = (separator, '"', "\n", "\r")
    def cell(text):
        text = protect(text)
        return '"' + text.replace('"', '""') + '"' if any(mark in text for mark in special) else text
    return "".join(separator.join(map(cell, row)) + "\r\n" for row in rows)


def split(text, separator, limit=None):
    """Rows of cells as they are written, without interpreting them. A last empty line is no row."""
    mark = re.escape(separator)
    pattern = re.compile(rf'(?:"((?:[^"]|"")*)"(?={mark}|[\r\n]|\Z)|([^{mark}\r\n]*))({mark}|\r\n|\n|\r|\Z)')
    rows, row, position = [], [], 0
    while position < len(text) or row:
        match = pattern.match(text, position)
        quoted, plain, end = match.groups()
        row.append(plain if quoted is None else quoted.replace('""', '"'))
        position = match.end()
        if end != separator:
            rows.append(row)
            row = []
            if limit is not None and len(rows) >= limit:
                break
    return rows


def detect_separator(text, recognised=lambda cell: False):
    """The separator with most ``recognised`` titles in the first row that has something, then with
    most rows of the same width. A table of one column has none: a tab is as good as any."""
    def score(separator):
        rows = [row for row in split(text, separator, 30) if any(cell.strip() for cell in row)]
        if not rows or len(rows[0]) < 2:
            return (0, 0, 0)
        return sum(map(recognised, rows[0])), sum(len(row) == len(rows[0]) for row in rows) / len(rows), len(rows[0])
    text = text.removeprefix("\ufeff")
    return max(SEPARATORS, key=score)       # the first one wins a tie


def read(text, separator=None, recognised=lambda cell: False):
    """``(rows, separator)``; a separator that is not given is found out."""
    text = text.removeprefix("\ufeff")
    separator = separator or detect_separator(text, recognised)
    return [tuple(map(unprotect, row)) for row in split(text, separator)], separator


def decode(data):
    """Text of a file written by a spreadsheet or by TIA Portal: UTF-8, UTF-16 or Windows."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")
