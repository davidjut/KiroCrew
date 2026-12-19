"""Credentials an html ``read`` hides from the redactor behind its own tags.

A page can draw a credential, or the header that names one, in pieces: syntax
highlighting puts ``Bearer`` and the token in their own ``<span>``, and a block or a
``<wbr>`` can part them too. The text read hands the redactor the drawn text, but the
serialized markup puts tags between the pieces, so a rule that needs the context
matches nothing. Here the redactor's own plan (the spans ``redact_credentials``
rewrites) runs on the markup's text with the tags taken out, in three readings, and
every span it plans is rewritten where its pieces sit in the markup: the first piece
takes the span's tag, the other pieces go, and every tag stays. A stretch the
redactor will not read gets its "unavailable" tag the same way. The readings:

* flat: the text as written, nothing where a tag stood (inline tags);
* drawn: the text as the browser draws it by default, a line break where a block,
  a list item, a table row or ``br`` parts two runs, a tab between two cells of a
  row, nothing where any other tag stood, and white space outside ``pre`` and
  ``listing`` collapsed, none at the start or end of a line;
* spaced: the text as written, one space wherever markup parts two runs (a style
  that draws an inline element as a block).

Markup holds no styles, so a page that redraws an element is read only as far as
these three readings go. The redactor alone decides what is a credential; this
module only maps its plan back.
"""

from __future__ import annotations

import bisect
import html
import io
import re
from array import array
from collections.abc import Iterator
from html.parser import HTMLParser

from kiro_crew.security.redaction import _credential_redaction_plan

#: Elements the browser draws on lines of their own by default, so ``innerText``
#: puts a line break between the text before and after them.
_BREAKS = frozenset(
    (
        "address article aside blockquote br caption center dd details dialog dir div dl dt"
        " fieldset figcaption figure footer form h1 h2 h3 h4 h5 h6 header hgroup hr legend li"
        " listing main menu nav ol optgroup option p pre search section summary table tbody"
        " tfoot thead tr ul"
    ).split()
)
#: Table cells: ``innerText`` puts a tab between two cells of one row.
_CELLS = frozenset(("td", "th"))
#: Elements whose white space the browser draws as written.
_PRE = frozenset(("pre", "listing"))
#: HTML white space other than one plain space. Each such run is its own piece, so
#: the drawn reading can collapse it to one space, or drop it at a line's edge.
_BLANK_RUN = re.compile(r"[ \t\n\r\f]{2,}|[\t\n\r\f]")
_READINGS = ("flat", "drawn", "spaced")
#: A piece's flags: ``_BLANK``, a white-space run the drawn reading collapses;
#: ``_PARTED``, markup stands between it and the piece before; ``_CELL`` and ``_LINE``,
#: that markup holds a table cell's tag or a tag in ``_BREAKS``; ``_EDGE``, a ``_BLANK``
#: piece the drawn reading drops, as ``innerText`` does at the start or end of a line.
_BLANK, _PARTED, _CELL, _LINE, _EDGE = 1, 2, 4, 8, 16


class _TextRuns(HTMLParser):
    """The text of serialized html in document order, in pieces: piece ``k`` spans
    ``markup[starts[k]:ends[k]]``, and ``refs[k]`` is its text when it is a character
    reference."""

    def __init__(self, markup: str) -> None:
        super().__init__(convert_charrefs=False)
        self.markup = markup
        self.starts, self.ends = array("q"), array("q")
        self.flags = bytearray()
        self.refs: dict[int, str] = {}
        self._lines = array("q", [0])
        self._lines.extend(line.end() for line in re.finditer("\n", markup))
        self._gap = 0
        self._pre = 0
        self.feed(markup)
        self.close()
        self._mark_edges()

    def _mark_edges(self) -> None:
        """Flag ``_EDGE`` on each run of ``_BLANK`` pieces that a line break starts,
        crosses or ends: the run lies between two lines, or at one's start or end."""
        first = line = 0
        for k, flag in enumerate(self.flags + b"\0"):
            line |= flag & _LINE
            if not flag & _BLANK:
                if line:
                    for i in range(first, k):
                        self.flags[i] |= _EDGE
                first, line = k + 1, 0

    def set_cdata_mode(self, *args: object, **kwargs: object) -> None:
        # Serialized html escapes ``<`` but in raw-text bodies, which the walker empties.
        pass

    def _here(self) -> int:
        line, column = self.getpos()
        return self._lines[line - 1] + column

    def _add(self, start: int, end: int, flag: int = 0) -> None:
        if self.ends and self.ends[-1] != start:
            flag |= _PARTED | self._gap
        self.starts.append(start)
        self.ends.append(end)
        self.flags.append(flag)
        self._gap = 0

    def _tag(self, tag: str, step: int) -> None:
        if tag in _BREAKS:
            self._gap |= _LINE
        elif tag in _CELLS:
            self._gap |= _CELL
        if tag in _PRE:
            self._pre = max(0, self._pre + step)

    def handle_starttag(self, tag: str, attrs: object) -> None:
        self._tag(tag, 1)

    def handle_startendtag(self, tag: str, attrs: object) -> None:
        self._tag(tag, 0)

    def handle_endtag(self, tag: str) -> None:
        self._tag(tag, -1)

    def handle_data(self, data: str) -> None:
        start = self._here()
        # A run the parser did not take verbatim from here cannot be mapped back.
        if not data or not self.markup.startswith(data, start):
            return
        at, end = start, start + len(data)
        if not self._pre:
            for run in _BLANK_RUN.finditer(self.markup, start, end):
                if run.start() > at:
                    self._add(at, run.start())
                self._add(run.start(), run.end(), _BLANK)
                at = run.end()
        if at < end:
            # One space alone between two tags is white space a line's edge drops too.
            self._add(at, end, _BLANK if data == " " and not self._pre else 0)

    def handle_entityref(self, name: str) -> None:
        self._reference("&" + name)

    def handle_charref(self, name: str) -> None:
        self._reference("&#" + name)

    def _reference(self, head: str) -> None:
        start = self._here()
        if not self.markup.startswith(head, start):
            return
        end = start + len(head)
        if self.markup.startswith(";", end):
            end += 1
        self.refs[len(self.starts)] = html.unescape(self.markup[start:end])
        self._add(start, end)

    def piece(self, k: int, reading: str) -> tuple[int, bool]:
        """Piece *k*'s length in *reading*, and whether a span touching it takes its raw
        span whole: a reference, or a white-space run the reading collapses to a space or
        drops."""
        if k in self.refs:
            return len(self.refs[k]), True
        if reading == "drawn" and self.flags[k] & _BLANK:
            return (0 if self.flags[k] & _EDGE else 1), True
        return self.ends[k] - self.starts[k], False

    def joined(self, reading: str) -> tuple[str, array[int]]:
        """The pieces' text as *reading* takes it, and where each piece starts in it."""
        out, at, size = io.StringIO(), array("q"), 0
        for k, flag in enumerate(self.flags):
            if flag & _PARTED and reading == "spaced":
                size += out.write(" ")
            elif flag & _PARTED and reading == "drawn":
                size += out.write("\n" if flag & _LINE else "\t" if flag & _CELL else "")
            at.append(size)
            length, whole = self.piece(k, reading)
            if whole:
                size += out.write(self.refs.get(k, " " * length))
            else:
                size += out.write(self.markup[self.starts[k] : self.ends[k]])
        return out.getvalue(), at


def mask_split_credentials(markup: str) -> str:
    """*markup* with each span the redactor plans for its text, tags taken out, rewritten
    in place."""
    runs = _TextRuns(markup)
    edits = [edit for reading in _READINGS for edit in _edits(runs, reading)]
    return _splice(markup, edits) if edits else markup


def _edits(runs: _TextRuns, reading: str) -> Iterator[tuple[int, int, str]]:
    """The markup edits of each span the redactor plans for *reading*: the first piece
    of the span takes its tag and the other pieces go."""
    text, at = runs.joined(reading)
    for low, high, tag in _credential_redaction_plan(text)[0]:
        for k, (start, end) in enumerate(_raw_spans(runs, reading, at, low, high)):
            yield start, end, "" if k else tag


def _raw_spans(
    runs: _TextRuns, reading: str, at: array[int], low: int, high: int
) -> list[tuple[int, int]]:
    """The raw spans the reading's text from *low* to *high* came from, in order.

    A reference or a collapsed white-space run any part of the stretch covers is taken
    whole; a gap the reading put between two pieces stands for no markup.
    """
    spans: list[tuple[int, int]] = []
    k = max(0, bisect.bisect_right(at, low) - 1)
    while k < len(at) and at[k] < high:
        size, whole = runs.piece(k, reading)
        a, b = max(low, at[k]), min(high, at[k] + size)
        if a < b:
            start = runs.starts[k]
            if whole:
                spans.append((start, runs.ends[k]))
            else:
                spans.append((start + a - at[k], start + b - at[k]))
        k += 1
    return spans


def _splice(markup: str, edits: list[tuple[int, int, str]]) -> str:
    """*markup* with each ``(start, end, new)`` edit made once, left to right.

    Where two readings' edits overlap, the one starting first stands and the other
    only extends what it removes.
    """
    out: list[str] = []
    cursor = 0
    for start, end, new in sorted(edits, key=lambda edit: (edit[0], -edit[1], not edit[2])):
        if end <= cursor:
            continue
        if start >= cursor:
            out += [markup[cursor:start], new]
        cursor = end
    out.append(markup[cursor:])
    return "".join(out)
