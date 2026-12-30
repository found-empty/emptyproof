"""Dependency management policy: dependencies are declared for a package manager and locked where a lock is asked."""

from __future__ import annotations

from emptyproof.core import Result
from emptyproof.policy import either, nothing_declared, skipped_or_unknown
from emptyproof.policy import files as files_listed
from emptyproof.questions.dependencies import DependencyAnswer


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
    if not answer.lock_required:
        return Result.passed(_declared(answer))
    if answer.locked:
        return Result.passed(f"{_declared(answer)} and locked in {files_listed(answer.locked)}")
    return Result.warned(f"{_declared(answer)} but not locked", *answer.lock_hints, cause="core-only")


__all__ = ["judge_dependencies"]
