"""Upstream #985: what each reader says a manifest fetches, field by field."""

from __future__ import annotations

import unittest
from collections.abc import Mapping

from emptyproof.facts import Origin, PartlyRead, Unknown
from emptyproof.facts.dependencies import (
    Application,
    Declared,
    Dependencies,
    Fetched,
    Library,
    Recognise,
    manifest_reader,
)
from emptyproof.facts.manifests import ini_sections
from emptyproof.facts.submodules import Submodule, foreign, read_submodules, submodules
from emptyproof.facts.updates import Reused
from emptyproof.questions.pinning import BRANCH, UNPINNED, pinning, ref_pin
from tests.support import project_facts

SHA = "8fbf6d2b1c0a4e5f9d3c7b6a2e1f0d9c8b7a6f5e"
Row = tuple[str, str, str, str, str, bool, bool, str]


def fetched(files: Mapping[str, str]) -> list[Row]:
    """Each `Fetched` fact of a project of `files`: where, the manager, as shown, the URL, the ref, and its form."""
    return [
        (str(each.origin), each.manager, each.shown, each.url, each.ref, each.archive, each.hashed, each.pin)
        for each in project_facts(files).of(Fetched)
    ]


def git(origin: str, manager: str, shown: str, url: str, ref: str = "", pin: str = "") -> Row:
    return origin, manager, shown, url, ref, False, False, pin


def archive(origin: str, manager: str, shown: str, url: str, hashed: bool = False) -> Row:
    return origin, manager, shown, url, "", True, hashed, ""


def reused(files: Mapping[str, str]) -> list[tuple[str, str, str]]:
    return [(str(each.origin), each.kind, each.reference) for each in project_facts(files).of(Reused)]


CPM, DECLARE = "cpmaddpackage", "fetchcontent_declare"


def _at(line: int, call: str) -> str:
    return f"CMakeLists.txt:{line}:1 ({call})"


class BuildSystemTests(unittest.TestCase):
    def test_cpm_calls(self) -> None:
        build = (
            "cmake_minimum_required(VERSION 3.20)\nproject(a CXX)\n"
            "CPMAddPackage(NAME fmt GITHUB_REPOSITORY fmtlib/fmt GIT_TAG 11.0.2)\n"
            'CPMAddPackage("gl:o/r@1.0")\n'
            'CPMAddPackage("gh:o/r#a:b@c")\n'
            'CPMAddPackage("gh:o/t@3.4.0#v3.4.0")\n'
            'CPMAddPackage("https://x/y.git#main")\n'
            'CPMAddPackage("https://e.com/y-1.0.tar.gz")\n'
            'CPMAddPackage(URI "gh:x/u#main" OPTIONS "A ON")\n'
            'CPMAddPackage("plain")\n'
            "CPMAddPackage(NAME q GIT_REPOSITORY https://x/q.git VERSION 2)\n"
            "CPMAddPackage(GITHUB_REPOSITORY o/n)\n"
            "CPMAddPackage(NAME b GITHUB_REPOSITORY o/b VERSION 3 GIT_TAG v3)\n"
        )
        self.assertEqual(
            fetched({"CMakeLists.txt": build}),
            [
                git(_at(3, CPM), "CPM", "fmt (GIT_TAG 11.0.2)", "https://github.com/fmtlib/fmt", "11.0.2"),
                git(_at(4, CPM), "CPM", "o/r (1.0)", "https://gitlab.com/o/r", "1.0"),
                git(_at(5, CPM), "CPM", "o/r (a:b)", "https://github.com/o/r", "a:b"),
                git(_at(6, CPM), "CPM", "o/t (v3.4.0)", "https://github.com/o/t", "v3.4.0"),
                git(_at(7, CPM), "CPM", "https://x/y.git (main)", "https://x/y.git", "main"),
                archive(_at(8, CPM), "CPM", "https://e.com/y-1.0.tar.gz", "https://e.com/y-1.0.tar.gz"),
                git(_at(9, CPM), "CPM", "x/u (main)", "https://github.com/x/u", "main"),
                git(_at(11, CPM), "CPM", "q (VERSION 2)", "https://x/q.git", "2"),
                git(_at(12, CPM), "CPM", "o/n", "https://github.com/o/n"),
                git(_at(13, CPM), "CPM", "b (GIT_TAG v3)", "https://github.com/o/b", "v3"),
            ],
        )

    def test_cpm_urls_with_a_port_or_a_user_and_a_named_archive(self) -> None:
        build = (
            "cmake_minimum_required(VERSION 3.20)\nproject(a CXX)\n"
            'CPMAddPackage("https://x:8443/p.git#v1")\n'
            'CPMAddPackage("git@x.com:o/s.git#v2")\n'
            "CPMAddPackage(NAME z URL https://e.com/z-1.0.tar.gz)\n"
        )
        self.assertEqual(
            fetched({"CMakeLists.txt": build}),
            [
                git(_at(3, CPM), "CPM", "https://x:8443/p.git (v1)", "https://x:8443/p.git", "v1"),
                git(_at(4, CPM), "CPM", "git@x.com:o/s.git (v2)", "git@x.com:o/s.git", "v2"),
                archive(_at(5, CPM), "CPM", "z (URL https://e.com/z-1.0.tar.gz)", "https://e.com/z-1.0.tar.gz"),
            ],
        )

    def test_fetchcontent_calls(self) -> None:
        build = (
            "cmake_minimum_required(VERSION 3.20)\nproject(a CXX)\n"
            "FetchContent_Declare(z URL https://e.com/z.tgz URL_HASH SHA256=0a)\n"
            "FetchContent_Declare(y URL https://e.com/y.tgz)\n"
            "FetchContent_Declare(w GIT_REPOSITORY https://x/w.git GIT_TAG main)\n"
            "FetchContent_Declare()\n"
        )
        self.assertEqual(
            fetched({"CMakeLists.txt": build}),
            [
                archive(_at(3, DECLARE), "FetchContent", "z (URL https://e.com/z.tgz)", "https://e.com/z.tgz", True),
                archive(_at(4, DECLARE), "FetchContent", "y (URL https://e.com/y.tgz)", "https://e.com/y.tgz"),
                git(_at(5, DECLARE), "FetchContent", "w (GIT_TAG main)", "https://x/w.git", "main"),
            ],
        )

    def test_meson_wraps(self) -> None:
        files = {
            "meson.build": "project('a', 'cpp')\n",
            "subprojects/fmt.wrap": "[wrap-git]\nurl = https://x/fmt.git\nrevision = v1\nrevision = head\n",
            "subprojects/z.wrap": "[wrap-file]\nsource_url = https://x/z.tgz\nsource_hash = 0a\n",
            "subprojects/y.wrap": "[wrap-file]\nsource_url = https://x/y.tgz\n",
        }
        wraps = "Meson wraps"
        self.assertEqual(
            fetched(files),
            [
                git("subprojects/fmt.wrap", wraps, "fmt (revision = head)", "https://x/fmt.git", "head"),
                archive("subprojects/y.wrap", wraps, "y (https://x/y.tgz)", "https://x/y.tgz"),
                archive("subprojects/z.wrap", wraps, "z (https://x/z.tgz)", "https://x/z.tgz", True),
            ],
        )

    def test_a_wrap_that_is_not_ini_is_unknown_and_says_why(self) -> None:
        files = {"meson.build": "project('a', 'cpp')\n", "subprojects/fmt.wrap": "url = https://x/fmt.git\n"}
        unknown = [each for each in project_facts(files).of(Unknown) if each.origin.path == "subprojects/fmt.wrap"]
        self.assertEqual(
            [each.reason for each in unknown],
            ["File contains no section headers.\nfile: 'subprojects/fmt.wrap', line: 1\n'url = https://x/fmt.git\\n'"],
        )

    def test_bazel_repository_rules(self) -> None:
        workspace = (
            'git_repository(name = "r", remote = "https://x/r.git", tag = "v1.0")\n'
            'http_archive(name = "h", urls = ["https://x/h.tgz", "https://y/h.tgz"], sha256 = "0a")\n'
            f'git_override(module_name = "m", remote = "https://x/m.git", commit = "{SHA}")\n'
            'http_file(url = "https://x/f.bin")\n'
            'git_repository(name = NAME, remote = "https://x/v.git", commit = COMMIT)\n'
            'new_git_repository(name = "b", remote = "https://x/b.git", branch = "main")\n'
            'local_repository(name = "l", path = "../l")\n'
        )
        rules = "Bazel repository rules"
        self.assertEqual(
            fetched({"WORKSPACE": workspace, "BUILD.bazel": ""}),
            [
                git("WORKSPACE:1", rules, "r (tag = v1.0)", "https://x/r.git", "v1.0"),
                archive("WORKSPACE:2", rules, "h (https://x/h.tgz)", "https://x/h.tgz", True),
                git("WORKSPACE:3", rules, f"m (commit = {SHA})", "https://x/m.git", SHA),
                archive("WORKSPACE:4", rules, "http_file (https://x/f.bin)", "https://x/f.bin"),
                git("WORKSPACE:5", rules, "git_repository (commit = ${COMMIT})", "https://x/v.git", "${COMMIT}"),
                git("WORKSPACE:6", rules, "b (branch = main)", "https://x/b.git", "refs/heads/main"),
            ],
        )

    def test_a_bazel_file_read_in_part_says_where_and_why(self) -> None:
        workspace = 'git_repository(name = "r", remote = "https://x/r.git", tag = "v1.0")\nhttp_archive(name = "h",\n'
        facts = project_facts({"WORKSPACE": workspace, "BUILD.bazel": ""})
        self.assertEqual(
            [(str(each.origin), each.subject, each.reason) for each in facts.of(PartlyRead)],
            [("WORKSPACE:2", "the file WORKSPACE", "a bracket is not closed")],
        )
        self.assertEqual([each.shown for each in facts.of(Fetched)], ["r (tag = v1.0)"])


class ManifestTests(unittest.TestCase):
    def test_fpm_tables(self) -> None:
        manifest = (
            'name = "app"\n'
            '[dependencies]\na = { git = "https://x/a", tag = "v1" }\n'
            '[dev-dependencies]\nb = { git = "https://x/b", rev = "abc" }\n'
            '[[executable]]\nname = "e"\n[executable.dependencies]\nc = { git = "https://x/c", branch = "dev" }\n'
            '[[test]]\nname = "t"\n[test.dependencies]\nd = { git = "https://x/d" }\n'
            '[[example]]\nname = "x"\n[example.dependencies]\ne = { git = "https://x/e", tag = "v2" }\n'
        )
        self.assertEqual(
            fetched({"fpm.toml": manifest}),
            [
                git("fpm.toml", "fpm", "a (tag = v1)", "https://x/a", "v1"),
                git("fpm.toml", "fpm", "b (rev = abc)", "https://x/b", "abc"),
                git("fpm.toml", "fpm", "c (branch = dev)", "https://x/c", "refs/heads/dev"),
                git("fpm.toml", "fpm", "d", "https://x/d"),
                git("fpm.toml", "fpm", "e (tag = v2)", "https://x/e", "v2"),
            ],
        )

    def test_cargo_tables(self) -> None:
        manifest = (
            "[package]\nname = 'x'\n[dependencies]\n"
            "serde = { git = 'https://x/serde', branch = 'main' }\nlog = { git = 'https://x/log' }\nrand = '0.8'\n"
            "[patch.crates-io]\nrand = { git = 'https://x/rand', rev = 'abc1234' }\n[patch]\nodd = 1\n"
        )
        self.assertEqual(
            fetched({"Cargo.toml": manifest}),
            [
                git("Cargo.toml", "Cargo", "serde (branch = main)", "https://x/serde", "refs/heads/main"),
                git("Cargo.toml", "Cargo", "log", "https://x/log"),
                git("Cargo.toml", "Cargo", "rand (rev = abc1234)", "https://x/rand", "abc1234"),
            ],
        )

    def test_a_pyproject(self) -> None:
        manifest = (
            '[project]\ndependencies = ["pkg @ git+https://github.com/o/r.git@main", "a @ https://e.com/a.tgz"]\n'
            '[tool.poetry.dependencies]\nt = { url = "https://x/t.tgz" }\n'
            '[tool.poetry.dev-dependencies]\nd = { git = "https://x/d", tag = "v1" }\n'
            '[tool.uv.sources]\ns = { git = "https://x/s", branch = "main" }\n'
            'm = [{ git = "https://x/m", tag = "v1", marker = "a" }, { git = "https://x/n" }, 3]\n'
        )
        python = "Python packages"
        self.assertEqual(
            fetched({"pyproject.toml": manifest}),
            [
                git("pyproject.toml", python, "pkg (main)", "git+https://github.com/o/r.git", "main"),
                archive("pyproject.toml", python, "a (https://e.com/a.tgz)", "https://e.com/a.tgz"),
                archive("pyproject.toml", python, "t (https://x/t.tgz)", "https://x/t.tgz"),
                git("pyproject.toml", python, "d (tag = v1)", "https://x/d", "v1"),
                git("pyproject.toml", python, "s (branch = main)", "https://x/s", "refs/heads/main"),
                git("pyproject.toml", python, "m (tag = v1)", "https://x/m", "v1"),
                git("pyproject.toml", python, "m", "https://x/n"),
            ],
        )

    def test_a_requirements_file(self) -> None:
        requirements = (
            "requests==2.0\n"
            "git+https://github.com/o/r.git@v1#egg=r\n"
            "pkg @ git+ssh://git@github.com/o/q.git@a@b\n"
            "git+ssh://git@github.com/o/n.git\n"
            "https://e.com/r-1.tgz --hash=sha256:0a\n"
            "https://e.com/u-1.tgz\n"
            "https://e.com/c-1.tgz \\\n    --hash=sha256:0a\n"
            "git+https://github.com/o/m.git@v2 # the fork\n"
            "k @ git+https://github.com/o/k@v3 ; sys_platform == 'linux'\n"
            "https://e.com/h-1.tgz#sha256=0a ; python_version < '3.11'\n"
            "https://e.com/e-1.tgz#egg=e\n"
        )
        python, file = "Python packages", "requirements.txt"
        self.assertEqual(
            fetched({file: requirements}),
            [
                git(file, python, "r (v1)", "git+https://github.com/o/r.git", "v1"),
                git(file, python, "pkg (b)", "git+ssh://git@github.com/o/q.git@a", "b"),
                git(file, python, "n", "git+ssh://git@github.com/o/n.git"),
                archive(file, python, "https://e.com/r-1.tgz", "https://e.com/r-1.tgz", True),
                archive(file, python, "https://e.com/u-1.tgz", "https://e.com/u-1.tgz"),
                archive(file, python, "https://e.com/c-1.tgz", "https://e.com/c-1.tgz", True),
                git(file, python, "m (v2)", "git+https://github.com/o/m.git", "v2"),
                git(file, python, "k (v3)", "git+https://github.com/o/k", "v3"),
                archive(file, python, "https://e.com/h-1.tgz", "https://e.com/h-1.tgz", True),
                archive(file, python, "https://e.com/e-1.tgz", "https://e.com/e-1.tgz"),
            ],
        )

    def test_a_package_json(self) -> None:
        manifest = (
            '{"dependencies": {"r": "github:o/r#main", "t": "github:o/t#semver:^1.2.0", "u": "https://e.com/u.tgz", '
            '"s": "o/s", "alias": "npm:@scope/p@^1", "v": "^1.0", "n": 1}}'
        )
        npm = "npm packages"
        self.assertEqual(
            fetched({"package.json": manifest}),
            [
                git("package.json", npm, "r (main)", "github:o/r", "main"),
                git("package.json", npm, "t (semver:^1.2.0)", "github:o/t", "semver:^1.2.0", "tag"),
                archive("package.json", npm, "u (https://e.com/u.tgz)", "https://e.com/u.tgz"),
                git("package.json", npm, "s", "o/s"),
            ],
        )

    def test_a_package_json_that_is_no_table_fetches_nothing(self) -> None:
        self.assertEqual(fetched({"package.json": "[1]"}), [])

    def test_a_go_module(self) -> None:
        module = "module example.com/app\nrequire github.com/o/r v0.0.0-20240102030405-8fbf6d2b1c0a\n"
        shown = "github.com/o/r (v0.0.0-20240102030405-8fbf6d2b1c0a)"
        self.assertEqual(fetched({"go.mod": module}), [git("go.mod", "Go modules", shown, "github.com/o/r", SHA[:12])])


HOOKS = (
    "repos:\n"
    "  - repo: https://github.com/psf/black\n    rev: 24.1.0\n"
    "  - repo: meta\n    hooks: []\n"
    "  - repo: local\n    hooks: []\n"
    "  - repo: https://github.com/o/h\n"
    f"  - repo: https://github.com/o/k\n    rev: {SHA}\n"
)


class RepositoryTests(unittest.TestCase):
    def test_pre_commit_hooks(self) -> None:
        file, hooks = ".pre-commit-config.yaml", "pre-commit hooks"
        black, plain, pinned = "https://github.com/psf/black", "https://github.com/o/h", "https://github.com/o/k"
        self.assertEqual(
            fetched({file: HOOKS}),
            [
                git(f"{file}:repos[0]", hooks, f"{black} (rev: 24.1.0)", black, "24.1.0"),
                git(f"{file}:repos[3]", hooks, plain, plain),
                git(f"{file}:repos[4]", hooks, f"{pinned} (rev: {SHA})", pinned, SHA),
            ],
        )
        self.assertEqual(
            reused({file: HOOKS}),
            [(f"{file}:repos[0]", hooks, f"{black}@24.1.0"), (f"{file}:repos[4]", hooks, f"{pinned}@{SHA}")],
        )

    def test_a_pre_commit_configuration_below_the_root_is_no_fetch_of_the_repository(self) -> None:
        file = "examples/a/.pre-commit-config.yaml"
        self.assertEqual(fetched({file: HOOKS}), [])
        self.assertEqual([origin for origin, _, _ in reused({file: HOOKS})], [f"{file}:repos[0]", f"{file}:repos[4]"])

    def test_dev_container_features(self) -> None:
        names = (
            "ghcr.io/o/a/b:1",
            "ghcr.io/o/c:latest",
            "https://e.com/d.tgz",
            "ghcr.io/o/a@sha256:0a1b",
            "localhost:5000/o/e",
            "./local",
        )
        file, kind = ".devcontainer.json", "dev container features"
        text = "{" + '"features": {' + ", ".join(f'"{name}": {{}}' for name in names) + "}}"

        def at(name: str) -> str:
            return f"{file}:features.{name}"

        self.assertEqual(
            fetched({file: text}),
            [
                git(at(names[0]), kind, names[0], names[0], "1"),
                git(at(names[1]), kind, names[1], names[1]),
                archive(at(names[2]), kind, names[2], names[2]),
                git(at(names[3]), kind, names[3], "ghcr.io/o/a", pin="digest"),
                git(at(names[4]), kind, names[4], names[4]),
            ],
        )

    def test_a_dev_container_file_of_another_shape_fetches_nothing(self) -> None:
        for text in ("[1]", '{"features": ["ghcr.io/o/a"]}'):
            with self.subTest(text=text):
                self.assertEqual(fetched({".devcontainer.json": text}), [])

    def test_a_file_that_does_not_parse_is_a_fetch_nothing_could_read(self) -> None:
        for file, kind, text in (
            (".devcontainer.json", "dev container features", "{"),
            (".gitmodules", "git submodules", "path = ext/x\n"),
        ):
            with self.subTest(file=file):
                self.assertEqual(fetched({file: text}), [git(file, kind, "what it fetches", "", pin="unparsed")])
                self.assertEqual(reused({file: text}), [])

    def test_git_submodules(self) -> None:
        modules = (
            '[submodule "x"]\n\tpath = ext/x\n\turl = https://github.com/o/x.git\n\tbranch = main\n'
            '[submodule "y"]\n\tpath = ext/y\n\turl = https://github.com/o/old.git\n\turl = ../y.git\n'
        )
        kind = "git submodules"
        self.assertEqual(
            fetched({".gitmodules": modules}),
            [
                git(".gitmodules:ext/x", kind, "ext/x", "https://github.com/o/x.git", pin="commit"),
                git(".gitmodules:ext/y", kind, "ext/y", "../y.git", pin="commit"),
            ],
        )
        self.assertEqual(
            reused({".gitmodules": modules}),
            [(".gitmodules:ext/x", kind, "ext/x"), (".gitmodules:ext/y", kind, "ext/y")],
        )

    def test_only_the_root_s_gitmodules_declares_submodules(self) -> None:
        modules = '[submodule "x"]\n\tpath = ext/x\n\turl = https://github.com/o/x.git\n'
        self.assertEqual(fetched({"vendor/lib/.gitmodules": modules}), [])

    def test_a_gitmodules_file_that_is_not_ini_declares_none_and_says_so_when_read(self) -> None:
        self.assertEqual(submodules("path = ext/x\n"), ())
        with self.assertRaises(ValueError):
            read_submodules("path = ext/x\n")

    def test_git_s_own_syntax_is_read(self) -> None:
        """A key with no value, a comment after a value, and a quoted value."""
        text = '[submodule "a"]\n\tpath = "ext/aX"\n\tupdate\n\turl = https://x/o/a.git ; the fork\n\tbranch = m # x\n'
        self.assertEqual(read_submodules(text), (Submodule(path="ext/aX", url="https://x/o/a.git", branch="m"),))

    def test_a_key_with_no_value_is_empty(self) -> None:
        self.assertEqual(ini_sections("[a]\nb\nc = d ; e\n"), {"a": {"b": "", "c": "d ; e"}})
        self.assertEqual(ini_sections("[a]\nc = d ; e\nf = g #h\n", comments=True), {"a": {"c": "d", "f": "g"}})

    def test_ini_that_does_not_parse_names_its_source(self) -> None:
        for arguments, source in ((("a = 1\n",), "<string>"), (("a = 1\n", "x.wrap"), "x.wrap")):
            with self.subTest(source=source), self.assertRaises(ValueError) as raised:
                ini_sections(*arguments)
            self.assertIn(f"file: '{source}', line: 1", str(raised.exception))

    def test_a_reference_s_pin_is_said_without_its_verb(self) -> None:
        self.assertEqual(pinning("actions/checkout@v4"), "pinned to a tag")
        self.assertEqual((UNPINNED, BRANCH), ("not pinned", "pinned to a branch"))

    def test_a_submodule_s_keys(self) -> None:
        text = '[submodule "ext/a"]\n[submodule "b"]\n\tpath = ext/bX/\n\turl = ../b.git\n\tbranch = dev\n[core]\n'
        self.assertEqual(
            submodules(text),
            (Submodule(path="ext/a", url="", branch=""), Submodule(path="ext/bX", url="../b.git", branch="dev")),
        )

    def test_whose_a_submodule_is(self) -> None:
        origin = "git@GitHub.com:Acme/app.git"
        for url, other in (
            ("https://github.com/acme/own.git", False),
            ("https://github.com/ACME/own.git", False),
            ("ssh://git@github.com/acme/own.git", False),
            ("../near.git", False),
            ("./near.git", False),
            ("https://gitlab.com/acme/own.git", True),
            ("https://github.com/someone/acme.git", True),
            ("", True),
        ):
            with self.subTest(url=url):
                self.assertEqual(foreign(Submodule(path="ext/x", url=url), origin), other)
        self.assertTrue(foreign(Submodule(path="ext/x", url="https://github.com/acme/own.git"), None))


def _says(word: str) -> Recognise:
    """Whether the manifest `m.toml` has `word`: a recogniser that needs both its path and its text."""

    def recognise(path: str, text: str) -> bool:
        if "broken" in text:
            raise ValueError("line 1: not a manifest")
        return path == "m.toml" and word in text

    return recognise


def _lists(path: str, text: str) -> Dependencies:
    return ["b", "a", "a"], [path, text.split()[-1]]


def _fetches(origin: Origin, text: str) -> list[Fetched]:
    return [Fetched(origin=origin, manager="m", shown=text.split()[0])]


class ManifestReaderTests(unittest.TestCase):
    """`manifest_reader` builds its readers when a module loads, so no other test meets it while a test runs."""

    AT = Origin(path="m.toml")

    def test_a_manifest_s_facts(self) -> None:
        reader = manifest_reader(
            name="n",
            manager="m",
            files=("m.toml",),
            declares=_says("dep"),
            application=_says("app"),
            library=_says("lib"),
            lists=_lists,
            fetches=_fetches,
        )
        self.assertEqual((reader.name, reader.files), ("n", ("m.toml",)))
        fetched = Fetched(origin=self.AT, manager="m", shown="dep")
        application, library = Application(origin=self.AT, manager="m"), Library(origin=self.AT, manager="m")

        def declared(last: str) -> Declared:
            return Declared(origin=self.AT, manager="m", direct=("a", "b"), development=(last, "m.toml"))

        for text, expected in (
            ("dep app", [declared("app"), fetched, application]),
            ("dep lib", [declared("lib"), fetched, library]),
            ("app lib", [application, library]),
            ("none", []),
        ):
            with self.subTest(text=text):
                self.assertEqual(list(reader.read("m.toml", text)), expected)
        self.assertEqual(list(reader.read("other.toml", "dep app lib")), [])

    def test_a_reader_given_only_what_declares(self) -> None:
        reader = manifest_reader(name="n", manager="m", files=("m.toml",), declares=_says("dep"))
        self.assertEqual(list(reader.read("m.toml", "dep app lib")), [Declared(origin=self.AT, manager="m")])

    def test_a_manifest_that_does_not_parse_is_unknown_and_says_why(self) -> None:
        reader = manifest_reader(name="n", manager="m", files=("m.toml",), declares=_says("dep"))
        found = list(reader.read("m.toml", "broken"))
        self.assertEqual(
            [(str(each.origin), each.subject, each.reason, each.tools) for each in found if isinstance(each, Unknown)],
            [("m.toml", "the m settings", "line 1: not a manifest", ("m",))],
        )
        self.assertEqual(len(found), 1)


class RefTests(unittest.TestCase):
    def test_a_ref_holding_a_version_is_a_tag_and_any_other_name_a_branch(self) -> None:
        tags = ("v1", "1.2.3", "v1.2.3-rc.1", "release-1.12.1", "llvmorg-17.0.1", "boost-1.84.0", "curl-8_5_0")
        branches = ("main", "release", "1.x", "release-1.x", "release/v2", "stable-2", "dev1.2x", "v", "a-1.2/b")
        for ref in (*tags, "refs/tags/main"):
            with self.subTest(ref=ref):
                self.assertEqual(ref_pin(ref), "tag")
        for ref in (*branches, "refs/heads/1.2.3"):
            with self.subTest(ref=ref):
                self.assertEqual(ref_pin(ref), "branch")
