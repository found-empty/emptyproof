"""Kinds of .NET project, for tests that run a check in every layout."""

from __future__ import annotations

from tests.layouts.model import NOTHING_DECLARED, ProjectLayout

LAYOUTS = (
    ProjectLayout(
        name="MSBuild C#",
        files={"src/App/App.csproj": "<Project/>\n", "src/App/Program.cs": ""},
        languages=frozenset({"C#"}),
        build_systems=frozenset({"MSBuild"}),
        skipped=NOTHING_DECLARED,
    ),
    ProjectLayout(
        name="MSBuild F#",
        files={"App.fsproj": "<Project/>\n", "Program.fs": ""},
        languages=frozenset({"F#"}),
        build_systems=frozenset({"MSBuild"}),
        # No known tool limits the length of F# functions.
        skipped=NOTHING_DECLARED | frozenset({"function-limits"}),
    ),
)
