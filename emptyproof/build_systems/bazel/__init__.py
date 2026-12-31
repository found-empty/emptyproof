"""Bazel, read without running it: BUILD file rules (`syntax`), commands' build types and tests (`build`), rc options
(`rc`)."""

from __future__ import annotations

from emptyproof.build_systems.bazel.build import (
    BAZEL,
    BAZEL_BUILD_FILES,
    BAZEL_LOCKFILE,
    BAZEL_MODULES_MANAGER,
    BAZEL_REPOSITORY_RULES_MANAGERS,
    BAZEL_TEST,
    BAZEL_WORKSPACE_FILES,
)
from emptyproof.build_systems.bazel.rc import BAZELRC, BAZELRC_FILES

__all__ = [
    "BAZEL",
    "BAZELRC",
    "BAZELRC_FILES",
    "BAZEL_BUILD_FILES",
    "BAZEL_LOCKFILE",
    "BAZEL_MODULES_MANAGER",
    "BAZEL_REPOSITORY_RULES_MANAGERS",
    "BAZEL_TEST",
    "BAZEL_WORKSPACE_FILES",
]
