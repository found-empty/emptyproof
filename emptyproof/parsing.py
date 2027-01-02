"""What every reader shares: positions (`Span`, and `Lines` to find them), parse failures (`ParseError`, `Problem`),
line continuations and `IDENTIFIER`.

Every reader's syntax error is a `ParseError`, so callers can catch any of them, and a fact built from one
(`emptyproof.facts.settings.unreadable`) says where it went wrong.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass

# A name as CMake commands, m4 macros and shell variables are written: ASCII letters, digits and `_`.
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True, slots=True)
class Span:
    """A place in a file: its start (`line`, optional `column`, both from 1) and, when known, its end."""

    line: int
    column: int | None = None
    end_line: int | None = None
    end_column: int | None = None

    def __str__(self) -> str:
        """`3:7`, or `3` without a column."""
        return f"{self.line}" if self.column is None else f"{self.line}:{self.column}"


class Lines:
    """Where each line of a text starts: an offset in the text as its line and column, both from 1."""

    def __init__(self, text: str) -> None:
        self.starts = [0, *(match.end() for match in re.finditer("\n", text))]

    def line(self, offset: int) -> int:
        return bisect_right(self.starts, offset)

    def position(self, offset: int) -> tuple[int, int]:
        line = self.line(offset)
        return line, offset - self.starts[line - 1] + 1

    def span(self, start: int, end: int) -> Span:
        """From `start` to `end`, the offset just past the last character."""
        return Span(*self.position(start), *self.position(end))


class ParseError(ValueError):
    """Why a file does not parse (`message`), and where (`span`) when the parser says."""

    def __init__(self, message: str, line: int | None = None, column: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.span = None if line is None else Span(line, column)

    @property
    def line(self) -> int | None:
        return None if self.span is None else self.span.line

    @property
    def column(self) -> int | None:
        return None if self.span is None else self.span.column


@dataclass(frozen=True, slots=True)
class Problem:
    """Why a file could not be fully read or evaluated, and where, when known."""

    reason: str
    span: Span | None = None


def where(error: Exception) -> Span | None:
    """Where a file went wrong, when `error` is a parser's and says."""
    return error.span if isinstance(error, ParseError) else None


def unparsed(path: str, error: ParseError) -> str:
    """`ci/lint.yml:3:7 does not parse (why)`: what a note made where another file is read says of that file."""
    place = path if error.span is None else f"{path}:{error.span}"
    return f"{place} does not parse ({error})"


def _never(_line: str) -> bool:
    return False


def continued(
    lines: Sequence[str], index: int, *, escape: str = "\\", skipped: Callable[[str], bool] = _never
) -> tuple[list[str], int]:
    """The physical lines of the logical line at `lines[index]`, without their `escape`, and the index after them.

    Lines `skipped` between continuations (a Dockerfile's comments) are left out; the reader joins the pieces.
    """
    pieces, line = [], lines[index]
    index += 1
    while line.endswith(escape):
        pieces.append(line[: -len(escape)])
        while index < len(lines) and skipped(lines[index]):
            index += 1
        if index == len(lines):
            return pieces, index
        line = lines[index]
        index += 1
    return [*pieces, line], index
