"""Progress on a terminal's stderr: the current extraction stage or check, and with rich each finished stage with what
it found, so a large project never looks hung. Without rich, or plain, it is one line, rewritten in place and gone at
the end."""

from __future__ import annotations

import os
import shutil
from types import TracebackType
from typing import Any, Self, TextIO

from emptyproof.core import Progress
from emptyproof.views.console import ACCENT, available
from emptyproof.words import thousands

STAGE_NAMES = {
    "the project's structure": "Finding the sources, build files and units",
    "the data files": "Parsing the data files and schemas",
    "the repository": "Reading what the repository tracks and ignores",
    "the history": "Reading the repository's history and tags",
    "the test files": "Finding the tests",
    "the CI configuration": "Reading the CI configuration",
    "the CI commands": "Expanding what each CI job runs",
    "the CI jobs": "Working out what each CI job builds, and on what",
    "the settings": "Reading the tools' settings",
    "the tests CI selects": "Reading which tests each CI run selects",
    "what configuration turns off": "Reading what the tools' settings turn off",
    "the tool runs": "Matching the tools CI runs",
    "the suppressions": "Reading the suppressions in the code and on compiler command lines",
}


# Back to the start of the line, and clear it.
_CLEAR = "\r\x1b[K"


def _title(event: Progress) -> str:
    return STAGE_NAMES.get(event.name, event.name)


def _safe(text: str) -> str:
    """`text` safe in rich's markup: a plugin's check may have any name."""
    return text.replace("[", r"\[")


def under_way(event: Progress, *, plain: bool = False) -> str | None:
    """What a stage or a check that starts is doing, in rich's markup unless `plain`; None for an event that starts
    nothing."""
    if event.done:
        return None
    bold, dim, end = ("", "", "") if plain else ("[bold]", "[dim]", "[/]")
    title, name = (_title(event), event.name) if plain else (_safe(_title(event)), _safe(event.name))
    if event.kind == "stage":
        return f"{bold}{title}{end}…"
    return f"{bold}Running the checks{end} {dim}{event.index}/{event.total}{end} {name}"


def finished(event: Progress) -> str | None:
    """The line of a stage that is done, in rich's markup: what it did, what it found and how long it took."""
    if event.kind != "stage" or not event.done:
        return None
    return f"[green]✔[/] {_safe(_title(event))} [dim]{thousands(event.found, 'fact')}, {event.seconds:.2f} s[/]"


class ProgressView:
    """A context manager that shows `Progress` events on `stream` while it is open: with rich, unless `plain`."""

    # rich's, while a view that is not plain is open.
    _status: Any = None
    _console: Any = None

    def __init__(self, stream: TextIO, *, plain: bool = False) -> None:
        self.stream, self.plain = stream, plain or not available()

    def __enter__(self) -> Self:
        if not self.plain:
            from rich.console import Console
            from rich.status import Status

            self._console = Console(file=self.stream, force_terminal=True, highlight=False)
            self._status = Status("Starting", console=self._console, spinner="dots", spinner_style=ACCENT)
            self._status.start()
        return self

    def __call__(self, event: Progress) -> None:
        doing, done = under_way(event, plain=self.plain), finished(event)
        if doing and self.plain:
            self._line(doing)
        elif doing:
            self._status.update(doing)
        elif done and not self.plain:
            self._console.print(done)

    def _columns(self) -> int:
        """How wide the terminal written to is: the stream's own, since standard output may go elsewhere."""
        try:
            return os.get_terminal_size(self.stream.fileno()).columns
        except (OSError, ValueError):
            return shutil.get_terminal_size().columns

    def _line(self, text: str) -> None:
        # A line that wraps is not cleared: it is cut to what the terminal holds.
        self.stream.write(_CLEAR + text[: self._columns() - 1])
        self.stream.flush()

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, traceback: TracebackType | None
    ) -> None:
        if self.plain:
            self._line("")
        else:
            self._status.stop()


__all__ = ["STAGE_NAMES", "ProgressView", "finished", "under_way"]
