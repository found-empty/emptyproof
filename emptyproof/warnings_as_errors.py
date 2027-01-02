"""Whether CI's builds fail on warnings, for each compiler (upstream #992): the warnings-as-errors question's
answers, as a consumer that holds warnings as errors needs them. The question finds a flag anywhere in CI for
every compiler: here an answer is not known where the flag may be another compiler's, or may be undone."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass

from emptyproof import policy_tables
from emptyproof.facts import Facts
from emptyproof.facts.axes import known_axes
from emptyproof.facts.jobs import Job
from emptyproof.facts.practices import Requirement, ci_jobs_meeting, holds_in
from emptyproof.questions.practices import Compiled, PracticeAnswer, error_answers
from emptyproof.warning_settings import WarningSetting, turned_off, warning_settings

YES, NO, UNKNOWN = "yes", "no", "unknown"
_TABLE = policy_tables.load("warning_settings")
# How the question says a flag is found in CI (`emptyproof.facts.practices`).
_IN_CI = "CI ("


@dataclass(frozen=True, slots=True, kw_only=True)
class CompilerErrors:
    """For one compiler CI builds a unit's code of a language with: whether warnings fail its builds (`enforced`:
    `yes`, `no`, or `unknown` where something not read may hold the flag or a flag found may not hold for this
    compiler), `by` which flags and where each is set, else the flags `missing`. `compiler` is None where the
    language has none to tell apart; it is GCC where CI names none, as the check judges.

    `exempt` are the warnings a `-Wno-error=` keeps from failing a build of this compiler and language somewhere.
    `switched_off` are the flags found behind a switch no CI build sets. `unread` says what was not read, or is
    not decided, that may change the answer."""

    language: str
    unit: str
    compiler: str | None
    enforced: str
    by: tuple[tuple[str, tuple[str, ...]], ...]
    missing: tuple[str, ...]
    exempt: tuple[str, ...]
    switched_off: tuple[str, ...]
    unread: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        lists = {name: list(getattr(self, name)) for name in ("missing", "exempt", "switched_off", "unread")}
        by = [{"flag": flag, "where": list(where)} for flag, where in self.by]
        return {**asdict(self), "by": by, **lists}


def _applying(settings: Iterable[WarningSetting], language: str, compiler: str) -> Iterator[WarningSetting]:
    """The settings that may apply to a build of `language` with `compiler`."""
    for each in settings:
        if (not each.compilers or compiler in each.compilers) and (not each.languages or language in each.languages):
            yield each


def _exempt(applying: Iterable[WarningSetting]) -> tuple[str, ...]:
    """The warnings those settings' `-Wno-error=` flags exempt, each once, in order."""
    found = (
        each.flag.removeprefix(start) for each in applying for start in _TABLE["exempts"] if each.flag.startswith(start)
    )
    return tuple(sorted(set(found)))


def _job_compilers(language: str, facts: Facts) -> dict[str, frozenset[str]]:
    """The compilers each CI job builds the language with."""
    axes = [axis for axis in known_axes() if language in axis.languages]
    return {
        job.job: frozenset(
            compiler
            for axis in axes
            for compiler in axis.toolchains(job, facts)  # pragma: no mutate (no compiler axis reads the facts)
        )
        for job in facts.of(Job)
    }


def _held(where: Iterable[str], requirement: Requirement, alone: frozenset[str], asked: _Asked) -> bool:
    """Whether a flag found at `where` is this compiler's: a build file sets it behind no switch, or a job that
    builds with this compiler alone has it in CI or turns its switch on."""
    compiler, facts = asked.compiled.compiler, asked.facts
    if alone & ci_jobs_meeting(requirement, facts):
        return True
    # The requirement is this compiler's flag: what is found for it is the same whichever compiler is asked of.
    evidence = requirement.found(facts, compiler)  # pragma: no mutate
    behind = {str(each): each for each in evidence if each.requires}
    return any(
        place not in behind or any(holds_in(behind[place], facts, job) for job in alone)
        for place in where
        if not place.startswith(_IN_CI)
    )


def _elsewhere(asked: _Asked) -> Iterator[str]:
    """The question finds a flag anywhere in CI, or behind a switch some CI build turns on, for every compiler.
    Where CI builds with several, such a flag is this compiler's where a job that builds with it alone has it; else
    it is not known."""
    answer, compiled, facts = asked.answer, asked.compiled, asked.facts
    if len(answer.compiled) == 1:
        return
    compiler = compiled.compiler
    # The question's requirements are the compiler's flags: the facts do not change them.
    named = {each.name: each for each in answer.practice.requirements(facts, compiler)}  # pragma: no mutate
    alone = frozenset(job for job, theirs in _job_compilers(answer.language, facts).items() if theirs == {compiler})
    for flag, where in compiled.found:
        if not _held(where, named[flag], alone, asked):
            how = (
                "found in CI, not in a job"
                if all(place.startswith(_IN_CI) for place in where)
                else "behind a build switch or preset, not seen on in a job"
            )
            yield (f"{flag} is {how} that builds with {compiler} alone: whether its builds have it is not known")


def _undone(applying: Iterable[WarningSetting], asked: _Asked) -> Iterator[str]:
    """A flag that makes every warning a warning again is set too, or CI turns the build's own setting off in a job
    that builds with this compiler."""
    for each in applying:
        if each.flag in _TABLE["undoes"]:
            yield f"{each.flag} is also set ({each.path}:{each.line}): which of them holds is not decided"
    builds = _job_compilers(asked.answer.language, asked.facts)
    mine = {job for job, theirs in builds.items() if asked.compiled.compiler in theirs}
    for job, path, line in turned_off(asked.facts):
        if job in mine:
            yield (
                f"CI turns the build's warnings-as-errors setting off ({path}:{line}): "
                "a flag that setting adds is not passed there"
            )


@dataclass(frozen=True, slots=True)
class _Asked:
    """One compiler's answer being narrowed, with the facts it is read from."""

    answer: PracticeAnswer
    compiled: Compiled
    facts: Facts


@dataclass(frozen=True, slots=True)
class _Read:
    """What the answers are narrowed by: the facts, and the warning settings they give."""

    facts: Facts
    settings: tuple[WarningSetting, ...]


def _of(answer: PracticeAnswer, compiled: Compiled, read: _Read) -> CompilerErrors:
    compiler = compiled.compiler
    applying = () if compiler is None else tuple(_applying(read.settings, answer.language, compiler))
    # Why a flag the question found may not hold for this compiler.
    asked = _Asked(answer, compiled, read.facts)
    doubts = (*_elsewhere(asked), *_undone(applying, asked)) if compiled.found else ()
    unread = tuple(dict.fromkeys((*answer.unknowns, *answer.unsettled, *doubts)))
    return CompilerErrors(
        language=answer.language,
        unit=answer.unit,
        compiler=compiler,
        enforced=YES if compiled.found and not doubts else UNKNOWN if compiled.found or unread else NO,
        by=compiled.found,
        missing=compiled.missing,
        exempt=_exempt(applying),
        switched_off=tuple(
            f"{flag} in {where}, with {' '.join(definitions)}" for flag, where, definitions in answer.switched_off
        ),
        unread=unread,
    )


def warnings_as_errors(names: Iterable[str], facts: Facts) -> tuple[CompilerErrors, ...]:
    """Each compiler's answer for each unit of each of the project's languages and formats (`names`) the question
    is asked of."""
    read = _Read(facts, warning_settings(facts))
    return tuple(
        _of(answer, compiled, read)
        for name in sorted(set(names))
        for answer in error_answers(name, facts).units
        for compiled in answer.compiled
    )
