"""`--silences` (upstream #974): every silence and what it reaches, as text, Markdown or HTML."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from emptyproof.silences import CI, CONFIGURATION, EVERYWHERE, INLINE, NO_FILE, TARGETS, Marked, Silence, Total, Unread
from emptyproof.views import html as html_view
from emptyproof.words import counted

type Entry = tuple[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class Section:
    """One part of the report: its title, a note on it, and its entries, each a line with the lines under it."""

    title: str
    entries: tuple[Entry, ...]
    note: str = ""


def _where(silence: Silence) -> str:
    return f"{silence.path}:{silence.line}" if silence.line else silence.path


def _reasoned(silence: Silence) -> str:
    return {True: ", with a reason", False: ", no reason", None: ""}[silence.justified]


def _configured(silence: Silence) -> Entry:
    """`ruff.toml: ruff check F401 off for gen/* (bug-finding rules, no reason)`, then the files it reaches."""
    rules = " ".join(silence.rules) or "every warning"
    covers = {EVERYWHERE: "everywhere", TARGETS: f"for target {silence.what}"}.get(
        silence.scope, f"for {silence.what or 'what it matches'}"
    )
    files = ", ".join(f"{reached.path} ({counted(reached.lines, 'line')})" for reached in silence.reach)
    lines = sum(reached.lines for reached in silence.reach)
    reach = f"reaches {counted(len(silence.reach), 'file')}, {counted(lines, 'line')}: {files}"
    lead = f"{_where(silence)}: {silence.tool} {rules} off {covers} ({silence.off}{_reasoned(silence)})"
    if not silence.reach:
        reach = "reaches no file" if silence.reach_known else "reach not worked out"
    return lead, (reach,)


def _inline(found: Iterable[Silence], counts: Sequence[Marked]) -> tuple[Entry, ...]:
    """Per tool: its silences, how many turn everything off or give no reason and how many there are in a thousand
    lines, then each reason with its places."""
    places: dict[str, dict[str, list[str]]] = {}
    for silence in found:
        places.setdefault(silence.tool, {}).setdefault(silence.reason, []).append(_where(silence))
    entries = []
    for count in counts:
        rate = f"{count.silences * 1000 / count.of:.1f} per thousand lines"
        said = f"{count.everything} of everything, {count.unreasoned} with no reason; {rate}"
        ordered = sorted(places[count.tool].items(), key=lambda item: (-len(item[1]), item[0]))
        lead = f"{count.tool}: {counted(count.silences, 'silence')} ({said})"
        entries.append((lead, tuple(_reason(reason, where) for reason, where in ordered)))
    return tuple(entries)


def _reason(reason: str, places: Sequence[str]) -> str:
    said = f'"{reason}"' if reason else "no reason"
    return f"{said} ({len(places)}: {', '.join(places)})" if len(places) > 1 else f"{said} ({places[0]})"


def _ci(silence: Silence) -> Entry:
    jobs = f"{'jobs' if len(silence.jobs) > 1 else 'job'} {', '.join(silence.jobs)}"
    return f"{_where(silence)}: {silence.tool}: {silence.what} ({jobs})", ()


def _total(total: Total) -> Entry:
    silences = counted(total.silences, "silence")
    if total.role == NO_FILE:
        return f"{total.role}: {silences}", ()
    verb = "reaches" if total.silences == 1 else "reach"
    return f"{total.role}: {silences} {verb} {total.lines} of {counted(total.of, 'line')}", ()


def _unread(incomplete: Sequence[Unread]) -> tuple[Entry, ...]:
    """One entry for what a place hides for one reason: a file that does not parse hides every tool's settings."""
    subjects: dict[tuple[str, str], list[str]] = {}
    for unread in incomplete:
        place = f"{unread.path}:{unread.line}" if unread.line else unread.path
        subjects.setdefault((place, unread.reason), []).append(unread.subject)
    return tuple((f"{place}: {', '.join(named)}: {reason}", ()) for (place, reason), named in subjects.items())


def sections(
    found: Sequence[Silence], inline: Sequence[Marked], totals: Sequence[Total], incomplete: Sequence[Unread]
) -> tuple[str, tuple[Section, ...]]:
    """The report's first line and its parts; a part with nothing in it is left out."""
    lines, of = sum(total.lines for total in totals), sum(total.of for total in totals)
    by = {
        category: [silence for silence in found if silence.category == category]
        for category in (CONFIGURATION, INLINE, CI)
    }
    parts = (
        Section("Configuration", tuple(map(_configured, by[CONFIGURATION])), "one line here silences many files"),
        Section("Inline", _inline(by[INLINE], inline)),
        Section("CI", tuple(map(_ci, by[CI])), "a failure that cannot fail the job, or tests left out"),
        Section("Not read", _unread(incomplete), "silences there are not listed"),
        Section("Totals", tuple(map(_total, totals)), "a file's lines count once"),
    )
    return f"Silences: {len(found)}, reaching {lines} of {counted(of, 'line')}", tuple(
        part for part in parts if part.entries
    )


def _heading(part: Section) -> str:
    return f"{part.title} ({part.note})" if part.note else part.title


def text(
    found: Sequence[Silence], inline: Sequence[Marked], totals: Sequence[Total], incomplete: Sequence[Unread]
) -> str:
    first, parts = sections(found, inline, totals, incomplete)
    lines = [first]
    for part in parts:
        lines += ["", f"{_heading(part)}:"]
        for lead, under in part.entries:
            lines += [f"  {lead}", *(f"    {line}" for line in under)]
    return "\n".join(lines) + "\n"


def markdown(
    found: Sequence[Silence], inline: Sequence[Marked], totals: Sequence[Total], incomplete: Sequence[Unread]
) -> str:
    first, parts = sections(found, inline, totals, incomplete)
    lines = [f"# {first}"]
    for part in parts:
        lines += ["", f"## {_heading(part)}", ""]
        for lead, under in part.entries:
            lines += [f"- {lead}", *(f"  - {line}" for line in under)]
    return "\n".join(lines) + "\n"


def html(
    found: Sequence[Silence],
    inline: Sequence[Marked],
    totals: Sequence[Total],
    incomplete: Sequence[Unread],
    validator: str,
) -> str:
    first, parts = sections(found, inline, totals, incomplete)
    body = f"<h1>{html_view.e(first)}</h1>"
    for part in parts:
        items = "".join(
            f"<li>{html_view.e(lead)}{html_view.bullets(map(html_view.e, under), 'under') if under else ''}</li>"
            for lead, under in part.entries
        )
        body += f"<section><h2>{html_view.e(_heading(part))}</h2><ul>{items}</ul></section>"
    return html_view.page("Silences", body, validator)


__all__ = ["Section", "html", "markdown", "sections", "text"]
