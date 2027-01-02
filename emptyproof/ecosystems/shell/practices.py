"""The shells' warnings-as-errors: shellcheck fails on any finding, so it treats warnings as errors; PSScriptAnalyzer
does with `-EnableExit`. Their `compiler-warnings` is strict mode (`shell/strict.py`)."""

from __future__ import annotations

import re

from emptyproof.ecosystems.shell import POWERSHELL_ONLY, SHELL_ONLY
from emptyproof.facts.practices import Requirement, always, errors_practice

SHELLCHECK_FAILS = Requirement(name="shellcheck, which fails on any finding", tools=("shellcheck",), every_finding=True)
PSSCRIPTANALYZER_FAILS = Requirement(
    name="Invoke-ScriptAnalyzer -EnableExit",
    runs=re.compile(r"(?i)\bInvoke-ScriptAnalyzer\b.*\s-EnableExit\b"),
    hints=("-EnableExit", "-enableexit"),
)

SHELL_WARNINGS_AS_ERRORS = errors_practice(
    SHELL_ONLY,
    always(SHELLCHECK_FAILS),
    searched="CI configuration",
    hint="run shellcheck in CI: it fails on any finding",
)
POWERSHELL_WARNINGS_AS_ERRORS = errors_practice(
    POWERSHELL_ONLY,
    always(PSSCRIPTANALYZER_FAILS),
    searched="CI configuration",
    hint="give Invoke-ScriptAnalyzer -EnableExit, so that a finding fails the job",
)
