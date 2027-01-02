"""emptyproof's public library API (#975): analyse a project once, then read its results, score and reports.

Provisional before 1.0: a minor release may change it, and then bumps the format version each JSON form carries
(`Results.version`, `Score.version`). Only `__all__` is the API; the rest, here and elsewhere, is internal. See
docs/api.md.

- `analyse` runs the whole extraction and the checks, with the CLI's options; it reads the project's
  `.emptyproof.toml` as the CLI does, and never uses the network unless `fetch=True`.
- `results`, `score` and `render` read that analysis; nothing extracts again.
- A failed extraction is not raised: `Analysis.error` holds it, and every check is UNKNOWN, as in the CLI's report.
- Not thread-safe: module-level caches and the condition registry are shared, so analyses in one process run one at
  a time.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal, TextIO, TypedDict, Unpack

from emptyproof import __version__, gitignore, yaml_support
from emptyproof.addresses import check_id, place_id
from emptyproof.analysis import analyse as _analyse
from emptyproof.ci_compilers import JobCompilers
from emptyproof.ci_compilers import ci_compilers as _ci_compilers
from emptyproof.ci_compilers import incomplete as _jobs_incomplete
from emptyproof.code_roles import CodeRole
from emptyproof.code_roles import code_roles as _code_roles
from emptyproof.code_roles import incomplete as _roles_incomplete
from emptyproof.core import (
    DEFAULT_MAX_FILE_SIZE,
    Context,
    Detail,
    ExtractionError,
    Observer,
    Options,
    Progress,
    Project,
)
from emptyproof.facts import Facts
from emptyproof.facts.auxiliary import COMMAND_LINE_KEY, Selectors
from emptyproof.facts.manifests import Unreadable, read_json
from emptyproof.grid import render_grid, where_from
from emptyproof.named import read_named
from emptyproof.plugins import PluginError, discover
from emptyproof.runner import Report, SelectionError, select
from emptyproof.score import SCORE_VERSION
from emptyproof.silences import CI, CONFIGURATION, INLINE, Marked, Silence, Total, Unread, marked, totals, unread
from emptyproof.silences import silences as _silences
from emptyproof.views import html as html_view
from emptyproof.views import silences as silences_view
from emptyproof.views import text as text_view
from emptyproof.views.progress import ProgressView, finished, under_way
from emptyproof.warning_settings import WarningSetting
from emptyproof.warning_settings import incomplete as _warnings_incomplete
from emptyproof.warning_settings import warning_settings as _warning_settings
from emptyproof.warnings_as_errors import CompilerErrors
from emptyproof.warnings_as_errors import warnings_as_errors as _warnings_as_errors

if TYPE_CHECKING:
    from emptyproof import analysis as internal
    from emptyproof import score as scoring

# Each JSON output's format version (upstream #337). A format change bumps its version and is noted in the changelog;
# schemas are in `emptyproof/schemas` (upstream #467).
JSON_FORMATS = {
    "results": "12",
    "facts": "3",
    "answers": "2",
    "map": "1",
    "checks": "1",
    "support-matrix": "1",
    "project-reports": "1",
    "silences": "1",
    "silence-counts": "1",
    "code-roles": "1",
    "ci-compilers": "2",
    "warning-settings": "1",
    "warnings-as-errors": "1",
}

type Format = Literal["text", "markdown", "json", "html"]
FORMATS: tuple[Format, ...] = ("text", "markdown", "json", "html")


class UsageError(ValueError):
    """An option `analyse` cannot use: an unknown check, a missing plugin, a refused `.emptyproof.toml`, a path that
    is not a directory, or a dependency emptyproof needs that is not installed."""


@dataclass(frozen=True, slots=True)
class Analysis:
    """One analysis of a project, from `analyse`; read it with `results`, `score` and `render`."""

    path: Path
    # The emptyproof version that ran it.
    version: str
    # Set when extraction failed: every check is then UNKNOWN, and there is no score.
    error: ExtractionError | None
    _found: internal.Analysis


@dataclass(frozen=True, slots=True)
class Place:
    """A check's result for one ecosystem in one unit, as `--format json` gives it."""

    id: str
    ecosystem: str
    unit: str
    status: str
    message: str
    details: tuple[Mapping[str, object], ...]
    tools: tuple[str, ...]
    auxiliary: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "ecosystem": self.ecosystem,
            "unit": self.unit,
            "status": self.status,
            "message": self.message,
            "details": [dict(detail) for detail in self.details],
            "tools": list(self.tools),
            "auxiliary": list(self.auxiliary),
        }


@dataclass(frozen=True, slots=True)
class CheckResult:
    """One check's result: its status (PASS, WARN, FAIL, UNKNOWN or SKIP), message, details and places."""

    id: str
    check: str
    status: str
    message: str
    details: tuple[Mapping[str, object], ...]
    places: tuple[Place, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "check": self.check,
            "status": self.status,
            "message": self.message,
            "details": [dict(detail) for detail in self.details],
            "places": [place.as_dict() for place in self.places],
        }


@dataclass(frozen=True, slots=True)
class Results:
    """Every check's result, with the unjudged `about` details and the notes; `as_dict()` is `--format json`
    without the score."""

    version: str
    checks: tuple[CheckResult, ...]
    about: tuple[Mapping[str, object], ...]
    notes: tuple[Mapping[str, object], ...]

    def as_dict(self) -> dict[str, object]:
        return versioned(
            "results",
            [found.as_dict() for found in self.checks],
            about=[dict(detail) for detail in self.about],
            notes=[dict(note) for note in self.notes],
        )


@dataclass(frozen=True, slots=True)
class Score:
    """The score: `percent` of the slots filled, whether every check could be judged, and the `--format json` score
    section as `as_dict()`."""

    version: str
    percent: float
    complete: bool
    summary: str
    _score: scoring.Score

    def as_dict(self) -> dict[str, object]:
        return self._score.as_dict()


class AnalyseOptions(TypedDict, total=False):
    """`analyse`'s options, each the CLI flag of the same name; all optional."""

    exclude: Sequence[str]
    auxiliary: Sequence[str]
    primary: Sequence[str]
    only: Sequence[str]
    skip: Sequence[str]
    plugin_dirs: Sequence[str | os.PathLike[str]]
    allow_unknown: bool
    allow_official_tags: bool
    max_file_size: int
    local_checks: str | None
    # Without it, the network is never used.
    fetch: bool
    # False: no score (`score` gives None).
    scored: bool
    # Sent each stage and check as it starts and ends.
    progress: Callable[[Progress], None] | None


def analyse(path: str | os.PathLike[str], **options: Unpack[AnalyseOptions]) -> Analysis:
    """Analyse the project at `path`, as `emptyproof` does with the same options; `UsageError` for options it cannot
    use."""
    only, skip = list(options.get("only", ())), list(options.get("skip", ()))
    try:
        plugins = discover(Path(directory) for directory in options.get("plugin_dirs", ()))
        selected = select(plugins.checks, only, skip)
        project = project_of(Path(path), options)
    except (PluginError, SelectionError, ValueError) as error:
        raise UsageError(str(error)) from error
    usable(Path(path), options)
    context = Context(project, plugins.providers, options_of(options))
    found = _analyse(context, selected, scored=options.get("scored", True), progress=options.get("progress"))
    return wrapped(selection_recorded(found, {"--only": only, "--skip": skip}))


def project_of(path: Path, options: AnalyseOptions) -> Project:
    """The project at `path` with the options' code lists and its `.emptyproof.toml`; ValueError for lists or a file
    it cannot use. Shared with the CLI, which asks this before `--list`, and `usable` after."""
    root = path.resolve()
    auxiliary, primary = list(options.get("auxiliary", ())), list(options.get("primary", ()))
    if primary and auxiliary:
        raise ValueError("--primary and --auxiliary cannot be given together")
    Selectors.parse(auxiliary, primary=primary)
    excluded = frozenset(PurePosixPath(path) for path in options.get("exclude", ()))
    return Project(root, excluded, tuple(auxiliary), primary=tuple(primary), named=read_named(root))


def usable(path: Path, options: AnalyseOptions) -> None:
    """`UsageError` when a dependency emptyproof needs is not installed, `path` is not a directory, or the local
    checks script is not in it. Shared with the CLI."""
    for required in (yaml_support, gitignore):
        if not required.available():
            raise UsageError(required.MISSING_MESSAGE)
    if not path.is_dir():
        raise UsageError(f"{path} is not a directory")
    local_checks = options.get("local_checks")
    if local_checks is not None and not (path / local_checks).is_file():
        raise UsageError(f"--local-checks {local_checks} is not a file of the project")


def options_of(options: AnalyseOptions) -> Options:
    """The extraction options, with the CLI's defaults. Shared with the CLI."""
    return Options(
        max_file_size=options.get("max_file_size", DEFAULT_MAX_FILE_SIZE),
        allow_official_tags=options.get("allow_official_tags", False),
        allow_unknown=options.get("allow_unknown", False),
        local_checks=options.get("local_checks"),
        fetch=options.get("fetch", False),
    )


def wrapped(found: internal.Analysis) -> Analysis:
    """The public handle on an internal analysis (the CLI's, or `analyse`'s)."""
    return Analysis(path=found.project, version=__version__, error=found.error, _found=found)


def selection_recorded(found: internal.Analysis, given: Mapping[str, list[str]]) -> internal.Analysis:
    """`found` with the non-empty check lists `given` among the score's command-line lists, so a report names them
    and `--compare` refuses a run that judged other checks or tiers (#935)."""
    return replace(found, score=selection_recorded_score(found.score, given))


def selection_recorded_score(scored: scoring.Score | None, given: Mapping[str, list[str]]) -> scoring.Score | None:
    """`scored` with the non-empty lists `given` among its command-line lists (see `selection_recorded`)."""
    given = {option: names for option, names in given.items() if names}
    if scored is None or not given:
        return scored
    listed = scored.scope.get(COMMAND_LINE_KEY)
    lists = {**(listed if isinstance(listed, Mapping) else {}), **given}
    return replace(scored, scope={**scored.scope, COMMAND_LINE_KEY: lists})


def results(analysis: Analysis) -> Results:
    """Every check's result, as `--format json` has them."""
    found = analysis._found
    return Results(
        version=JSON_FORMATS["results"],
        checks=tuple(_check_result(report) for report in found.reports),
        about=tuple(detail.as_dict() for detail in found.about),
        notes=tuple(note.as_dict() for note in found.notes),
    )


def score(analysis: Analysis) -> Score | None:
    """The score; None when the analysis was not scored or extraction failed."""
    scored = analysis._found.score
    if scored is None:
        return None
    return Score(
        version=SCORE_VERSION,
        percent=scored.percent,
        complete=scored.complete,
        summary=scored.summary(),
        _score=scored,
    )


def render(analysis: Analysis, format: Format = "text", *, scored: bool = False) -> str:
    """The report as `emptyproof --format FORMAT` prints it (plain text, without colour); with the score when
    `scored` is true, as `--score` gives it."""
    found = analysis._found
    if format == "json":
        return json.dumps(results_json(found, scored=scored), indent=2) + "\n"
    if format == "html":
        return html_view.render(found)
    if format == "markdown":
        return markdown(found, scored=scored)
    if format == "text":
        return text_view.render(found, scored=scored) + "\n"
    raise UsageError(f"unknown format {format!r}: one of {', '.join(FORMATS)}")


@dataclass(frozen=True, slots=True)
class Silences:
    """Every way the project silences its own checks (#974): one record for each, and the totals by the role of the
    code they reach. `as_dict()` is `--silences --format json`."""

    version: str
    silences: tuple[Silence, ...]
    # The inline silences counted by tool.
    inline: tuple[Marked, ...]
    totals: tuple[Total, ...]
    # What was not read (#975): a silence written there is not listed, so "no silences" is not known.
    incomplete: tuple[Unread, ...]

    def as_dict(self) -> dict[str, object]:
        inline, listed, unread = (
            [asdict(each) for each in found] for found in (self.inline, self.totals, self.incomplete)
        )
        found = [found.as_dict() for found in self.silences]
        return versioned("silences", found, inline=inline, totals=listed, incomplete=unread)


def silences(analysis: Analysis) -> Silences:
    """Every silence in the analysed project; none where extraction failed. Nothing is judged or scored."""
    return silences_of(analysis._found.facts)


def silences_of(facts: Facts) -> Silences:
    found = _silences(facts)
    return Silences(
        version=JSON_FORMATS["silences"],
        silences=found,
        inline=tuple(marked(found, facts)),
        totals=totals(found, facts),
        incomplete=unread(facts),
    )


def progress(stream: TextIO, *, plain: bool = False) -> contextlib.AbstractContextManager[Observer | None]:
    """What `analyse`'s `progress` takes, while it is open: the stage or check under way shown on `stream` as
    `emptyproof` shows it, when `stream` is a terminal; else None. `plain` is one line without rich. `under_way` is
    what an event starts and `finished` a finished stage's line, for a view of one's own."""
    return ProgressView(stream, plain=plain) if stream.isatty() else contextlib.nullcontext(None)


def silence_lines(place: Silence | Unread) -> tuple[str, ...]:
    """One silence by itself, then the lines under it: a configuration or CI one as the report words it, an inline
    one in the same words for its one place (the report groups those by tool); for something not read, what it is
    and what it may hide. For a view of one's own that shows them one at a time."""
    return silences_view.lines_of(place)


def render_silences(analysis: Analysis, format: Format = "text") -> str:
    """The silences as `emptyproof --silences --format FORMAT` prints them."""
    return rendered_silences(silences(analysis), format, analysis.version)


def rendered_silences(found: Silences, format: Format, version: str) -> str:
    if format == "json":
        return json.dumps(found.as_dict(), indent=2) + "\n"
    if format == "html":
        return silences_view.html(found.silences, found.inline, found.totals, found.incomplete, version)
    if format == "markdown":
        return silences_view.markdown(found.silences, found.inline, found.totals, found.incomplete)
    if format == "text":
        return silences_view.text(found.silences, found.inline, found.totals, found.incomplete)
    raise UsageError(f"unknown format {format!r}: one of {', '.join(FORMATS)}")


@dataclass(frozen=True, slots=True, kw_only=True, order=True)
class SilenceCount:
    """How many silences one tool has in one category (`inline`, `configuration`, `ci`)."""

    category: str
    tool: str
    silences: int


@dataclass(frozen=True, slots=True)
class SilenceCounts:
    """The silences counted by category and tool (#1033), for a ratchet. `as_dict()` is its JSON form, format
    `silence-counts`, which `read_silence_counts` reads back: a baseline file."""

    version: str
    counts: tuple[SilenceCount, ...]
    # What was not read (#975): silences there are not counted, so a lower count is not known to be fewer.
    incomplete: tuple[Unread, ...]

    def as_dict(self) -> dict[str, object]:
        unread = [asdict(each) for each in self.incomplete]
        return versioned("silence-counts", [asdict(each) for each in self.counts], incomplete=unread)


_CATEGORIES = (CONFIGURATION, INLINE, CI)
_PARTS = ("format", "version", "silence-counts", "incomplete")


def silence_counts(found: Silences) -> SilenceCounts:
    """`found` counted by category and tool, in the order of their names."""
    counted = Counter((each.category, each.tool) for each in found.silences)
    return _silence_counts(counted, found.incomplete)


def _silence_counts(counted: Mapping[tuple[str, str], int], incomplete: tuple[Unread, ...]) -> SilenceCounts:
    counts = (SilenceCount(category=category, tool=tool, silences=n) for (category, tool), n in counted.items())
    return SilenceCounts(version=JSON_FORMATS["silence-counts"], counts=tuple(sorted(counts)), incomplete=incomplete)


def _only(what: str, given: object, names: Iterable[str]) -> dict[str, object]:
    """`given` as an object of exactly the fields `names`; ValueError with what is wrong with it."""
    if not isinstance(given, dict):
        raise ValueError(f"{what} is no object")
    for name in names:
        if name not in given:
            raise ValueError(f"{what} lacks {name!r}")
    for name in given:
        if name not in names:
            raise ValueError(f"{what} has {name!r}, which is no part of it")
    return given


def _fields[T: (SilenceCount, Unread)](kind: type[T], what: str, given: object, number: str, least: int) -> T:
    """`given` as a `kind`, whose field `number` is a number of at least `least` and whose others are text;
    ValueError with what is wrong with it."""
    found = _only(what, given, [field.name for field in dataclasses.fields(kind)])
    for name, value in found.items():
        if name != number and not isinstance(value, str):
            raise ValueError(f"{what}'s {name!r} is no text")
    value = found[number]
    if type(value) is not int:
        raise ValueError(f"{what}'s {number!r} is no number")
    if value < least:
        raise ValueError(f"{what}'s {number!r} is below {least}")
    return kind(**found)  # type: ignore[arg-type]  # each field's type is checked above


def _count(given: object) -> SilenceCount:
    count = _fields(SilenceCount, "a count", given, "silences", 1)
    if count.category not in _CATEGORIES:
        raise ValueError(f"a count's 'category' is {count.category!r}, not one of {', '.join(_CATEGORIES)}")
    return count


def _listed(name: str, given: object) -> list[object]:
    if not isinstance(given, list):
        raise ValueError(f"its {name!r} is no list")
    return given


def _baseline(text: str) -> SilenceCounts:
    try:
        given = read_json(text)
    except RecursionError:  # nested deeper than the reader goes
        given = Unreadable(ValueError())  # pragma: no mutate (nothing reads the error)
    if not isinstance(given, dict):
        raise ValueError("not JSON" if isinstance(given, Unreadable) else "not an object")
    kind, version = "silence-counts", JSON_FORMATS["silence-counts"]
    if given.get("format") != kind:
        raise ValueError(f"its format is {given.get('format')!r}, not {kind!r}")
    if given.get("version") != version:
        raise ValueError(f"its version is {given.get('version')!r}, and this emptyproof reads {version!r}")
    found = _only("it", given, _PARTS)
    counts, unread = (_listed(name, found[name]) for name in (kind, "incomplete"))
    counted = Counter((each.category, each.tool) for each in map(_count, counts))
    if twice := [key for key, times in counted.items() if times > 1]:
        raise ValueError(f"{' '.join(twice[0])} is counted twice")
    return SilenceCounts(
        version=version,
        counts=tuple(sorted(map(_count, counts))),
        incomplete=tuple(_fields(Unread, "something not read", each, "line", 0) for each in unread),
    )


def read_silence_counts(text: str) -> SilenceCounts:
    """The counts `SilenceCounts.as_dict()` gave, from their JSON text; `UsageError` for anything else, or for
    another version of the format."""
    try:
        return _baseline(text)
    except ValueError as error:
        raise UsageError(f"not a baseline of silence counts: {error}") from error


@dataclass(frozen=True, slots=True, kw_only=True, order=True)
class Changed:
    """One count that differs from the baseline's; a category and tool that one side lacks counts 0 there."""

    category: str
    tool: str
    before: int
    now: int


@dataclass(frozen=True, slots=True)
class SilenceChanges:
    """The counts that rose above the baseline and those that fell below it."""

    rose: tuple[Changed, ...]
    fell: tuple[Changed, ...]


def _by_key(counts: SilenceCounts) -> dict[tuple[str, str], int]:
    return {(each.category, each.tool): each.silences for each in counts.counts}


def compare_silence_counts(baseline: SilenceCounts, now: SilenceCounts) -> SilenceChanges:
    """What changed since `baseline`. Each count is compared alone: one that rose is a rise whatever fell
    elsewhere. Neither side's `incomplete` is judged here: where `now` has some, a fall is not known, and where
    `baseline` has some, a rise is not."""
    before, after = _by_key(baseline), _by_key(now)
    changed = sorted(
        Changed(
            category=category, tool=tool, before=before.get((category, tool), 0), now=after.get((category, tool), 0)
        )
        for category, tool in before.keys() | after.keys()
    )
    return SilenceChanges(
        rose=tuple(each for each in changed if each.now > each.before),
        fell=tuple(each for each in changed if each.now < each.before),
    )


def lower_silence_counts(baseline: SilenceCounts, now: SilenceCounts) -> SilenceCounts:
    """`baseline` with each count that fell lowered to `now`'s, none raised, and those now 0 dropped; what was not
    read is `now`'s. Lower only where `now.incomplete` is empty: what was not read counts as fallen here."""
    after = _by_key(now)
    lowered = {key: min(count, after.get(key, 0)) for key, count in _by_key(baseline).items()}
    return _silence_counts({key: count for key, count in lowered.items() if count}, now.incomplete)


@dataclass(frozen=True, slots=True)
class CodeRoles:
    """Each source file's role and why it has it (#989). `as_dict()` is its JSON form, format `code-roles`."""

    version: str
    files: tuple[CodeRole, ...]
    # What the roles do not show (#975): files that are not listed, roles that may be others.
    incomplete: tuple[Unread, ...]

    def as_dict(self) -> dict[str, object]:
        unread = [asdict(each) for each in self.incomplete]
        return versioned("code-roles", [each.as_dict() for each in self.files], incomplete=unread)


def code_roles(analysis: Analysis) -> CodeRoles:
    """Which files are the product's, tests, examples, tooling or vendored, with what tells each role, and which an
    outside generator or the project's own wrote; none where extraction failed."""
    facts = analysis._found.facts
    return CodeRoles(version=JSON_FORMATS["code-roles"], files=_code_roles(facts), incomplete=_roles_incomplete(facts))


@dataclass(frozen=True, slots=True)
class CiCompilers:
    """Each CI job with the compilers it builds with (#990). `as_dict()` is its JSON form, format `ci-compilers`."""

    version: str
    jobs: tuple[JobCompilers, ...]
    # What the jobs do not show (#975): jobs that are not listed, commands no listed job is known to run.
    incomplete: tuple[Unread, ...]

    def as_dict(self) -> dict[str, object]:
        unread = [asdict(each) for each in self.incomplete]
        return versioned("ci-compilers", [each.as_dict() for each in self.jobs], incomplete=unread)


def ci_compilers(analysis: Analysis) -> CiCompilers:
    """The compilers CI builds with, per job: those a job names (its matrix, its toolchain setup, its commands),
    else its runner's default; none where extraction failed."""
    facts = analysis._found.facts
    return CiCompilers(
        version=JSON_FORMATS["ci-compilers"], jobs=_ci_compilers(facts), incomplete=_jobs_incomplete(facts)
    )


@dataclass(frozen=True, slots=True)
class WarningSettings:
    """Each warning flag the builds set (#991). `as_dict()` is its JSON form, format `warning-settings`."""

    version: str
    settings: tuple[WarningSetting, ...]
    # What was not read that may set a warning flag (#975): a build file's settings, and what CI runs.
    incomplete: tuple[Unread, ...]

    def as_dict(self) -> dict[str, object]:
        unread = [asdict(each) for each in self.incomplete]
        return versioned("warning-settings", [each.as_dict() for each in self.settings], incomplete=unread)


def warning_settings(analysis: Analysis) -> WarningSettings:
    """The warning flags the build files set, each with its target and the builds it applies to, and those on CI's
    command lines; none where extraction failed."""
    facts = analysis._found.facts
    return WarningSettings(
        version=JSON_FORMATS["warning-settings"],
        settings=_warning_settings(facts),
        incomplete=_warnings_incomplete(facts),
    )


@dataclass(frozen=True, slots=True)
class WarningsAsErrors:
    """Whether CI's builds fail on warnings, for each compiler (#992). `as_dict()` is its JSON form, format
    `warnings-as-errors`."""

    version: str
    compilers: tuple[CompilerErrors, ...]
    # What was not read that may set a flag (#975), as `WarningSettings.incomplete`.
    incomplete: tuple[Unread, ...]

    def as_dict(self) -> dict[str, object]:
        unread = [asdict(each) for each in self.incomplete]
        return versioned("warnings-as-errors", [each.as_dict() for each in self.compilers], incomplete=unread)


def warnings_as_errors(analysis: Analysis) -> WarningsAsErrors:
    """The warnings-as-errors question's answers, for each compiler CI builds each unit's code with, and the
    warnings a `-Wno-error=` exempts; none where extraction failed."""
    found = analysis._found
    names = (*found.structure.languages, *found.structure.formats) if found.structure else ()
    return WarningsAsErrors(
        version=JSON_FORMATS["warnings-as-errors"],
        compilers=_warnings_as_errors(names, found.facts),
        incomplete=_warnings_incomplete(found.facts),
    )


def versioned(kind: str, payload: object, **beside: object) -> dict[str, object]:
    """A JSON output tagged with its format and version, the payload under the format's name."""
    return {"format": kind, "version": JSON_FORMATS[kind], kind: payload, **beside}


def report_dicts(reports: Sequence[Report]) -> list[dict[str, object]]:
    """The reports as `--format json` prints them: each check's result and its places, with ids and detail
    locations (`core.Detail`)."""
    return [_check_result(report).as_dict() for report in reports]


def results_json(found: internal.Analysis, *, scored: bool, **beside: object) -> dict[str, object]:
    """`--format json`: results, unjudged `about` details, the notes, then the score when asked for and `beside`."""
    shown = results(wrapped(found)).as_dict()
    if scored and found.score is not None:
        shown["score"] = found.score.as_dict()
    return {**shown, **beside}


def markdown(found: internal.Analysis, *, scored: bool) -> str:
    """`--format markdown`: the optional score, the results grid, unjudged details, then the notes."""
    where = where_from(os.environ, found.git)
    shown = render_grid(list(found.reports), scored=found.score if scored else None, where=where)
    for lines in (text_view.about_lines(found), text_view.notes_lines(found)):
        if lines:
            listed = (f"- {line.strip().removeprefix('- ')}" for line in lines[1:])
            shown += "\n" + "\n".join([f"**{lines[0].removesuffix(':')}**", "", *listed]) + "\n"
    return shown


def _check_result(report: Report) -> CheckResult:
    result = report.result
    return CheckResult(
        id=check_id(report.check.name),
        check=report.check.name,
        status=str(result.status),
        message=result.message,
        details=_details(result.details),
        places=tuple(
            Place(
                id=place_id(report.check.name, place.ecosystem, place.unit, auxiliary=bool(place.auxiliary)),
                ecosystem=place.ecosystem,
                unit=place.unit,
                status=str(place.result.status),
                message=place.result.message,
                details=_details(place.result.details),
                tools=tuple(place.tools),
                auxiliary=tuple(place.auxiliary),
            )
            for place in result.places
        ),
    )


def _details(details: Sequence[str]) -> tuple[Mapping[str, object], ...]:
    return tuple(Detail.of(detail).as_dict() for detail in details)


__all__ = [
    "FORMATS",
    "AnalyseOptions",
    "Analysis",
    "Changed",
    "CheckResult",
    "CiCompilers",
    "CodeRole",
    "CodeRoles",
    "CompilerErrors",
    "ExtractionError",
    "Format",
    "JobCompilers",
    "Marked",
    "Place",
    "Progress",
    "Results",
    "Score",
    "Silence",
    "SilenceChanges",
    "SilenceCount",
    "SilenceCounts",
    "Silences",
    "Total",
    "Unread",
    "UsageError",
    "WarningSetting",
    "WarningSettings",
    "WarningsAsErrors",
    "analyse",
    "ci_compilers",
    "code_roles",
    "compare_silence_counts",
    "finished",
    "lower_silence_counts",
    "progress",
    "read_silence_counts",
    "render",
    "render_silences",
    "results",
    "score",
    "silence_counts",
    "silence_lines",
    "silences",
    "under_way",
    "warning_settings",
    "warnings_as_errors",
]
