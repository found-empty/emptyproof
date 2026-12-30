"""Upstream #985: every dependency a manifest fetches itself is judged by how it is pinned, as an action is."""

from __future__ import annotations

import shutil
import unittest

from emptyproof.checks.dependency_management import REPOSITORY, dependency_management
from emptyproof.core import Options, Result, Status, itemized
from emptyproof.facts.dependencies import Locked
from emptyproof.facts.structure import SourceFile
from tests.support import in_cmake_project, make_context, project_facts, run_in_layout, temp_project
from tests.test_project import git

SHA = "8fbf6d2b1c0a4e5f9d3c7b6a2e1f0d9c8b7a6f5e"
ARCHIVE = "https://example.com/r-1.2.3.tar.gz"
REQUESTS = '[project]\ndependencies = ["requests"]\n'
PIN_HINT = "pin each to a full commit SHA, or to an archive with its content hash, and name the version in a comment"


class CMakeTests(unittest.TestCase):
    """CPM and FetchContent: `GIT_TAG`, `VERSION`, the `gh:owner/repo#ref` forms, and `URL` with `URL_HASH`."""

    def _run(self, build: str, options: Options | None = None) -> Result:
        return in_cmake_project(self, dependency_management, build, options=options)

    def test_a_commit_or_a_hashed_archive_passes(self) -> None:
        for build in (
            f"CPMAddPackage(NAME fmt GITHUB_REPOSITORY fmtlib/fmt GIT_TAG {SHA})\n",
            f'CPMAddPackage("gh:fmtlib/fmt#{SHA}")\n',
            f"FetchContent_Declare(fmt GIT_REPOSITORY https://github.com/fmtlib/fmt.git GIT_TAG {SHA})\n",
            "FetchContent_Declare(fmt URL https://example.com/fmt-11.0.2.tar.gz URL_HASH SHA256=0a1b)\n",
        ):
            with self.subTest(build=build):
                result = self._run(build)
                self.assertEqual((result.status, result.lines), (Status.PASS, itemized([()])), result.message)

    def test_a_tag_or_a_version_warns(self) -> None:
        for build, written in (
            ("CPMAddPackage(NAME fmt GITHUB_REPOSITORY fmtlib/fmt GIT_TAG 11.0.2)\n", "fmt (GIT_TAG 11.0.2)"),
            ("CPMAddPackage(NAME fmt GITHUB_REPOSITORY fmtlib/fmt VERSION 11.0.2)\n", "fmt (VERSION 11.0.2)"),
            ('CPMAddPackage("gh:fmtlib/fmt#11.0.2")\n', "fmtlib/fmt (11.0.2)"),
            ('CPMAddPackage("gh:fmtlib/fmt@11.0.2")\n', "fmtlib/fmt (11.0.2)"),
            ("FetchContent_Declare(fmt GIT_REPOSITORY https://x/fmt.git GIT_TAG v11.0.2)\n", "fmt (GIT_TAG v11.0.2)"),
            (f"FetchContent_Declare(fmt GIT_REPOSITORY https://x/fmt.git GIT_TAG {SHA[:12]})\n", None),
            ("FetchContent_Declare(fmt URL https://github.com/fmtlib/fmt/archive/refs/tags/11.0.2.tar.gz)\n", None),
        ):
            with self.subTest(build=build):
                result = self._run(build)
                self.assertEqual((result.status, result.causes), (Status.WARN, ("core-only",)), result.message)
                self.assertEqual(result.lines, itemized([("core-only",)]))
                self.assertEqual(result.details[-1], PIN_HINT)
                if written:
                    self.assertEqual(result.details[0], f"CMakeLists.txt: {written} is pinned to a tag")

    def test_a_branch_or_no_ref_fails(self) -> None:
        for build, said in (
            ("CPMAddPackage(NAME fmt GITHUB_REPOSITORY fmtlib/fmt GIT_TAG master)\n", "is pinned to a branch"),
            ("CPMAddPackage(NAME fmt GITHUB_REPOSITORY fmtlib/fmt)\n", "is not pinned"),
            ('CPMAddPackage("gh:fmtlib/fmt")\n', "is not pinned"),
            ("FetchContent_Declare(fmt GIT_REPOSITORY https://x/fmt.git)\n", "is not pinned"),
            ("FetchContent_Declare(fmt URL https://github.com/fmtlib/fmt/archive/refs/heads/main.zip)\n", "branch"),
            ("FetchContent_Declare(fmt URL https://example.com/fmt/latest.tar.gz)\n", "is not pinned"),
            (f"FetchContent_Declare(fmt GIT_REPOSITORY https://x/fmt.git GIT_TAG {'0' * 40})\n", "made-up commit"),
        ):
            with self.subTest(build=build):
                result = self._run(build)
                self.assertEqual((result.status, result.lines), (Status.FAIL, itemized([("absent",)])), result.message)
                self.assertIn(said, result.details[0])

    def test_each_dependency_is_a_line_and_the_worst_sets_the_status(self) -> None:
        build = (
            f"CPMAddPackage(NAME a GITHUB_REPOSITORY o/a GIT_TAG {SHA})\n"
            "CPMAddPackage(NAME b GITHUB_REPOSITORY o/b GIT_TAG 1.2.3)\n"
            "CPMAddPackage(NAME c GITHUB_REPOSITORY o/c GIT_TAG main)\n"
            "CPMAddPackage(NAME d GITHUB_REPOSITORY o/d GIT_TAG 2.0)\n"
        )
        result = self._run(build)
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.lines, itemized([(), ("core-only",), ("absent",), ("core-only",)]))
        self.assertEqual(result.fill, 0.5)
        self.assertEqual(
            result.message,
            "dependencies are declared in CMakeLists.txt (CPM); of the 4 fetched, 1 is not pinned and 2 are loosely "
            "pinned",
        )
        self.assertEqual(
            list(result.details),
            [
                "CMakeLists.txt: c (GIT_TAG main) is pinned to a branch",
                "CMakeLists.txt: b (GIT_TAG 1.2.3) is pinned to a tag",
                "CMakeLists.txt: d (GIT_TAG 2.0) is pinned to a tag",
                PIN_HINT,
            ],
        )

    def test_a_pin_through_a_variable_nothing_sets_is_unknown(self) -> None:
        build = "CPMAddPackage(NAME fmt GITHUB_REPOSITORY fmtlib/fmt GIT_TAG ${FMT_REF})\n"
        result = self._run(build)
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertEqual(result.message, "how the fetched dependencies are pinned is unknown: a variable names the pin")
        self.assertEqual(result.lines, itemized([("unknown",)]))
        self.assertIn("CMakeLists.txt: fmt (GIT_TAG ${FMT_REF})", result.details[0])
        allowed = self._run(build, Options(allow_unknown=True))
        self.assertEqual((allowed.status, allowed.lines), (Status.PASS, ()))

    def test_an_archive_without_a_hash_is_judged_by_its_url(self) -> None:
        for url, status, said in (
            ("https://github.com/fmtlib/fmt/archive/refs/heads/v1.2.zip", Status.FAIL, "is pinned to a branch"),
            ("https://example.com/latest/fmt.tar.gz", Status.FAIL, "is not pinned"),
            ("https://latest.example.com/fmt-1.2.tar.gz", Status.WARN, "is an archive with no content hash"),
            ("${FMT_URL}", Status.UNKNOWN, "is pinned by a variable nothing sets"),
        ):
            with self.subTest(url=url):
                result = self._run(f"FetchContent_Declare(fmt URL {url})\n")
                self.assertEqual(result.status, status)
                self.assertEqual(result.details[0], f"CMakeLists.txt: fmt (URL {url}) {said}")

    def test_a_variable_the_project_sets_is_read(self) -> None:
        result = self._run(
            f"set(FMT_REF {SHA})\nCPMAddPackage(NAME fmt GITHUB_REPOSITORY o/fmt GIT_TAG ${{FMT_REF}})\n"
        )
        self.assertEqual(result.status, Status.PASS)

    def test_a_local_source_is_no_fetch(self) -> None:
        for build in (
            "CPMAddPackage(NAME own SOURCE_DIR ${CMAKE_CURRENT_LIST_DIR}/own)\n",
            "FetchContent_MakeAvailable(fmt)\n",
        ):
            with self.subTest(build=build):
                result = self._run(build)
                self.assertEqual((result.status, result.lines), (Status.PASS, ()))


def _pin(result: Result) -> tuple[Status, object]:
    return result.status, result.lines


PASSES, WARNS, FAILS = (
    (Status.PASS, itemized([()])),
    (Status.WARN, itemized([("core-only",)])),
    (Status.FAIL, itemized([("absent",)])),
)


class TableTests(unittest.TestCase):
    """Manifests that name a git dependency or an archive in a table of keys: Meson wraps, fpm, Cargo."""

    def _run(self, layout: str, files: dict[str, str]) -> Result:
        return run_in_layout(self, layout, dependency_management, files)

    def test_a_meson_wrap_is_judged_by_its_revision_or_its_hash(self) -> None:
        for wrap, expected in (
            (f"[wrap-git]\nurl = https://x/fmt.git\nrevision = {SHA}\n", PASSES),
            ("[wrap-git]\nurl = https://x/fmt.git\nrevision = 11.0.2\n", WARNS),
            ("[wrap-git]\nurl = https://x/fmt.git\nrevision = head\n", FAILS),
            ("[wrap-git]\nurl = https://x/fmt.git\n", FAILS),
            ("[wrap-file]\nsource_url = https://x/fmt-11.0.2.tar.gz\nsource_hash = 0a1b\n", PASSES),
            ("[wrap-file]\nsource_url = https://x/fmt-11.0.2.tar.gz\n", WARNS),
        ):
            with self.subTest(wrap=wrap):
                self.assertEqual(_pin(self._run("Meson C++", {"subprojects/fmt.wrap": wrap})), expected)

    def test_a_wrap_names_its_file_and_revision(self) -> None:
        result = self._run(
            "Meson C++", {"subprojects/fmt.wrap": "[wrap-git]\nurl = https://x/fmt.git\nrevision = head\n"}
        )
        self.assertEqual(result.details[0], "subprojects/fmt.wrap: fmt (revision = head) is pinned to a branch")

    def test_a_wrap_that_fetches_nothing_has_no_line(self) -> None:
        result = self._run("Meson C++", {"subprojects/fmt.wrap": "[wrap-redirect]\nfilename = a/b.wrap\n"})
        self.assertEqual(_pin(result), (Status.PASS, ()))

    def test_an_fpm_git_dependency_is_judged_by_its_rev_tag_or_branch(self) -> None:
        for written, expected in (
            (f'{{ git = "https://x/stdlib", rev = "{SHA}" }}', PASSES),
            ('{ git = "https://x/stdlib", tag = "v0.2.0" }', WARNS),
            ('{ git = "https://x/stdlib", branch = "v1" }', FAILS),
            ('{ git = "https://x/stdlib" }', FAILS),
            ('{ path = "../stdlib" }', (Status.PASS, ())),
            ('"*"', (Status.PASS, ())),
        ):
            with self.subTest(written=written):
                manifest = f'name = "app"\n[dev-dependencies]\nstdlib = {written}\n'
                self.assertEqual(_pin(self._run("fpm package", {"fpm.toml": manifest})), expected)

    def test_a_cargo_git_dependency_is_judged_where_no_lockfile_settles_it(self) -> None:
        """The layout builds a binary, so the missing Cargo.lock is a line beside the dependency's."""
        for written, status, cause in (
            (f'{{ git = "https://x/serde", rev = "{SHA}" }}', Status.WARN, ()),
            ('{ git = "https://x/serde", tag = "v1.0.0" }', Status.WARN, ("core-only",)),
            ('{ git = "https://x/serde", branch = "main" }', Status.FAIL, ("absent",)),
            ('{ git = "https://x/serde" }', Status.FAIL, ("absent",)),
        ):
            for table in ("dependencies", "build-dependencies", "dev-dependencies", "workspace.dependencies"):
                with self.subTest(written=written, table=table):
                    manifest = f"[package]\nname = 'x'\n\n[{table}]\nserde = {written}\n"
                    result = self._run("Cargo Rust", {"Cargo.toml": manifest})
                    self.assertEqual(_pin(result), (status, itemized([cause, ("core-only",)])))

    def test_what_falls_short_is_named_before_the_manifest_s_own_advice(self) -> None:
        lock = "commit Cargo.lock, so the binary is always built with the dependencies it was tested with"
        for written, said, more in (
            ('tag = "v1.0.0"', "is pinned to a tag", ()),
            (
                'rev = "${REV}"',
                "is pinned by a variable nothing sets",
                ("pass --allow-unknown to judge only what could be read",),
            ),
        ):
            with self.subTest(written=written):
                manifest = (
                    f"[package]\nname = 'x'\n\n[dependencies]\nserde = {{ git = \"https://x/serde\", {written} }}\n"
                )
                result = self._run("Cargo Rust", {"Cargo.toml": manifest})
                shown = written.replace('"', "")
                self.assertEqual(list(result.details), [f"Cargo.toml: serde ({shown}) {said}", lock, PIN_HINT, *more])

    def test_a_lockfile_settles_a_git_dependency(self) -> None:
        manifest = "[package]\nname = 'x'\n\n[dependencies]\nserde = { git = 'https://x/serde', branch = 'main' }\n"
        result = self._run("Cargo Rust", {"Cargo.toml": manifest, "Cargo.lock": "", "src/main.rs": ""})
        self.assertEqual(result.status, Status.PASS)
        self.assertEqual(result.lines, itemized([(), ()]))

    def test_a_missing_lock_is_a_line_beside_the_fetched(self) -> None:
        manifest = f"[package]\nname = 'x'\n\n[dependencies]\nserde = {{ git = 'https://x/serde', rev = '{SHA}' }}\n"
        result = self._run("Cargo Rust", {"Cargo.toml": manifest, "src/main.rs": ""})
        self.assertEqual(result.status, Status.WARN)
        self.assertEqual(result.lines, itemized([(), ("core-only",)]))
        self.assertEqual(result.message, "dependencies are declared in Cargo.toml (Cargo) but not locked")


def _unlocked(status: Status, cause: tuple[str, ...]) -> tuple[Status, object]:
    """A fetched dependency's line beside the line of a lock that is asked and missing."""
    return status, itemized([cause, ("core-only",)])


class SpecifierTests(unittest.TestCase):
    """Manifests that name a git repository or an archive in a requirement's text: npm, pip, Go."""

    def _run(self, layout: str, files: dict[str, str]) -> Result:
        return run_in_layout(self, layout, dependency_management, files)

    def test_an_npm_git_or_url_dependency_is_judged_where_no_lockfile_settles_it(self) -> None:
        for written, expected in (
            (f"git+https://github.com/o/r.git#{SHA}", _unlocked(Status.WARN, ())),
            ("git+ssh://git@github.com/o/r.git#v1.2.3", _unlocked(Status.WARN, ("core-only",))),
            ("github:o/r#main", _unlocked(Status.FAIL, ("absent",))),
            ("o/r", _unlocked(Status.FAIL, ("absent",))),
            ("o/r#v2.0.0", _unlocked(Status.WARN, ("core-only",))),
            ("https://example.com/r-1.2.3.tgz", _unlocked(Status.WARN, ("core-only",))),
            ("^1.2.3", (Status.WARN, ())),
            ("npm:other@^1", (Status.WARN, ())),
            ("latest", (Status.WARN, ())),
        ):
            for table in ("dependencies", "devDependencies", "optionalDependencies"):
                with self.subTest(written=written, table=table):
                    manifest = f'{{"main": "index.js", "{table}": {{"r": "{written}"}}}}\n'
                    self.assertEqual(_pin(self._run("npm JavaScript", {"package.json": manifest})), expected)

    def test_an_npm_lockfile_settles_what_it_fetches(self) -> None:
        manifest = '{"main": "index.js", "dependencies": {"r": "github:o/r#main"}}\n'
        result = self._run("npm JavaScript", {"package.json": manifest, "package-lock.json": "{}"})
        self.assertEqual(_pin(result), (Status.PASS, itemized([(), ()])))

    def test_a_requirements_file_s_git_or_url_line_is_judged(self) -> None:
        for written, expected, shown in (
            (f"git+https://github.com/o/r.git@{SHA}#egg=r", (), ""),
            ("r @ git+https://github.com/o/r.git@v1.2.3", ("core-only",), "r (v1.2.3) is pinned to a tag"),
            ("git+ssh://git@github.com/o/r.git@main", ("absent",), "r (main) is pinned to a branch"),
            ("git+https://github.com/o/r.git", ("absent",), "r is not pinned"),
            (ARCHIVE, ("core-only",), f"{ARCHIVE} is an archive with no content hash"),
            ("-e git+https://github.com/o/r.git@main#egg=r", ("absent",), "r (main) is pinned to a branch"),
        ):
            with self.subTest(written=written):
                result = self._run("Python pyproject", {"requirements.txt": f"requests==2.0\n{written}\n"})
                self.assertEqual(result.lines, itemized([expected, ("core-only",)]))
                if expected:
                    self.assertEqual(result.details[0], f"requirements.txt: {shown}")

    def test_a_hashed_archive_in_a_requirements_file_passes(self) -> None:
        line = "https://example.com/r-1.2.3.tar.gz --hash=sha256:0a1b\n"
        self.assertEqual(
            _pin(self._run("Python pyproject", {"requirements.txt": line})), (Status.PASS, itemized([(), ()]))
        )

    def test_a_pyproject_s_git_dependency_is_judged(self) -> None:
        for manifest, expected in (
            ('[project]\ndependencies = ["r @ git+https://github.com/o/r.git@main"]\n', ("absent",)),
            (
                REQUESTS + '[project.optional-dependencies]\nx = ["r @ git+https://github.com/o/r@v1.0"]\n',
                ("core-only",),
            ),
            (
                REQUESTS + '[dependency-groups]\ndev = ["r @ git+https://github.com/o/r"]\n',
                ("absent",),
            ),
            (f'[tool.poetry.dependencies]\nr = {{ git = "https://github.com/o/r", rev = "{SHA}" }}\n', ()),
            (
                REQUESTS + '[tool.poetry.group.dev.dependencies]\nr = { git = "https://x/r", tag = "1.0" }\n',
                ("core-only",),
            ),
            (
                '[project]\ndependencies = ["r"]\n[tool.uv.sources]\nr = { git = "https://x/r", branch = "main" }\n',
                ("absent",),
            ),
        ):
            with self.subTest(manifest=manifest):
                result = self._run("Python pyproject", {"pyproject.toml": manifest})
                self.assertEqual(result.lines, itemized([expected, ("core-only",)]))

    def test_a_go_pseudo_version_is_an_abbreviated_commit_until_go_sum_settles_it(self) -> None:
        module = "module example.com/app\nrequire (\n\tgithub.com/o/r v0.0.0-20240102030405-8fbf6d2b1c0a\n)\n"
        result = self._run("Go module", {"go.mod": module})
        self.assertEqual(result.lines, itemized([("core-only",), ("core-only",)]))
        self.assertEqual(
            result.details[0],
            "go.mod: github.com/o/r (v0.0.0-20240102030405-8fbf6d2b1c0a) is pinned to an abbreviated commit",
        )
        locked = self._run("Go module", {"go.mod": module, "go.sum": ""})
        self.assertEqual(_pin(locked), (Status.PASS, itemized([(), ()])))


class HashedRequirementsTests(unittest.TestCase):
    def test_hashes_lock_the_registry_s_packages_and_settle_no_git_dependency(self) -> None:
        """A hash is of an archive: pip records nothing for a repository, so its ref is still what pins it."""
        hashed = "requests==2.31.0 --hash=sha256:0a1b\n"
        result = run_in_layout(
            self, "Python pyproject", dependency_management, {"requirements.txt": f"{hashed}git+https://x/o/f@main\n"}
        )
        self.assertEqual((result.status, result.lines), (Status.FAIL, itemized([("absent",), ()])))
        self.assertEqual(
            result.message,
            "dependencies are declared in requirements.txt (Python packages) and locked in requirements.txt; of the 1 "
            "fetched, 1 is not pinned",
        )

    def test_a_file_of_hashes_is_a_lock_that_resolves_nothing_fetched(self) -> None:
        facts = project_facts({"requirements.txt": "requests==2.31.0 --hash=sha256:0a1b\n"}).of(Locked)
        self.assertEqual([fact.resolves for fact in facts], [False])


class UnparsedTests(unittest.TestCase):
    def test_a_file_of_fetches_that_does_not_parse_is_unknown(self) -> None:
        for file, text in ((".gitmodules", "path = a\n"), (".devcontainer.json", "{")):
            with self.subTest(file=file):
                result = run_in_layout(self, "Python pyproject", dependency_management, {file: text})
                self.assertEqual(result.status, Status.UNKNOWN)
                self.assertIn(f"{file}: what it fetches could not be read", result.details)
                allowed = run_in_layout(
                    self, "Python pyproject", dependency_management, {file: text}, Options(allow_unknown=True)
                )
                self.assertNotEqual(allowed.status, Status.UNKNOWN)


class BazelTests(unittest.TestCase):
    """Bazel's repository rules fetch what they name; `bazel_dep` takes a registry version, which the lockfile locks."""

    def _run(self, files: dict[str, str]) -> Result:
        code = {"BUILD.bazel": 'cc_library(name = "a", srcs = ["a.cc"])\n', "a.cc": "int a;\n"}
        with temp_project({**code, **files}) as root:
            return dependency_management.run(make_context(root))

    def test_a_repository_rule_is_judged_by_its_commit_or_its_hash(self) -> None:
        for rule, expected in (
            (f'git_repository(name = "r", remote = "https://x/r.git", commit = "{SHA}")', PASSES),
            ('git_repository(name = "r", remote = "https://x/r.git", tag = "v1.0")', WARNS),
            ('new_git_repository(name = "r", remote = "https://x/r.git", branch = "v1")', FAILS),
            ('git_repository(name = "r", remote = "https://x/r.git")', FAILS),
            (f'http_archive(name = "r", urls = ["{ARCHIVE}"], sha256 = "0a1b")', PASSES),
            (f'http_archive(name = "r", url = "{ARCHIVE}", integrity = "sha256-0a1b")', PASSES),
            (f'http_archive(name = "r", urls = ["{ARCHIVE}"])', WARNS),
            ('http_file(name = "r", url = "https://github.com/o/r/archive/refs/heads/main.zip")', FAILS),
            (f'git_override(module_name = "r", remote = "https://x/r.git", commit = "{SHA}")', PASSES),
            ('archive_override(module_name = "r", urls = ["https://x/r/latest.zip"])', FAILS),
        ):
            for file in ("WORKSPACE", "MODULE.bazel"):
                with self.subTest(rule=rule, file=file):
                    self.assertEqual(_pin(self._run({file: rule + "\n"})), expected)

    def test_a_constant_the_file_sets_is_read_and_any_other_computed_value_is_unknown(self) -> None:
        unknown = (Status.UNKNOWN, itemized([("unknown",)]))
        for rule, expected in (
            (f'COMMIT = "{SHA}"\ngit_repository(name = "r", remote = "https://x/r.git", commit = COMMIT)', PASSES),
            (f"COMMIT = '{SHA}'  # r\ngit_repository(name = 'r', remote = 'https://x/r.git', commit = COMMIT)", PASSES),
            (
                'A = 1\nB.c = "x"\nA, D = "x", "y"\nA = )\n'
                'git_repository(name = "r", remote = "https://x/r", commit = A)',
                unknown,
            ),
            # A statement that does not parse hides none after it.
            (f'A = )\nB = "{SHA}"\ngit_repository(name = "r", remote = "https://x/r", commit = B)', PASSES),
            ('git_repository(name = "r", remote = "https://x/r.git", commit = COMMIT)', unknown),
            ('http_archive(name = "r", urls = ["https://x/r/archive/%s.tar.gz" % COMMIT])', unknown),
            ('http_archive(name = "r", urls = ["https://x/r/%s.tgz" % COMMIT], sha256 = "0a1b")', PASSES),
            ('http_archive(name = "r", urls = [URL, "https://x/r-1.0.tgz"])', unknown),
        ):
            with self.subTest(rule=rule):
                self.assertEqual(_pin(self._run({"WORKSPACE": rule + "\n"})), expected)

    def test_a_rule_names_its_file_and_pin(self) -> None:
        result = self._run({"WORKSPACE": 'git_repository(name = "r", remote = "https://x/r.git", tag = "v1.0")\n'})
        self.assertEqual(
            result.message,
            "dependencies are declared in WORKSPACE (Bazel repository rules); of the 1 fetched, 1 is loosely pinned",
        )
        self.assertEqual(result.details[0], "WORKSPACE: r (tag = v1.0) is pinned to a tag")

    def test_a_module_s_registry_versions_are_locked_by_the_lockfile(self) -> None:
        module = {"MODULE.bazel": 'module(name = "a")\nbazel_dep(name = "rules_cc", version = "0.0.9")\n'}
        unlocked = self._run(module)
        self.assertEqual(unlocked.message, "dependencies are declared in MODULE.bazel (Bazel modules) but not locked")
        self.assertEqual((unlocked.status, unlocked.lines), (Status.WARN, ()))
        locked = self._run({**module, "MODULE.bazel.lock": "{}"})
        self.assertEqual(
            locked.message, "dependencies are declared in MODULE.bazel (Bazel modules) and locked in MODULE.bazel.lock"
        )

    def test_a_module_that_declares_nothing_is_skipped(self) -> None:
        self.assertEqual(self._run({"MODULE.bazel": 'module(name = "a")\n'}).status, Status.SKIP)


HOOKS = (
    "repos:\n"
    "  - repo: https://github.com/psf/black\n    rev: 24.1.0\n"
    f"  - repo: https://github.com/pre-commit/pre-commit-hooks\n    rev: {SHA}  # frozen: v4.5.0\n"
    "  - repo: https://github.com/o/hooks\n    rev: main\n"
    "  - repo: local\n    hooks: []\n"
)
SUBMODULE = '[submodule "x"]\n\tpath = ext/x\n\turl = https://github.com/o/x.git\n'
WORKFLOW = "on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n      - run: {}\n"


class RepositoryTests(unittest.TestCase):
    """What the repository itself fetches, outside any package manager, is a place of its own beside the units'."""

    def _run(self, files: dict[str, str], options: Options | None = None) -> Result:
        return run_in_layout(self, "Python pyproject", dependency_management, files, options)

    def test_pre_commit_hooks_are_judged_by_their_rev(self) -> None:
        result = self._run({".pre-commit-config.yaml": HOOKS})
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.lines, itemized([("core-only",), (), ("absent",)]))
        self.assertEqual(
            result.message,
            "the repository fetches pre-commit hooks; of the 3 fetched, 1 is not pinned and 1 is loosely pinned",
        )
        self.assertEqual(
            result.details[0], ".pre-commit-config.yaml: https://github.com/o/hooks (rev: main) is pinned to a branch"
        )
        self.assertEqual(result.places[-1].ecosystem, REPOSITORY)

    def test_a_hook_repository_with_no_rev_is_not_pinned(self) -> None:
        result = self._run({".pre-commit-config.yaml": "repos:\n  - repo: https://github.com/o/hooks\n"})
        self.assertEqual(result.details[0], ".pre-commit-config.yaml: https://github.com/o/hooks is not pinned")

    def test_only_the_root_s_pre_commit_configuration_is_the_repository_s(self) -> None:
        self.assertEqual(self._run({"examples/a/.pre-commit-config.yaml": HOOKS}).status, Status.SKIP)

    def test_dev_container_features_are_judged_as_images_are(self) -> None:
        features = (
            '{"features": {"ghcr.io/devcontainers/features/node:1": {}, "ghcr.io/o/a@sha256:0a1b": {}, '
            '"ghcr.io/o/b": {}, "ghcr.io/o/c:latest": {}, "./local": {}, "https://example.com/d.tgz": {}}}'
        )
        for path in (".devcontainer/devcontainer.json", ".devcontainer.json", ".devcontainer/a/devcontainer.json"):
            with self.subTest(path=path):
                result = self._run({path: "// ours\n" + features})
                expected = [("core-only",), (), ("absent",), ("absent",), ("core-only",)]
                self.assertEqual(result.lines, itemized(expected))
                self.assertEqual(result.details[0], f"{path}: ghcr.io/o/b is not pinned")
        self.assertEqual(self._run({"examples/devcontainer.json": features}).status, Status.SKIP)

    def test_a_submodule_is_pinned_by_its_commit(self) -> None:
        result = self._run({".gitmodules": SUBMODULE})
        self.assertEqual(_pin(result), PASSES)
        self.assertEqual((result.message, result.notes), ("the repository fetches git submodules", ()))

    def test_a_submodule_s_branch_is_a_note(self) -> None:
        result = self._run({".gitmodules": SUBMODULE + "\tbranch = main\n"})
        self.assertEqual(_pin(result), PASSES)
        self.assertEqual(
            result.notes, ("ext/x names a branch (main) in .gitmodules: the commit recorded still pins it",)
        )

    def test_a_submodule_followed_unreviewed_fails(self) -> None:
        for command, expected in (
            ("git submodule update --init --remote", FAILS),
            ("git -C . submodule update --remote", FAILS),
            ("git submodule foreach git pull", FAILS),
            ("git submodule foreach 'git checkout main && git pull'", FAILS),
            ("git submodule foreach git status", PASSES),
            ("echo git submodule update --remote", PASSES),
            ("git update --remote submodule", PASSES),
            ("git submodule update --init --recursive", PASSES),
        ):
            with self.subTest(command=command):
                files = {".gitmodules": SUBMODULE, ".github/workflows/ci.yml": WORKFLOW.format(command)}
                result = self._run(files)
                self.assertEqual(_pin(result), expected)

    def test_what_follows_a_submodule_names_the_command(self) -> None:
        files = {".gitmodules": SUBMODULE, ".github/workflows/ci.yml": WORKFLOW.format("git submodule update --remote")}
        self.assertEqual(
            self._run(files).details[0],
            ".gitmodules: ext/x is followed unreviewed: `git submodule update --remote` takes whatever its branch has",
        )

    def test_a_command_that_is_not_read_may_follow_a_submodule(self) -> None:
        files = {".gitmodules": SUBMODULE, ".github/workflows/ci.yml": WORKFLOW.format("./tools/missing.sh")}
        result = self._run(files)
        self.assertEqual(_pin(result), (Status.UNKNOWN, itemized([("unknown",)])))
        self.assertEqual(
            result.message,
            "how the fetched dependencies are pinned is unknown: a command CI runs could not be read",
        )
        self.assertEqual(result.details[0], ".gitmodules: ext/x may be followed unreviewed")
        self.assertEqual(_pin(self._run(files, Options(allow_unknown=True))), (Status.PASS, ()))
        hooks = {**files, ".gitmodules": "", ".pre-commit-config.yaml": HOOKS}
        self.assertEqual(self._run(hooks).status, Status.FAIL)

    def test_the_repository_s_fetches_are_half_the_lines_beside_the_units(self) -> None:
        declared = {"pyproject.toml": REQUESTS, "uv.lock": ""}
        hooks = "repos:\n  - repo: https://github.com/psf/black\n    rev: 24.1.0\n"
        result = self._run({**declared, ".pre-commit-config.yaml": hooks})
        self.assertEqual(result.status, Status.WARN)
        self.assertEqual(result.lines, (((), 0.5), (("core-only",), 0.5)))
        self.assertEqual(
            result.message,
            "dependencies are declared in pyproject.toml (Python packages) and locked in uv.lock; the repository "
            "fetches pre-commit hooks; of the 1 fetched, 1 is loosely pinned",
        )
        place = result.places[-1]
        self.assertEqual((place.ecosystem, place.unit, place.result.status), (REPOSITORY, ".", Status.WARN))
        self.assertEqual(
            place.result.message, "the repository fetches pre-commit hooks; of the 1 fetched, 1 is loosely pinned"
        )

    def test_the_repository_s_details_follow_the_units_and_its_notes_are_kept(self) -> None:
        hooks = "repos:\n  - repo: https://github.com/psf/black\n    rev: 24.1.0\n"
        files = {
            "pyproject.toml": REQUESTS,
            ".pre-commit-config.yaml": hooks,
            ".gitmodules": SUBMODULE + "\tbranch = main\n",
        }
        result = self._run(files)
        self.assertEqual(result.lines, ((("core-only",), 0.75), ((), 0.25)))
        self.assertEqual(len(result.details), 3)
        self.assertTrue(result.details[0].startswith("lock them: commit uv.lock"), result.details[0])
        self.assertEqual(
            list(result.details[1:]),
            [".pre-commit-config.yaml: https://github.com/psf/black (rev: 24.1.0) is pinned to a tag", PIN_HINT],
        )
        self.assertEqual(
            result.notes, ("ext/x names a branch (main) in .gitmodules: the commit recorded still pins it",)
        )

    def test_the_repository_alone_is_placed_beside_the_skipped_units(self) -> None:
        hooks = "repos:\n  - repo: https://github.com/psf/black\n    rev: 24.1.0\n"
        result = self._run({".pre-commit-config.yaml": hooks})
        self.assertEqual(
            [(place.ecosystem, place.unit, place.result.status) for place in result.places],
            [("Python", ".", Status.SKIP), (REPOSITORY, ".", Status.WARN)],
        )

    def test_what_a_submodule_fetches_is_not_committed_third_party_code(self) -> None:
        modules = '[submodule "x"]\n\tpath = third_party/x\n\turl = https://github.com/o/x.git\n'
        result = self._run({".gitmodules": modules, "third_party/x/x.c": "int x;\n"})
        self.assertEqual((result.status, result.message), (Status.PASS, "the repository fetches git submodules"))
        committed = self._run({".gitmodules": modules, "third_party/y/y.c": "int y;\n"})
        self.assertEqual(committed.status, Status.WARN)
        self.assertIn("third-party code is committed (third_party/)", committed.message)

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_another_owner_s_submodule_is_third_party_code_and_the_project_s_own_is_product(self) -> None:
        """Both are dependencies pinned by their commits; only whose code it is differs (#246, #985)."""
        modules = (
            '[submodule "own"]\n\tpath = ext/own\n\turl = https://github.com/acme/own.git\n'
            '[submodule "near"]\n\tpath = ext/near\n\turl = ../near.git\n'
            '[submodule "other"]\n\tpath = ext/other\n\turl = git@github.com:someone/other.git\n'
        )
        code = {f"ext/{name}/a.py": "x = 1\n" for name in ("own", "near", "other")}
        with temp_project({"pyproject.toml": "", "src/app/__init__.py": "", ".gitmodules": modules, **code}) as root:
            git(root, "init", "-q")
            git(root, "remote", "add", "origin", "git@github.com:acme/app.git")
            context = make_context(root)
            roles = {source.origin.path: source.role for source in context.facts.of(SourceFile)}
            result = dependency_management.run(context)
        self.assertEqual(roles["ext/other/a.py"], "vendored")
        self.assertEqual((roles["ext/own/a.py"], roles["ext/near/a.py"]), (roles["src/app/__init__.py"],) * 2)
        self.assertEqual(_pin(result), (Status.PASS, itemized([(), (), ()])))
