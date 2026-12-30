"""Kinds of Go project, for tests that run a check in every layout."""

from __future__ import annotations

from tests.layouts.model import NOTHING_DECLARED, ProjectLayout

LAYOUTS = (
    ProjectLayout(
        name="Go module",
        files={"go.mod": "module example.com/app\n", "main.go": "package main\n"},
        languages=frozenset({"Go"}),
        build_systems=frozenset({"Go modules"}),
        skipped=NOTHING_DECLARED,
    ),
)
