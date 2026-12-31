"""Dependency management policy: dependencies are declared for a package manager and locked where a lock is asked."""

from __future__ import annotations

from dataclasses import replace

from emptyproof import policy_tables
from emptyproof.core import Detail, Result, Status, itemized, status_of, worst
from emptyproof.policy import either, nothing_declared, skipped_or_unknown, unknown
from emptyproof.policy import files as files_listed
from emptyproof.questions.dependencies import DependencyAnswer, Fetch
from emptyproof.words import together

_PINS = policy_tables.load("fetches")["pins"]
_SHORT: dict[str, str] = policy_tables.load("fetches")["short"]
_ASKS = "how the fetched dependencies are pinned"
PIN_HINT = "pin each to a full commit SHA, or to an archive with its content hash, and name the version in a comment"


def _declared(answer: DependencyAnswer) -> str:
    return f"dependencies are declared in {files_listed(answer.manifests())} ({', '.join(answer.managers())})"


def judge_dependencies(answer: DependencyAnswer, *, allow_unknown: bool) -> Result:
    """Skip a unit that declares nothing; pass when declared and locked (or no lock asked); not locked warns."""
    settled = skipped_or_unknown(
        answer.answer,
        answer.unknowns,
        impossible=f"no known package manager resolves {answer.language} dependencies",
        asks="whether the dependencies are managed and locked",
        allow_unknown=allow_unknown,
    )
    if settled is not None:
        return settled
    if not answer.declared:
        suggested = either(answer.suggested)
        hint = f"if the project has dependencies, consider a dependency manager: {suggested}"
        return nothing_declared(*((hint,) if answer.suggested else ()))
    return _pinned(_locked(answer), answer.fetched, lock_required=answer.lock_required, allow_unknown=allow_unknown)


def _locked(answer: DependencyAnswer) -> Result:
    """Declared dependencies pass when locked, or when no lock is asked; not locked warns."""
    if not answer.lock_required:
        return Result.passed(_declared(answer))
    if answer.locked:
        return Result.passed(f"{_declared(answer)} and locked in {files_listed(answer.locked)}")
    return Result.warned(f"{_declared(answer)} but not locked", *answer.lock_hints, cause="core-only")


def judge_fetches(fetched: tuple[Fetch, ...], *, allow_unknown: bool) -> Result | None:
    """What the repository itself fetches (pre-commit hooks, dev container features, submodules), each a line on the
    pin scale; None when it fetches nothing."""
    if not fetched:
        return None
    kinds = together(sorted({found.manager for found in fetched}))
    result = _pinned(Result.passed(f"the repository fetches {kinds}"), fetched, allow_unknown=allow_unknown)
    return result.noted(*(found.note for found in fetched if found.note))


def _pinned(result: Result, fetches: tuple[Fetch, ...], *, lock_required: bool = False, allow_unknown: bool) -> Result:
    """`result` with a line for each dependency fetched outside a registry (#985), on the scale action-pinning has:
    the worst line gives the status, their mean fills the slot. Where a lock is asked, it is a line too."""
    fetched = [(found, _PINS[found.pin]["cause"]) for found in fetches]
    judged = [(found, cause) for found, cause in fetched if not (allow_unknown and cause == "unknown")]
    if not judged:
        return result
    causes = [(cause,) if cause else () for _, cause in judged]
    lines = itemized((*causes, *((result.causes,) if lock_required else ())))
    status = worst((result.status, *map(status_of, causes)))
    if status is result.status and not any(causes):
        return replace(result, lines=lines)
    return replace(_short(result, judged, status), lines=lines)


def _short(result: Result, judged: list[tuple[Fetch, str]], status: Status) -> Result:
    """`result` at `status`, saying which of the fetched dependencies fall short of a pin: the worst first."""
    details = [
        Detail.at(f"{found.origin.path}: {found.shown} {_PINS[found.pin]['said']}", found.origin)
        for wanted in _SHORT
        for found, cause in judged
        if cause == wanted
    ]
    hints = dict.fromkeys(_PINS[found.pin].get("hint", PIN_HINT) for found, cause in judged if cause)
    if status is Status.UNKNOWN:
        because = next(_PINS[found.pin]["because"] for found, cause in judged if cause == "unknown")
        return unknown(_ASKS, (), *details, *result.details, *hints, because=because)
    message = f"{result.message}; of the {len(judged)} fetched, {_counts([cause for _, cause in judged])}"
    made = Result.warned if status is Status.WARN else Result.failed
    return made(message, *details, *result.details, *hints, **_cause(status))


def _cause(status: Status) -> dict[str, str]:
    return {"cause": "core-only"} if status is Status.WARN else {}


def _counts(causes: list[str]) -> str:
    """`1 is not pinned and 2 are loosely pinned`: how many of the fetched dependencies fall short, and how."""
    found = [(causes.count(cause), said) for cause, said in _SHORT.items()]
    return " and ".join(f"{count} {'is' if count == 1 else 'are'} {said}" for count, said in found if count)


__all__ = ["PIN_HINT", "judge_dependencies", "judge_fetches"]
