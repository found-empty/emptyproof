"""The warning flags a project's builds set (upstream #991): in its build files, each with its target and the builds
it applies to, and in CI, where it reaches a compiler. For a consumer that keeps a set of warnings per compiler.
Nothing here is judged."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass

from emptyproof import policy_tables
from emptyproof.build_systems.meson import IMPLIED
from emptyproof.ci_compilers import files_not_read
from emptyproof.facts import CiJob, Command, Fact, Facts, Unknown, resolved
from emptyproof.facts.arguments import program
from emptyproof.facts.build import Applies, CompilerOption
from emptyproof.facts.conditions import DIMENSIONS
from emptyproof.facts.jobs import Job
from emptyproof.silences import Unread, line_of, unread

_TABLE = policy_tables.load("warning_settings")
BUILD_FILE, CI = "build-file", "ci"
_SHELL = "SHELL:"
UNRESOLVED = "not resolved: it may be any flag"
UNREACHED = "the targets it reaches are not worked out"


@dataclass(frozen=True, slots=True, kw_only=True)
class WarningSetting:
    """One warning flag where it is set: in a build file (`source` `build-file`) for `target` (None: every target of
    the file and those below), or in the CI job `job` (`source` `ci`): on a command line that reaches a compiler
    or hands a build tool flags, or in the environment of a step or of the job, then on the job's line. A build
    setting that stands for flags (Meson's `warning_level`) is listed as the flags it passes.

    The builds it applies to, each empty where any: `compilers`, `platforms`, `configurations` and `languages`.
    `other` among them stands for every compiler or platform emptyproof does not tell apart.
    `requires` are the switches that must hold for it, as the build file names them (`NOT` before one that must be
    off): whether they hold is not decided here. `targets` are those the build applies it to. `unread` says what of
    it is not known."""

    flag: str
    source: str
    path: str
    line: int
    build_system: str
    target: str | None
    targets: tuple[str, ...]
    job: str
    compilers: tuple[str, ...]
    platforms: tuple[str, ...]
    configurations: tuple[str, ...]
    languages: tuple[str, ...]
    requires: tuple[str, ...]
    unread: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        return {name: list(value) if isinstance(value, tuple) else value for name, value in asdict(self).items()}


_FLAG = re.compile("|".join(_TABLE["flags"]))
_CI = _TABLE["ci"]
_COMPILER = re.compile(_CI["compilers"])
# How a word of a command hands flags to the build: the programs it is given to, its pattern, what splits them, and
# the languages whose builds take them.
_ASSIGNED = tuple(
    (
        frozenset(each["programs"]),
        re.compile(each["pattern"], re.DOTALL),
        re.compile(each.get("split", r"\s+")),
        tuple(each.get("languages", ())),
    )
    for each in _CI["assigned"]
)
# The settings that stand for flags: the programs, the pattern, and the setting with its value (None: the group's).
_STANDS_FOR = tuple(
    (frozenset(each["programs"]), re.compile(each["pattern"]), each["setting"], each.get("value"))
    for each in _CI["stands_for"]
)
# The settings that turn the build's own warnings-as-errors setting off: the programs and the pattern.
_TURNS_OFF = tuple((frozenset(each["programs"]), re.compile(each["pattern"])) for each in _CI["turns_off"])
_BUILD_SYSTEMS = frozenset(_TABLE["build_systems"])
NOT_READ = "it is not read: it may set any flag"


def is_warning_flag(option: str) -> bool:
    """Whether a compiler option sets, lowers or raises warnings (policy/warning_settings.toml)."""
    return _FLAG.fullmatch(option) is not None


def _applies(applies: Applies) -> dict[str, tuple[str, ...]]:
    """The builds `applies` allows, by dimension, none where any; and the switches it requires."""
    allowed = {name: getattr(applies, name) for name in DIMENSIONS}
    found = {name: () if values is None else tuple(sorted(values)) for name, values in allowed.items()}
    return {**found, "requires": tuple(sorted(applies.requires))}


def _flags(option: str) -> tuple[str, ...]:
    """The flags an option of a build file holds: itself, or each word of CMake's `SHELL:` form."""
    return tuple(option.removeprefix(_SHELL).split()) if option.startswith(_SHELL) else (option,)


def _in_build_files(facts: Facts) -> Iterator[WarningSetting]:
    for fact in facts.of(CompilerOption):
        for flag in () if fact.linking else _flags(fact.option):
            unresolved = "$" in flag
            if not (unresolved or is_warning_flag(flag)):
                continue
            notes = ((UNRESOLVED,) if unresolved else ()) + ((UNREACHED,) if fact.reaches is None else ())
            yield WarningSetting(
                flag=flag,
                source=BUILD_FILE,
                path=fact.origin.path,
                line=line_of(fact),
                build_system=fact.build_system,
                target=fact.target,
                targets=tuple(sorted(fact.reaches or ())),
                job="",
                **_applies(fact.applies),
                unread=notes,
            )


def _handed(argv: tuple[str, ...]) -> Iterator[tuple[str, tuple[str, ...]]]:
    """The words of a command that reach a compiler, each with the languages whose builds take it (none: any): a
    compiler's own arguments, and the flags a word hands the build (`make CFLAGS=…`, `-DCMAKE_CXX_FLAGS=…`)."""
    name = program(argv)
    if _COMPILER.fullmatch(name):
        yield from ((word, ()) for word in argv[1:])
    for programs, pattern, split, languages in _ASSIGNED:
        for word in argv if name in programs else ():
            if found := pattern.match(word):
                yield from ((flag, languages) for flag in split.split(found[1]))


def _stood_for(argv: tuple[str, ...], compilers: frozenset[str]) -> Iterator[tuple[str, tuple[str, ...]]]:
    """The flags a command's settings stand for (`-DCMAKE_COMPILE_WARNING_AS_ERROR=ON`, `meson --werror`), each
    with the job's compilers it is passed to."""
    name, line = program(argv), " ".join(argv)
    for programs, pattern, setting, value in _STANDS_FOR:
        for found in pattern.finditer(line) if name in programs else ():
            for theirs, flags in IMPLIED.get((setting, value or found[1]), ()):
                if passed := tuple(sorted(compilers & theirs)):
                    yield from ((flag, passed) for flag in flags)


@dataclass(frozen=True, slots=True)
class _In:
    """Where in CI a flag is set: the fact it is written on and its job, with the compilers and languages it is
    for."""

    at: Fact
    job: Job
    compilers: tuple[str, ...]
    languages: tuple[str, ...] = ()


def _ci_setting(flag: str, where: _In) -> WarningSetting:
    return WarningSetting(
        flag=flag,
        source=CI,
        path=where.at.origin.path,
        line=line_of(where.at),
        build_system="",
        target=None,
        targets=(),
        job=where.job.job,
        compilers=where.compilers,
        platforms=(where.job.os,),
        configurations=(),
        languages=where.languages,
        requires=(),
        unread=(),
    )


def _building(facts: Facts) -> Iterator[tuple[CiJob, Job, list[Command]]]:
    """The CI jobs that build compiled code, each with its commands."""
    builds = {each.job: each for each in facts.of(Job)}
    commands: dict[str, list[Command]] = {job: [] for job in builds}
    for command in facts.of(Command):
        commands.setdefault(command.job, []).append(command)
    for job in facts.of(CiJob):
        if job.id in builds:
            yield job, builds[job.id], commands[job.id]


def _flag_variables(environment: Mapping[str, str]) -> list[tuple[str, str]]:
    return [(name, value) for name, value in environment.items() if name in _CI["variables"]]


def _of_variables(variables: Iterable[tuple[str, str]]) -> Iterator[tuple[str, tuple[str, ...]]]:
    """The words of flag variables, each with the languages whose builds take the variable."""
    for name, value in variables:
        yield from ((word, tuple(_CI["variables"][name])) for word in value.split())


def _in_job(job: CiJob, builds: Job, commands: Iterable[Command]) -> Iterator[WarningSetting]:
    """A job's flags: those of its own environment on its line, then each command's on its line. A variable of a
    step's environment is read once, where the job first has that value: the commands of a script the step runs
    carry it too."""
    compilers = tuple(sorted(builds.compilers))
    seen = set(_flag_variables(job.env))
    for word, languages in _of_variables(sorted(seen)):
        if is_warning_flag(word):
            yield _ci_setting(word, _In(job, builds, compilers, languages))
    for command in commands:
        argv = resolved(command)
        fresh = [each for each in _flag_variables(command.env) if each not in seen]
        seen.update(fresh)
        for word, languages in (*_handed(argv), *_of_variables(fresh)):
            if is_warning_flag(word):
                yield _ci_setting(word, _In(command, builds, compilers, languages))
        for flag, theirs in _stood_for(argv, builds.compilers):
            yield _ci_setting(flag, _In(command, builds, theirs))


def _in_ci(facts: Facts) -> Iterator[WarningSetting]:
    """The warning flags that reach a compiler in the CI jobs that build compiled code, each with its job's OS and
    the compilers the job builds with."""
    for job, builds, commands in _building(facts):
        yield from _in_job(job, builds, commands)


def turned_off(facts: Facts) -> Iterator[tuple[str, str, int]]:
    """Where CI turns the build's own warnings-as-errors setting off (`-DCMAKE_COMPILE_WARNING_AS_ERROR=OFF`): the
    job, with the path and line of the command."""
    for command in facts.of(Command):
        argv = resolved(command)
        name, line = program(argv), " ".join(argv)
        if any(name in programs and pattern.search(line) for programs, pattern in _TURNS_OFF):
            yield command.job, command.origin.path, line_of(command)


def _files_not_read(facts: Facts) -> Iterator[Unread]:
    """The files CI's builds are handed that may set flags and are not read for them (a toolchain file)."""
    for _job, _builds, commands in _building(facts):
        for command in commands:
            argv = resolved(command)
            for each in files_not_read(argv):
                yield Unread(
                    path=command.origin.path,
                    line=line_of(command),
                    subject=f"the {each['file']} of `{program(argv)}`",
                    reason=each.get("flags", NOT_READ),
                    hides="settings",
                )


def warning_settings(facts: Facts) -> tuple[WarningSetting, ...]:
    """Every warning flag the build files and CI's command lines set, build files first, each once."""
    return tuple(dict.fromkeys((*_in_build_files(facts), *_in_ci(facts))))


def _may_set_flags(unknown: Unknown) -> bool:
    """Whether what was not read may set a flag: what CI runs, and the settings of a build system's files (not a
    tool's own, such as a linter's)."""
    return unknown.hides != "settings" or not unknown.tools or bool(_BUILD_SYSTEMS.intersection(unknown.tools))


def incomplete(facts: Facts) -> tuple[Unread, ...]:
    """What was not read that may set a warning flag: a build file's settings, what CI runs, and the files CI hands
    its builds."""
    unknown = unread(Facts(each for each in facts.of(Unknown) if _may_set_flags(each)))
    return tuple(dict.fromkeys((*unknown, *_files_not_read(facts))))
