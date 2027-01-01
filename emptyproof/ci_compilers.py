"""The compilers each CI job builds with (upstream #990), for a consumer that keeps something per compiler. Nothing
here is judged."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from typing import Any, TypedDict

from emptyproof import policy_tables
from emptyproof.build_systems.cmake.build import definitions
from emptyproof.facts import HIDES_NO_GATE, ActionStep, CiJob, Command, Facts, Unknown
from emptyproof.facts.arguments import program
from emptyproof.facts.jobs import Job
from emptyproof.platforms import detect_compilers, detect_fortran_compilers
from emptyproof.silences import Unread, unread

# What an unknown may hide that could change a job's compilers, or be a job.
_HIDES = ("jobs", "commands", "matrix", HIDES_NO_GATE)
HEURISTIC = "its commands: its configuration is not parsed"
_HIDDEN = policy_tables.load("ci_compilers")["hidden"]
_UNRESOLVED = re.compile("|".join(map(re.escape, _HIDDEN["unresolved"])))


@dataclass(frozen=True, slots=True, kw_only=True)
class JobCompilers:
    """One CI job as it runs (one combination of its matrix) and the compilers it builds with: those it names, else
    its runner's default (`runner_default`) where it builds compiled code. `job` is unique; `path` and `line` are
    where the job is written. `unread` says what of the job was not read, which may name other compilers."""

    job: str
    name: str
    provider: str
    path: str
    line: int
    os: str
    # The matrix values of this combination, by name.
    matrix: tuple[tuple[str, str], ...]
    # C and C++ compilers (`gcc`, `clang`, `msvc`, `appleclang`, `intel`, `emscripten`), then Fortran's alone.
    compilers: tuple[str, ...]
    fortran: tuple[str, ...]
    runner_default: bool
    unread: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        lists = {name: list(getattr(self, name)) for name in ("compilers", "fortran", "unread")}
        return {**asdict(self), "matrix": dict(self.matrix), **lists}


def _within(unknown: Unknown, job: CiJob) -> bool:
    """Whether what was not read is the job's: found following its commands, or written inside it."""
    inside = unknown.origin.path == job.origin.path and unknown.origin.at[: len(job.origin.at)] == job.origin.at
    # What hides jobs is no one job's, where a job is its whole file too (Travis, a configuration not parsed).
    return unknown.job == job.id or (inside and unknown.hides != "jobs")


def _unread(facts: Facts) -> tuple[dict[str, list[Unknown]], list[Unknown]]:
    """What was not read, by the job it is of, and what is no job's. A command written outside the jobs (GitLab's
    `default:`, Travis's top level) is of each job that runs it."""
    jobs = facts.of(CiJob)
    ran: dict[tuple[str, tuple[str | int, ...]], set[str]] = {}
    for command in facts.of(Command):
        ran.setdefault((command.origin.path, command.origin.at), set()).add(command.job)
    theirs: dict[str, list[Unknown]] = {job.id: [] for job in jobs}
    loose = []
    for unknown in (each for each in facts.of(Unknown) if each.hides in _HIDES):
        runs = ran.get((unknown.origin.path, unknown.origin.at), set()) if unknown.hides != "jobs" else set()
        owners = [job.id for job in jobs if job.id in runs or _within(unknown, job)]
        for owner in owners:
            theirs[owner].append(unknown)
        if not owners:
            loose.append(unknown)
    return theirs, loose


def _unresolved(name: str, value: str | None) -> Iterator[str]:
    """The note for a compiler given by `value`, if that is not resolved and names no family."""
    if value is None or not _UNRESOLVED.search(value):
        return
    if not (detect_compilers(value) or detect_fortran_compilers(value)):
        yield f"the compiler {name}: {value} is not resolved"


def _named(pairs: Iterable[tuple[str, str]], names: list[str], what: str = "{} names") -> Iterator[str]:
    for name, value in pairs:
        if name in names:
            yield from _unresolved(what.format(name), value)


def files_not_read(argv: tuple[str, ...]) -> Iterator[dict[str, Any]]:
    """The rows of `hidden.files` for the files the command names that set how it builds and are not read."""
    for each in _HIDDEN["files"]:
        if program(argv) != each["program"] or set(each.get("unless", ())) & set(argv):
            continue
        options = any(word.partition("=")[0] in each.get("options", ()) for word in argv)
        options = options or any(word.startswith(tuple(each.get("attached", ()))) for word in argv)
        if options or set(each.get("defines", ())) & definitions(argv).keys():
            yield each


def _command(command: Command) -> Iterator[str]:
    argv = command.argv
    yield from (each["note"] for each in files_not_read(argv))
    if program(argv) == "cmake":
        yield from _named(definitions(argv).items(), _HIDDEN["cmake_variables"])
    elif program(argv) in _HIDDEN["assigning"]:
        yield from _named((word.partition("=")[::2] for word in argv[1:]), _HIDDEN["variables"])
    yield from _named(command.env.items(), _HIDDEN["variables"])


def _hidden(job: CiJob, steps: Iterable[ActionStep], commands: Iterable[Command]) -> Iterator[str]:
    """Where the job sets a compiler that its facts do not show: its environment, its image, its setup actions'
    inputs, then each command."""
    yield from _named(job.env.items(), _HIDDEN["variables"])
    yield from _unresolved("its image has", job.image)
    for step in steps:
        yield from _named(step.inputs.items(), _HIDDEN["inputs"], f"the input {{}} of {step.uses} names")
    for command in commands:
        yield from _command(command)


def _by_job[T: (Command, ActionStep)](facts: Facts, kind: type[T]) -> dict[str, list[T]]:
    found: dict[str, list[T]] = {}
    for each in facts.of(kind):
        found.setdefault(each.job, []).append(each)
    return found


def _listed(facts: Facts) -> list[tuple[CiJob, Job | None, tuple[str, ...]]]:
    """The CI jobs to list, each with what it builds with (None for one that is not seen to build the project) and
    what of it was not read: those that build the project, and those with something not read, which may."""
    builds = {each.job: each for each in facts.of(Job)}
    theirs, _ = _unread(facts)
    steps, commands = _by_job(facts, ActionStep), _by_job(facts, Command)
    found = []
    for job in facts.of(CiJob):
        hidden = _hidden(job, steps.get(job.id, ()), commands.get(job.id, ()))
        notes = dict.fromkeys((*hidden, *(f"{each.subject}: {each.reason}" for each in theirs[job.id])))
        if job.id in builds or notes:
            found.append((job, builds.get(job.id), (*((HEURISTIC,) if job.heuristic else ()), *notes)))
    return found


class _BuiltWith(TypedDict):
    compilers: tuple[str, ...]
    fortran: tuple[str, ...]
    runner_default: bool


def _built_with(builds: Job | None) -> _BuiltWith:
    """A job's compilers, in one order; none for a job that is not seen to build the project."""
    named = (builds.compilers, builds.fortran_compilers) if builds else ((), ())
    compilers, fortran = (tuple(sorted(each)) for each in named)
    return {"compilers": compilers, "fortran": fortran, "runner_default": bool(builds and builds.default_compiler)}


def ci_compilers(facts: Facts) -> tuple[JobCompilers, ...]:
    """Each CI job that builds the project, or may, with its compilers, in the order of the files and of the jobs
    in them."""
    return tuple(
        JobCompilers(
            job=job.id,
            name=job.name,
            provider=job.provider,
            path=job.origin.path,
            line=job.origin.span.line if job.origin.span else 0,
            os=job.os,
            matrix=tuple(sorted(job.matrix.items())),
            **_built_with(builds),
            unread=notes,
        )
        for job, builds, notes in _listed(facts)
    )


def incomplete(facts: Facts) -> tuple[Unread, ...]:
    """What was not read that is no job's: jobs that are not listed, and commands no job is known to run."""
    return unread(Facts(_unread(facts)[1]))
