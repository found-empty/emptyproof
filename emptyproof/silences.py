"""Every way a project silences its own checks, as records (upstream #974): what `--silences` and
`emptyproof.api.silences` report. Nothing here is judged or scored."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass, replace

from emptyproof.facts import ActionStep, CiJob, Command, Fact, Facts, Unknown
from emptyproof.facts.arguments import program
from emptyproof.facts.auxiliary import selectors
from emptyproof.facts.build import CompilerOption
from emptyproof.facts.exit_status import AFTER_MERGE, BY_HAND, ON_LABEL
from emptyproof.facts.scopes import Reached as Targets
from emptyproof.facts.scopes import compiled
from emptyproof.facts.structure import SourceFile
from emptyproof.facts.suppressions import (
    BLANKET,
    FILE,
    KEY,
    Disabled,
    Suppression,
    Suppressions,
    compiler_off,
    finding_bugs,
)
from emptyproof.facts.testing import NoTestSelected
from emptyproof.facts.tools import ToolRun, known_tools

# Where a silence is written.
CONFIGURATION, INLINE, CI = "configuration", "inline", "ci"
# How much one turns off.
EVERYTHING, BUGS, LINT = "everything", "bug-finding rules", "non-bug lint rules"
# What a CI silence turns off: a command's failure, or the tests a filter leaves out.
FAILURE, TESTS = "its failure", "every test"
# What one covers: a tool's every file, the files some paths name, one file, or one line.
EVERYWHERE, PATHS, WHOLE_FILE, LINE, COMMAND = "everywhere", "paths", "file", "line", "command"
# A build file's option covers the files of some targets, where it names one.
TARGETS = "targets"
# Roles beside a path's own: code `--auxiliary` or `--primary` names so, and the silences that reach no file.
AUXILIARY, NO_FILE = "auxiliary", "no file"
COMPILER = "compiler"
# A kind of diagnostics (`facts.suppressions`), as how much is turned off.
_KINDS = {BLANKET: EVERYTHING, KEY: BUGS}
# Why a command runs late (after merge, by hand, on a label): it checks late, and its failure still fails its run.
_LATE = (AFTER_MERGE, BY_HAND, ON_LABEL)


@dataclass(frozen=True, slots=True, kw_only=True)
class Reached:
    """A file a silence covers, with how many of its lines and the role of its code."""

    path: str
    lines: int
    role: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Silence:
    """One silenced check. `line` is 0 where the file has it on no one line or it is not known; `what` is what it
    is, when its rules do not say (the paths a setting names, `an unsafe block`)."""

    category: str
    tool: str
    path: str
    line: int = 0
    scope: str
    rules: tuple[str, ...] = ()
    off: str
    reason: str = ""
    justified: bool | None = False  # None: no reason was looked for (a build file's option, a CI command)
    reach: tuple[Reached, ...] = ()
    reach_known: bool = True  # False: the targets a build file's option applies to are not worked out
    what: str = ""
    jobs: tuple[str, ...] = ()  # the CI jobs a command runs in, by name

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _off(tool: str, rules: tuple[str, ...]) -> str:
    """How much `rules` of `tool` turn off; none named is every one."""
    if not rules:
        return EVERYTHING
    return BUGS if finding_bugs(tool, rules) else LINT


def _sources(facts: Facts) -> dict[str, SourceFile]:
    return {source.path: source for source in facts.of(SourceFile)}


def _roles(facts: Facts) -> dict[str, str]:
    """Each file's role: `auxiliary` where `--auxiliary` or `--primary` names its code and the report counts it so,
    else its path's. A language only the tests use keeps its files with the tests."""
    named = selectors(facts)
    roles = {}
    for source in facts.of(SourceFile):
        found = named.matching(source.path, source.language)
        roles[source.path] = AUXILIARY if found and found not in named.implied_labels else source.role
    return roles


def _reached(facts: Facts, path: str, *, lines: int | None = None) -> Reached:
    """`path` as a silence reaches it: every line of it, or `lines` of them."""
    whole = facts.once(_sources)[path].lines
    return Reached(path=path, lines=whole if lines is None else lines, role=facts.once(_roles)[path])


def _from(facts: Facts, path: str, each: Suppression) -> Reached:
    """What a marker reaches: its line, or for one that covers the rest of its file, every line from its own on."""
    # At least its own line: a marker's line number can pass the file's count of lines, which is of its newlines.
    rest = max(facts.once(_sources)[path].lines - each.line + 1, 1)
    return _reached(facts, path, lines=rest if each.kind == BLANKET else 1)


def _inline(facts: Facts) -> Iterator[Silence]:
    """Each suppression marker, and each file one covers whole."""
    for found in facts.of(Suppressions):
        path = found.origin.path
        if found.blanket:
            whole = (_reached(facts, path),)
            yield Silence(category=INLINE, tool=found.tool, path=path, scope=WHOLE_FILE, off=EVERYTHING, reach=whole)
        for each in found.found:
            yield _marked(found.silenced(each), _from(facts, path, each), each)


def _marked(tool: str, reached: Reached, each: Suppression) -> Silence:
    return Silence(
        category=INLINE,
        tool=tool,
        path=reached.path,
        line=each.line,
        scope=WHOLE_FILE if each.kind == BLANKET else LINE,
        rules=each.rules,
        off=_off(tool, each.rules),
        reason=each.reason,
        justified=each.justified,
        reach=(reached,),
        what=each.what,
    )


def _languages(_facts: Facts) -> dict[str, frozenset[str]]:
    return {tool.name: tool.languages for tool in known_tools()}


def _reach(disabled: Disabled, facts: Facts) -> tuple[Reached, ...] | None:
    """The files a setting covers: those its paths name, or every file its tool reaches in CI (of its languages,
    where CI does not run it). None where the files are not worked out: a tool of no known language (a compiler on a
    CI command line), or a setting for some code that names no path."""
    languages = facts.once(_languages).get(disabled.tool)
    # What names code and no path (a function, a mutant) is in files nothing here works out.
    if languages is None or (disabled.scope == FILE and not disabled.glob):
        return None
    runs = facts.where(ToolRun, tool=disabled.tool)
    covered = (
        source
        for source in facts.of(SourceFile)
        if source.language in languages
        and source.lines
        and (
            disabled.covers(source.path)
            if disabled.scope == FILE
            else not runs or any(run.reaches(source.path) for run in runs)
        )
    )
    return tuple(_reached(facts, source.path) for source in covered)


def _configured(facts: Facts) -> Iterator[Silence]:
    """Each rule the tools' settings turn off. A compiler's, from a CI command line, has no reason looked for."""
    for disabled in facts.of(Disabled):
        reach = _reach(disabled, facts)
        yield Silence(
            category=CONFIGURATION,
            tool=disabled.tool,
            path=disabled.origin.path,
            line=_line(disabled),
            scope=PATHS if disabled.scope == FILE else EVERYWHERE,
            rules=() if disabled.kind == BLANKET else (disabled.diagnostic,),
            off=_KINDS.get(disabled.kind, LINT),
            justified=None if disabled.tool == COMPILER else disabled.justified,
            reach=reach or (),
            reach_known=reach is not None,
            what=disabled.glob,
        )


def _built(facts: Facts) -> Iterator[Silence]:
    """Each compiler warning a build file turns off (`-Wno-…`, `/wd…`, `-w`), with the files of the targets it
    applies to."""
    sources = facts.once(_sources)
    for option in facts.of(CompilerOption):
        kind = compiler_off(option.option)
        if kind is None:
            continue
        reaches = option.reaches
        files = [] if reaches is None else sorted(compiled(Targets(option.build_system, reaches), facts))
        yield Silence(
            category=CONFIGURATION,
            tool=COMPILER,
            path=option.origin.path,
            line=_line(option),
            scope=TARGETS if option.target else EVERYWHERE,
            rules=() if kind == BLANKET else (option.option,),
            off=_KINDS.get(kind, LINT),
            justified=None,
            reach=tuple(_reached(facts, path) for path in files if sources[path].lines),
            reach_known=reaches is not None,
            what=option.target or "",
        )


def line_of(fact: Fact) -> int:
    """The line a fact is written on; 0 where none is known."""
    return fact.origin.span.line if fact.origin.span else 0


_line = line_of


def _steps(facts: Facts) -> Iterator[tuple[Fact, str, str, str, str]]:
    """Each CI command or step that is a silence: (fact, its job, tool, what it turns off, what it is)."""
    for command in facts.of(Command):
        if command.advisory and not command.advisory.startswith(_LATE):
            yield command, command.job, program(command.argv), FAILURE, f"`{command.line}`: {command.advisory}"
    for step in facts.of(ActionStep):
        if step.advisory and not step.advisory.startswith(_LATE):
            yield step, step.job, step.uses, FAILURE, step.advisory
    for none in facts.of(NoTestSelected):
        if not none.unread:
            yield none, none.job, program(none.words), TESTS, f"`{' '.join(none.words)}`: {none.reason}"


def _ci(facts: Facts) -> Iterator[Silence]:
    """Each command or step whose failure cannot fail its job, and each test run that selects no test: once, with
    every job (of a matrix) it is in."""
    names = {job.id: job.name for job in facts.of(CiJob)}
    found: dict[Silence, list[str]] = {}
    for fact, job, tool, off, what in _steps(facts):
        path = fact.origin.path
        key = Silence(
            category=CI, tool=tool, path=path, line=_line(fact), scope=COMMAND, off=off, justified=None, what=what
        )
        found.setdefault(key, []).append(names.get(job) or job)
    return (replace(silence, jobs=tuple(dict.fromkeys(jobs))) for silence, jobs in found.items())


@dataclass(frozen=True, slots=True, kw_only=True)
class Marked:
    """One tool's inline silences: how many, how many turn everything off, how many give no reason, and the lines
    (`of`) of the files in the languages they are written in."""

    tool: str
    silences: int
    everything: int
    unreasoned: int
    of: int


def marked(found: Iterable[Silence], facts: Facts) -> list[Marked]:
    """The inline silences by tool, in the tools' order."""
    sources = facts.once(_sources)
    tools: dict[str, list[Silence]] = {}
    for silence in found:
        if silence.category == INLINE:
            tools.setdefault(silence.tool, []).append(silence)
    counted = []
    for tool, group in sorted(tools.items()):
        languages = {sources[silence.path].language for silence in group}
        counted.append(
            Marked(
                tool=tool,
                silences=len(group),
                everything=sum(silence.off == EVERYTHING for silence in group),
                unreasoned=sum(not silence.justified for silence in group),
                of=sum(source.lines for source in sources.values() if source.language in languages),
            )
        )
    return counted


@dataclass(frozen=True, slots=True, kw_only=True)
class Total:
    """What is silenced in the code of one role: the silences reaching it, the lines they cover, and the role's
    lines in all. The silences that reach no file (a CI command, a reach not worked out) are under `no file`."""

    role: str
    silences: int
    lines: int
    of: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Unread:
    """Something not read that may hide silences (#975): where it is, what it is, why it was not read, and what it
    may hide (`settings`, a job's `commands`, `jobs`, `matrix` values or `steps`)."""

    path: str
    line: int
    subject: str
    reason: str
    hides: str


def unread(facts: Facts) -> tuple[Unread, ...]:
    """Everything the extractors could not read, each once: a silence written there is not listed."""
    found = (
        Unread(path=each.origin.path, line=_line(each), subject=each.subject, reason=each.reason, hides=each.hides)
        for each in facts.of(Unknown)
    )
    return tuple(dict.fromkeys(found))


def _covered(found: Iterable[Silence], sizes: Mapping[str, int]) -> dict[str, dict[str, int]]:
    """The lines silenced in each file (of `sizes` lines), by role, each once: a marker's own line, and the last
    lines of the file a wider silence reaches (all of them, or those from a marker to the end)."""
    lines: dict[tuple[str, str], set[int]] = {}
    for silence in found:
        for reached in silence.reach:
            last = sizes[reached.path]
            wide = range(last - reached.lines + 1, last + 1)
            lines.setdefault((reached.role, reached.path), set()).update(
                (min(silence.line, last),) if silence.scope == LINE else wide
            )
    covered: dict[str, dict[str, int]] = {}
    for (role, path), silenced in lines.items():
        covered.setdefault(role, {})[path] = len(silenced)
    return covered


def totals(found: Iterable[Silence], facts: Facts) -> tuple[Total, ...]:
    """The silences and the silenced lines by role, so that silenced test code does not hide in the product's
    numbers. Every role with a file has its total; a role's lines are those of its every file."""
    found = tuple(found)
    counts: dict[str, int] = {}
    for silence in found:
        for role in dict.fromkeys(reached.role for reached in silence.reach) or (NO_FILE,):
            counts[role] = counts.get(role, 0) + 1
    covered = _covered(found, {source.path: source.lines for source in facts.of(SourceFile)})
    sizes: dict[str, int] = {}
    roles = facts.once(_roles)
    for source in facts.of(SourceFile):
        sizes[roles[source.path]] = sizes.get(roles[source.path], 0) + source.lines
    return tuple(
        Total(role=role, silences=counts.get(role, 0), lines=sum(covered.get(role, {}).values()), of=sizes.get(role, 0))
        # The product first and the silences of no file last, whatever order the files came in.
        for role in sorted({*sizes, *counts}, key=lambda role: (role == NO_FILE, role != "product", role))
    )


def silences(facts: Facts) -> tuple[Silence, ...]:
    """Every silence in the project: configuration first, as one line there covers many files."""
    return (*_configured(facts), *_built(facts), *_inline(facts), *_ci(facts))


__all__ = [
    "CI",
    "CONFIGURATION",
    "INLINE",
    "NO_FILE",
    "Marked",
    "Reached",
    "Silence",
    "Total",
    "Unread",
    "marked",
    "silences",
    "totals",
    "unread",
]
