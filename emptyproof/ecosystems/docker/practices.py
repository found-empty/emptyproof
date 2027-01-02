"""Docker's practices: a Dockerfile linter stands in for compiler warnings. hadolint fails on any finding unless told
a higher `--failure-threshold`; `docker build --check` fails on any finding, as checkov, KICS and `trivy config
--exit-code 1` do unless told not to (docs/rules.md section 8, #906)."""

from __future__ import annotations

from emptyproof.ecosystems.docker import DOCKERFILE_ONLY
from emptyproof.facts.practices import Requirement, always, errors_practice

DOCKER_LINT_FAILS = Requirement(
    name="hadolint, docker build --check, checkov, trivy or KICS, failing on any finding",
    tools=("hadolint", "Docker build checks", "checkov", "trivy", "KICS"),
    every_finding=True,
)

DOCKER_WARNINGS_AS_ERRORS = errors_practice(
    DOCKERFILE_ONLY,
    always(DOCKER_LINT_FAILS),
    searched="CI configuration",
    hint="run hadolint (it fails on any finding) or docker build --check on the Dockerfiles in CI",
)
