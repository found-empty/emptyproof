"""Dependency audit policy: CI checks dependencies for known vulnerabilities, wherever some are declared."""

from __future__ import annotations

import posixpath

from emptyproof.core import Result, Status
from emptyproof.facts.audit import RUNS
from emptyproof.policy import nothing_declared, unknown
from emptyproof.policy.tooling import required
from emptyproof.questions import Answer
from emptyproof.questions.audit import AuditAnswer
from emptyproof.words import together

_ASKS = "whether CI audits the dependencies"
_audited = required(
    level=RUNS,
    impossible="no known tool audits the dependencies of {language}",
    passed="CI audits the dependencies with {tools}",
    asks=_ASKS,
    missing="no dependency vulnerability audit found in what CI runs",
)


def judge_audit(answer: AuditAnswer, *, allow_unknown: bool) -> Result:
    """Skip a unit that declares no dependencies; else pass when CI audits them, and fail when it does not. Unknown
    where the unit's only manifests could not be read and no audit is found."""
    if answer.none_declared:
        return nothing_declared(so="audit")
    if answer.unreadable and answer.answer is not Answer.YES:
        # Nothing read declares a dependency, so nothing shows an audit is missing (#1022).
        return nothing_declared(so="audit") if allow_unknown else unknown(_ASKS, (*answer.unreadable, *answer.unknowns))
    if answer.unread:
        return Result.skipped(
            f"dependencies are declared only with {together(answer.unread)}, which no known auditor reads"
        )
    result = _audited(answer, allow_unknown=allow_unknown)
    if not answer.unlocked:
        return result
    hints = tuple(
        f"commit {lock} (`{command}`): the auditors read it, not {posixpath.basename(path)}"
        for _, lock, command, path in answer.unlocked
    )
    if result.status is not Status.PASS:
        return result.with_details(*hints)
    managers = together(manager for manager, *_ in answer.unlocked)
    return Result.failed(f"no auditor CI runs reads what {managers} declares", *hints)


__all__ = ["judge_audit"]
