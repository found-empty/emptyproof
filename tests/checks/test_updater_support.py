"""Upstream #988: `dependency-updates` asks for an updater of each manager and fetch kind one supports, and skips
those none does. Which supports what is from Dependabot's and Renovate's documentation, read 2026-12-30."""

from __future__ import annotations

import unittest
from typing import ClassVar

from emptyproof.core import Result, Status
from emptyproof.facts.updates import DEVCONTAINER_FEATURES, PINNED_FEATURES, Reused
from emptyproof.questions.updates import updated_by
from tests.checks.test_dependency_updates import dependabot, renovate, run
from tests.support import project_facts

CPP = {"main.cpp": "int main() {}\n"}
CMAKE = {**CPP, "CMakeLists.txt": "project(a CXX)\nadd_executable(a main.cpp)\n"}
BAZEL = {**CPP, "BUILD.bazel": 'cc_binary(name = "a", srcs = ["main.cpp"])\n'}
MODULE = {**BAZEL, "MODULE.bazel": 'module(name = "a")\nbazel_dep(name = "fmt", version = "10.2.1")\n'}
WORKSPACE = {
    **BAZEL,
    "WORKSPACE": 'http_archive(name = "fmt", urls = ["https://example.com/fmt-10.2.1.tar.gz"], sha256 = "0a")\n',
}
FEATURE = "ghcr.io/devcontainers/features/node"


def container(*features: str, path: str = ".devcontainer/devcontainer.json") -> dict[str, str]:
    listed = ", ".join(f'"{feature}": {{}}' for feature in features)
    return {"app.py": "x = 1\n", path: f'{{"image": "ubuntu:24.04", "features": {{{listed}}}}}'}


class NoUpdaterTests(unittest.TestCase):
    """Neither Dependabot nor Renovate lists CMake or Meson: their fetches are skipped, whatever is configured."""

    FILES: ClassVar = {
        "CPM": {**CMAKE, "cmake/deps.cmake": 'CPMAddPackage("gh:fmtlib/fmt#10.2.1")\n'},
        "FetchContent": {
            **CMAKE,
            "cmake/deps.cmake": "FetchContent_Declare(fmt GIT_REPOSITORY https://github.com/fmtlib/fmt GIT_TAG 1)\n",
        },
        "Meson wraps": {
            **CPP,
            "meson.build": "project('a', 'cpp')\nexecutable('a', 'main.cpp')\n",
            "subprojects/fmt.wrap": "[wrap-git]\nurl = https://github.com/fmtlib/fmt\nrevision = 10.2.1\n",
        },
    }

    def test_what_no_updater_supports_is_skipped(self) -> None:
        for manager, files in self.FILES.items():
            for updater in ({}, renovate(), dependabot(("vcpkg", "/"))):
                with self.subTest(manager=manager, updater=sorted(updater)):
                    self.assertEqual(updated_by(manager), {})
                    skipped = Result.skipped(f"no updater can update the dependencies ({manager})")
                    self.assertEqual(run({**files, **updater}), skipped)


class CFamilyManagerTests(unittest.TestCase):
    def _statuses(self, files: dict[str, str], *updaters: dict[str, str]) -> list[Status]:
        return [run({**files, **updater}).status for updater in updaters]

    def test_vcpkg_is_dependabot_s(self) -> None:
        files = {**CMAKE, "vcpkg.json": '{"dependencies": ["fmt"]}'}
        self.assertEqual(
            self._statuses(files, {}, dependabot(("vcpkg", "/")), renovate(), dependabot(("conan", "/"))),
            [Status.FAIL, Status.PASS, Status.FAIL, Status.FAIL],
        )
        self.assertEqual(run({**files, **renovate()}).message, "the dependencies in vcpkg.json (vcpkg) are not updated")

    def test_conan_is_renovate_s(self) -> None:
        for recipe in ("conanfile.txt", "conanfile.py"):
            with self.subTest(recipe=recipe):
                files = {**CMAKE, recipe: "[requires]\nfmt/10.2.1\n" if recipe.endswith("txt") else ""}
                self.assertEqual(
                    self._statuses(
                        files, {}, renovate(), dependabot(("vcpkg", "/")), renovate(enabledManagers=["npm"])
                    ),
                    [Status.FAIL, Status.PASS, Status.FAIL, Status.FAIL],
                )

    def test_bazel_modules_are_either_s(self) -> None:
        self.assertEqual(
            self._statuses(MODULE, {}, dependabot(("bazel", "/")), renovate(), dependabot(("vcpkg", "/"))),
            [Status.FAIL, Status.PASS, Status.PASS, Status.FAIL],
        )
        # Renovate reads a MODULE.bazel with `bazel-module`, not with `bazel`.
        self.assertEqual(
            self._statuses(MODULE, renovate(enabledManagers=["bazel-module"]), renovate(enabledManagers=["bazel"])),
            [Status.PASS, Status.FAIL],
        )

    def test_a_workspace_s_repository_rules_are_either_s(self) -> None:
        for file in ("WORKSPACE", "WORKSPACE.bazel"):
            with self.subTest(file=file):
                files = {**BAZEL, file: WORKSPACE["WORKSPACE"]}
                self.assertEqual(
                    self._statuses(files, {}, dependabot(("bazel", "/")), renovate(), dependabot(("vcpkg", "/"))),
                    [Status.FAIL, Status.PASS, Status.PASS, Status.FAIL],
                )
        # Renovate reads a WORKSPACE with `bazel`, not with `bazel-module`.
        self.assertEqual(
            self._statuses(WORKSPACE, renovate(enabledManagers=["bazel"]), renovate(enabledManagers=["bazel-module"])),
            [Status.PASS, Status.FAIL],
        )
        self.assertEqual(
            run({**WORKSPACE, **dependabot(("vcpkg", "/"))}).message,
            "the dependencies in WORKSPACE (Bazel repository rules) are not updated",
        )

    def test_dependabot_reads_bazel_s_files_in_its_entry_s_own_directory(self) -> None:
        for files in (MODULE, WORKSPACE):
            below = {f"sub/{path}": text for path, text in files.items()}
            with self.subTest(files=sorted(files)):
                self.assertEqual(
                    self._statuses(below, dependabot(("bazel", "/")), dependabot(("bazel", "/sub"))),
                    [Status.FAIL, Status.PASS],
                )

    def test_a_module_s_overrides_are_no_updater_s(self) -> None:
        """Dependabot reads `bazel_dep` alone in a MODULE.bazel; Renovate moves a `git_override` of GitHub's only,
        and no `archive_override`."""
        for override in (
            'git_override(module_name = "fmt", remote = "https://x/fmt.git", commit = "0a")',
            'archive_override(module_name = "fmt", urls = ["https://x/fmt-1.tgz"], integrity = "sha256-0a")',
        ):
            with self.subTest(override=override):
                files = {**BAZEL, "MODULE.bazel": f'module(name = "a")\n{override}\n'}
                skipped = Result.skipped("no updater can update the dependencies (Bazel module overrides)")
                for updater in ({}, renovate(), dependabot(("bazel", "/"))):
                    self.assertEqual(run({**files, **updater}), skipped)
                below = {f"sub/{path}": text for path, text in files.items()}
                self.assertEqual(run(below), skipped)


class BesideTests(unittest.TestCase):
    def test_what_no_updater_supports_is_said_beside_what_one_does(self) -> None:
        files = {**NoUpdaterTests.FILES["CPM"], "vcpkg.json": '{"dependencies": ["fmt"]}'}
        result = run({**files, **dependabot(("vcpkg", "/"))})
        self.assertEqual(
            (result.status, result.message), (Status.PASS, "the dependencies are updated by Dependabot (vcpkg)")
        )
        self.assertIn("no updater can update the dependencies (CPM)", result.details)
        alone = run({**CMAKE, "vcpkg.json": '{"dependencies": ["fmt"]}', **dependabot(("vcpkg", "/"))})
        self.assertFalse([detail for detail in alone.details if "no updater" in detail])


class DevContainerTests(unittest.TestCase):
    def test_a_feature_at_a_tag_wants_an_updater(self) -> None:
        result = run(container(f"{FEATURE}:1"))
        self.assertEqual((result.status, result.places[0].ecosystem), (Status.FAIL, DEVCONTAINER_FEATURES))
        for updater, status in (
            (dependabot(("devcontainers", "/")), Status.PASS),
            (renovate(), Status.PASS),
            (dependabot(("docker", "/")), Status.FAIL),
        ):
            self.assertEqual(run({**container(f"{FEATURE}:1"), **updater}).status, status)

    def test_a_feature_at_a_digest_is_renovate_s_alone(self) -> None:
        """Dependabot skips a feature pinned by digest."""
        for feature in (f"{FEATURE}:1@sha256:{'a' * 64}", f"{FEATURE}@sha256:{'a' * 64}"):
            with self.subTest(feature=feature):
                result = run(container(feature))
                self.assertEqual((result.status, result.places[0].ecosystem), (Status.FAIL, PINNED_FEATURES))
                self.assertEqual(run({**container(feature), **dependabot(("devcontainers", "/"))}).status, Status.FAIL)
                self.assertEqual(run({**container(feature), **renovate()}).status, Status.PASS)

    def test_dependabot_reads_every_dev_container_from_the_root(self) -> None:
        for path in (".devcontainer.json", ".devcontainer/devcontainer.json", ".devcontainer/web/devcontainer.json"):
            with self.subTest(path=path):
                files = container(f"{FEATURE}:1", path=path)
                self.assertEqual(run({**files, **dependabot(("devcontainers", "/"))}).status, Status.PASS)
                self.assertEqual(run({**files, **dependabot(("devcontainers", "/.devcontainer"))}).status, Status.FAIL)

    def test_each_feature_an_updater_can_move_is_a_reference(self) -> None:
        digest = f"{FEATURE}@sha256:{'a' * 64}"
        found = project_facts(container(f"{FEATURE}:1", digest, FEATURE)).of(Reused)
        self.assertEqual(
            [(fact.kind, fact.reference) for fact in found],
            [(DEVCONTAINER_FEATURES, f"{FEATURE}:1"), (PINNED_FEATURES, digest)],
        )

    def test_a_feature_with_no_version_to_move_is_not_asked(self) -> None:
        for feature in (FEATURE, f"{FEATURE}:latest", "./local", "https://example.com/feature.tgz"):
            with self.subTest(feature=feature):
                self.assertEqual(run(container(feature)).status, Status.SKIP)


if __name__ == "__main__":
    unittest.main()
