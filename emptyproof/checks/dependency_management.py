"""Dependencies come from a package manager and are locked, rather than copied into the repository."""

from __future__ import annotations

import re
from dataclasses import replace
from functools import partial
from pathlib import PurePosixPath

from emptyproof import policy_tables
from emptyproof.core import Check, Context, Placed, Result, Status, merged, relined, scaled, worst
from emptyproof.facts.dependencies import known_package_managers
from emptyproof.facts.roles import VENDOR_DIRECTORIES
from emptyproof.facts.submodules import GITMODULES, submodules
from emptyproof.facts.tools import within
from emptyproof.judging import answered_check
from emptyproof.named import FILE_NAME
from emptyproof.policy.dependencies import judge_dependencies, judge_fetches
from emptyproof.questions.dependencies import dependency_management as dependency_answers
from emptyproof.questions.dependencies import repository_fetches

VENDOR_HINT = "fetch third-party code with the ecosystem's package manager instead of committing a copy of it"


def _languages() -> frozenset[str]:
    return frozenset().union(*(manager.languages for manager in known_package_managers()))


def _vendored(context: Context) -> list[str]:
    """Top-level directories of committed third-party code, and what the repository file names vendored; package
    manager output and what submodules fetch are not."""
    outputs = {output for manager in known_package_managers() for output in manager.vendor_outputs}
    fetched = _fetched_as_submodules(context)
    committed = [path for path in context.tracked_files if not any(within(path, found) for found in fetched)]
    top_level = {path.partition("/")[0] for path in committed if "/" in path}
    generated = {PurePosixPath(output).parts[0] for output in outputs if context.committed(output)}
    vendored = [
        f"{name}/"
        for name in VENDOR_DIRECTORIES
        if name in top_level and name not in generated and _holds_code(committed, name)
    ]
    return [*vendored, *(f"{path} ({FILE_NAME})" for path in context.project.named.vendored)]


# Non-code files third-party code ships with.
_NOTICES = re.compile(r"(?:LICEN[CS]E|COPYING|NOTICE|README|AUTHORS|PATENTS)(?:[-._].*)?", re.IGNORECASE)


def _holds_code(committed: list[str], directory: str) -> bool:
    """Whether a vendor directory holds more than license, readme and similar notices."""
    inside = (path for path in committed if path.startswith(f"{directory}/"))
    return any(not _NOTICES.fullmatch(PurePosixPath(path).name) for path in inside)


def _fetched_as_submodules(context: Context) -> tuple[str, ...]:
    """Where submodules are checked out: what is there is fetched, not committed (#985)."""
    if not context.project.exists(GITMODULES):
        return ()
    return tuple(submodule.path for submodule in submodules(context.project.read_text(GITMODULES)))


# The place of what the repository itself fetches, beside the units' places.
REPOSITORY = "the repository"


_SHARE: float = policy_tables.load("fetches")["repository"]["share"]


def _beside(result: Result, fetched: Result) -> Result:
    """The units' `result` and what the repository itself `fetched`, each its share of the lines (#985): the worst
    status wins. Where no unit declares a dependency, the repository's alone."""
    place = Placed(ecosystem=REPOSITORY, unit=".", result=fetched)
    if result.status is Status.SKIP:
        return replace(fetched, places=(*result.places, place))
    both = (result, fetched)
    status = worst(found.status for found in both)
    lines = merged(scaled(result.histogram, 1 - _SHARE), scaled(fetched.histogram, _SHARE))
    causes = next(found.causes for found in both if found.status is status)
    message = f"{result.message}; {fetched.message}"
    judged = relined(result, lines, status=status, message=message, causes=causes)
    details = tuple(dict.fromkeys((*result.details, *fetched.details)))
    return replace(judged, details=details, places=(*result.places, place)).noted(*fetched.notes)


# The place of committed third-party code, beside the units' places.
VENDORED_CODE = "vendored code"


def _vendored_run(managed: Check, context: Context) -> Result:
    """`managed`'s result, a warning when third-party code is committed."""
    result = managed.run(context)
    fetched = judge_fetches(repository_fetches(context.facts), allow_unknown=context.options.allow_unknown)
    if fetched is not None:
        result = _beside(result, fetched)
    # An unknown answer stays unknown, whatever is vendored.
    if not (vendored := _vendored(context)) or result.status is Status.UNKNOWN:
        return result
    # Vendored code makes a passing judgement a warning, in a place of its own beside the units' (#911); a failing one
    # (a fetched dependency that is not pinned, #985) stays a failure, and says so too.
    committed = f"third-party code is committed ({', '.join(vendored)})"
    if result.status is Status.FAIL:
        warned = replace(result, message=f"{committed}; {result.message}", details=(*result.details, VENDOR_HINT))
    else:
        warned = Result.warned(f"{committed}; {result.message}", *result.details, VENDOR_HINT, cause="core-only")
    if not result.places:
        return warned
    place = Placed(ecosystem=VENDORED_CODE, unit=".", result=Result.warned(committed, VENDOR_HINT, cause="core-only"))
    return replace(warned, places=(*result.places, place))


_MANAGED = answered_check(
    name="dependency-management",
    description="Dependencies come from a package manager (CPM, vcpkg, uv, Cargo) and are locked, not vendored",
    languages=_languages,
    answers=dependency_answers,
    judge=judge_dependencies,
)
# The answered check, also warning about committed third-party code.
dependency_management = replace(_MANAGED, run=partial(_vendored_run, _MANAGED))
del _MANAGED  # one check of this name: discovery takes every check of the module
