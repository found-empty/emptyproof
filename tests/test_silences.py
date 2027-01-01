"""Upstream #974: every way a project silences its own checks, as records."""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping
from dataclasses import replace

from emptyproof.facts import Facts, Origin, Unknown
from emptyproof.facts.build import CompilerOption
from emptyproof.parsing import Span
from emptyproof.silences import (
    CI,
    CONFIGURATION,
    INLINE,
    Marked,
    Reached,
    Silence,
    Total,
    Unread,
    marked,
    silences,
    totals,
    unread,
)
from tests.support import GITHUB_WORKFLOW, make_context, project_facts, temp_project

RUFF = '[lint]\nignore = ["F401"]  # re-exports\n[lint.per-file-ignores]\n"gen/*" = ["E501"]\n'
SOURCES = {"app.py": "import os  # noqa: F401 - the plugin imports it\nX = 1\n", "gen/a.py": "Y = 1\nZ = 2\nW = 3\n"}


def _found(files: Mapping[str, str], category: str) -> list[Silence]:
    return [each for each in silences(project_facts(files)) if each.category == category]


class InlineTests(unittest.TestCase):
    def test_a_marker_is_a_silence_of_its_line_with_its_reason(self) -> None:
        [ruff, flake8] = sorted(_found(SOURCES, INLINE), key=lambda each: each.tool, reverse=True)
        self.assertEqual(
            ruff,
            Silence(
                category=INLINE,
                tool="ruff check",
                path="app.py",
                line=1,
                scope="line",
                rules=("F401",),
                off="bug-finding rules",
                reason="- the plugin imports it",
                justified=True,
                reach=(Reached(path="app.py", lines=1, role="product"),),
            ),
        )
        self.assertEqual((flake8.tool, flake8.rules, flake8.line), ("flake8", ("F401",), 1))

    def test_a_marker_naming_no_rule_turns_everything_off_and_one_of_lint_rules_alone_says_so(self) -> None:
        files = {"tests/test_a.py": "x = 1  # noqa\ny = 2  # noqa: E501\n"}
        found = [each for each in _found(files, INLINE) if each.tool == "ruff check"]
        self.assertEqual(
            [(each.line, each.rules, each.off, each.reason, each.reach) for each in found],
            [
                (1, (), "everything", "", (Reached(path="tests/test_a.py", lines=1, role="test"),)),
                (2, ("E501",), "non-bug lint rules", "", (Reached(path="tests/test_a.py", lines=1, role="test"),)),
            ],
        )

    def test_a_mutate_off_comment_is_a_silence_of_mutant_strain(self) -> None:
        source = "int a = 1; // mutate-off: a lookup table\nint b = 2; /* mutate-off */\nint c; // mutated often\n"
        found = _found({"a.cpp": source}, INLINE)
        self.assertEqual(
            [(each.tool, each.line, each.reason, each.justified) for each in found],
            [("mutant_strain", 1, "a lookup table", True), ("mutant_strain", 2, "", False)],
        )

    def test_a_marker_that_covers_the_rest_of_its_file_reaches_the_lines_from_its_own_on(self) -> None:
        [off] = _found({"a.py": "# the table is generated\n# fmt: off\nX = 1\n"}, INLINE)
        self.assertEqual(
            off,
            Silence(
                category=INLINE,
                tool="black",
                path="a.py",
                line=2,
                scope="file",
                off="everything",
                reason="the table is generated",
                justified=True,
                reach=(Reached(path="a.py", lines=2, role="product"),),
                what="`fmt: off` never turned back on",
            ),
        )

    def test_a_whole_file_marker_is_a_silence_of_everything_in_its_file(self) -> None:
        [whole, *_] = [each for each in _found({"a.py": "# flake8: noqa\nX = 1\nY = 2\n"}, INLINE) if not each.line]
        reach = (Reached(path="a.py", lines=3, role="product"),)
        expected = Silence(category=INLINE, tool=whole.tool, path="a.py", scope="file", off="everything", reach=reach)
        self.assertEqual(whole, expected)

    def test_a_whole_file_marker_reaches_every_line_of_its_file(self) -> None:
        [found] = [
            each for each in _found({"a.py": "# ruff: noqa\nX = 1\nY = 2\n"}, INLINE) if each.tool == "ruff check"
        ]
        self.assertEqual(
            (found.scope, found.line, found.off, found.reach),
            ("file", 0, "everything", (Reached(path="a.py", lines=3, role="product"),)),
        )


class ConfigurationTests(unittest.TestCase):
    def test_a_rule_off_everywhere_reaches_every_file_of_its_tool_s_languages(self) -> None:
        [everywhere, _] = _found({**SOURCES, "ruff.toml": RUFF, "notes.md": "# n\n"}, CONFIGURATION)
        self.assertEqual(
            everywhere,
            Silence(
                category=CONFIGURATION,
                tool="ruff check",
                path="ruff.toml",
                line=2,
                scope="everywhere",
                rules=("F401",),
                off="bug-finding rules",
                justified=True,
                reach=(
                    Reached(path="app.py", lines=2, role="product"),
                    Reached(path="gen/a.py", lines=3, role="product"),
                ),
            ),
        )

    def test_a_setting_has_the_first_line_that_names_its_rule_among_those_of_its_own_paths(self) -> None:
        """A rule off for some paths is on a line of their entry, one off everywhere on a line of no entry."""
        ruff = '[lint.per-file-ignores]\n"gen/*" = [\n  "E501",\n  "F401",\n]\n[lint]\nignore = ["E501", "F401"]\n'
        found = _found({**SOURCES, "ruff.toml": ruff}, CONFIGURATION)
        lines = {(each.what, *each.rules): each.line for each in found}
        self.assertEqual(lines, {("", "E501"): 7, ("", "F401"): 7, ("gen/*", "E501"): 3, ("gen/*", "F401"): 4})

    def test_a_setting_s_line_is_under_its_own_key_and_no_comment_s(self) -> None:
        ruff = '# E501: we wrap at 120\n[lint]\nextend-select = ["E501", "F401"]\nignore = ["E501"]\n'
        [found] = _found({**SOURCES, "ruff.toml": ruff}, CONFIGURATION)
        self.assertEqual((found.rules, found.line), (("E501",), 4))
        dotted = '[tool.ruff]\nlint.select = ["E501"]\nlint.ignore = ["E501"]\n'
        [under] = _found({**SOURCES, "pyproject.toml": dotted}, CONFIGURATION)
        self.assertEqual((under.rules, under.line), (("E501",), 3))
        nested = '[tool.ruff.lint]\nextend-select = ["E501"]\nignore = ["E501"]\n'
        [deep] = _found({**SOURCES, "pyproject.toml": nested}, CONFIGURATION)
        self.assertEqual((deep.rules, deep.line), (("E501",), 3))
        # A key the file writes another way: the first line of code that names the rule.
        flake8 = "[flake8]\n# E203: black\nextend-ignore = E203\n"
        [other] = [each for each in _found({**SOURCES, ".flake8": flake8}, CONFIGURATION) if each.tool == "flake8"]
        self.assertEqual((other.rules, other.line), (("E203",), 3))

    def test_what_names_code_and_no_path_has_a_reach_not_worked_out(self) -> None:
        strain = 'arid = ["LOG_*"]\nexclude = ["gen/**"]\n'
        found = _found({"a.cpp": "int a;\n", "gen/g.cpp": "int g;\n", "mutant_strain.toml": strain}, CONFIGURATION)
        self.assertEqual(
            [(each.rules, each.scope, each.reach, each.reach_known) for each in found],
            [
                (("LOG_*",), "paths", (), False),
                (("gen/**",), "paths", (Reached(path="gen/g.cpp", lines=1, role="product"),), True),
            ],
        )

    def test_a_line_its_reader_kept_is_not_looked_for_again(self) -> None:
        tidy = "# -bugprone-branch-clone was noisy\nChecks: >\n  bugprone-*,\n  -bugprone-branch-clone\n"
        found = _found({"a.cpp": "int a;\n", ".clang-tidy": tidy}, CONFIGURATION)
        self.assertEqual([(each.rules, each.line) for each in found], [(("bugprone-branch-clone",), 2)])

    def test_a_setting_reaches_the_files_ci_runs_its_tool_on(self) -> None:
        files = {"src/a.py": "X = 1\n", "b.py": "Y = 1\n", "ruff.toml": 'ignore = ["F401"]\n'}
        [narrow] = _found({**files, **_workflow({"run": "ruff check src"})}, CONFIGURATION)
        self.assertEqual(narrow.reach, (Reached(path="src/a.py", lines=1, role="product"),))
        # Another tool's run says nothing of this one's reach.
        [wide] = _found({**files, **_workflow({"run": "mypy src"})}, CONFIGURATION)
        self.assertEqual([reached.path for reached in wide.reach], ["a.py", "b.py", "src/a.py"])

    def test_every_rule_off_names_none_and_a_rule_not_written_out_has_no_line(self) -> None:
        [everything] = _found({"a.py": "X = 1\n", "ruff.toml": 'ignore = ["ALL"]\n'}, CONFIGURATION)
        self.assertEqual((everything.rules, everything.off, everything.line), ((), "everything", 1))
        rust = {"Cargo.toml": '[package]\nname = "a"\n', "src/lib.rs": "pub fn f() {}\n"}
        [escaped] = _found({**rust, ".cargo/mutants.toml": 'exclude_re = ["impl\\\\s+Debug"]\n'}, CONFIGURATION)
        self.assertEqual((escaped.rules, escaped.line), (("impl\\s+Debug",), 0))

    def test_a_warning_a_ci_command_turns_off_is_of_its_kind_and_its_reach_is_not_known(self) -> None:
        """Which files the command compiles is not worked out, and no reason is looked for."""
        files = {"a.c": "int a;\n", **_workflow({"run": "gcc -Wno-conversion -Wno-unused-parameter -w -c a.c"})}
        found = _found(files, CONFIGURATION)
        self.assertEqual(
            [(each.tool, each.rules, each.off, each.reach, each.reach_known, each.justified) for each in found],
            [
                ("compiler", ("-Wno-conversion",), "bug-finding rules", (), False, None),
                ("compiler", ("-Wno-unused-parameter",), "non-bug lint rules", (), False, None),
                ("compiler", (), "everything", (), False, None),
            ],
        )

    def test_a_rule_off_for_some_paths_reaches_the_files_its_glob_matches(self) -> None:
        [_, paths] = _found({**SOURCES, "ruff.toml": RUFF}, CONFIGURATION)
        self.assertEqual(
            (paths.scope, paths.rules, paths.off, paths.justified, paths.reach, paths.what),
            (
                "paths",
                ("E501",),
                "non-bug lint rules",
                False,
                (Reached(path="gen/a.py", lines=3, role="product"),),
                "gen/*",
            ),
        )


CMAKE = (
    "cmake_minimum_required(VERSION 3.20)\nproject(a CXX)\nadd_compile_options(-Wall -Wno-conversion)\n"
    "add_executable(a a.cpp)\nadd_library(b b.cpp)\ntarget_compile_options(b PRIVATE -w /wd4244)\n"
)
CXX = {"CMakeLists.txt": CMAKE, "a.cpp": "int main() { return 0; }\n", "b.cpp": "int b;\nint c;\n"}


class BuildFileTests(unittest.TestCase):
    def test_a_warning_a_build_file_turns_off_reaches_the_files_of_the_targets_it_applies_to(self) -> None:
        [conversion, every, msvc] = _found(CXX, CONFIGURATION)
        both = (Reached(path="a.cpp", lines=1, role="product"), Reached(path="b.cpp", lines=2, role="product"))
        self.assertEqual(
            conversion,
            Silence(
                category=CONFIGURATION,
                tool="compiler",
                path="CMakeLists.txt",
                line=3,
                scope="everywhere",
                rules=("-Wno-conversion",),
                off="bug-finding rules",
                justified=None,
                reach=both,
            ),
        )
        self.assertEqual(
            (every.line, every.scope, every.rules, every.off, every.reach, every.what),
            (6, "targets", (), "everything", both[1:], "b"),
        )
        self.assertEqual((msvc.rules, msvc.what, msvc.reach), (("/wd4244",), "b", both[1:]))

    def test_an_option_whose_targets_are_not_worked_out_is_listed_with_its_reach_unknown(self) -> None:
        files = {"configure.ac": "AC_INIT([a],[1])\n", "Makefile.am": "AM_CFLAGS = -Wno-unused\n", "a.c": "int a;\n"}
        [unused] = _found(files, CONFIGURATION)
        self.assertEqual((unused.rules, unused.reach, unused.reach_known), (("-Wno-unused",), (), False))

    def test_an_option_of_unknown_targets_reaches_no_file_even_where_the_build_s_files_are_known(self) -> None:
        facts = project_facts(CXX)
        option = next(each for each in facts.of(CompilerOption) if each.option == "-Wno-conversion")
        apart = Facts([*facts.all, replace(option, option="-Wno-shadow", reaches=None)])
        [shadow] = [each for each in silences(apart) if each.rules == ("-Wno-shadow",)]
        self.assertEqual((shadow.reach, shadow.reach_known), ((), False))

    def test_an_empty_file_of_a_target_is_not_reached_and_the_totals_still_add_up(self) -> None:
        facts = project_facts({**CXX, "a.cpp": ""})
        found = [each for each in silences(facts) if each.rules == ("-Wno-conversion",)]
        self.assertEqual([each.reach for each in found], [(Reached(path="b.cpp", lines=2, role="product"),)])
        self.assertEqual(totals(found, facts)[0], Total(role="product", silences=1, lines=2, of=8))

    def test_a_warning_that_finds_no_bug_is_a_lint_rule(self) -> None:
        cmake = "cmake_minimum_required(VERSION 3.20)\nproject(p CXX)\nadd_compile_options(-Wno-unused-parameter)\n"
        [unused] = _found({"CMakeLists.txt": cmake + "add_library(a a.cpp)\n", "a.cpp": "int a;\n"}, CONFIGURATION)
        self.assertEqual((unused.rules, unused.off), (("-Wno-unused-parameter",), "non-bug lint rules"))

    def test_an_option_that_turns_no_warning_off_is_none(self) -> None:
        self.assertEqual(
            _found(
                {**CXX, "CMakeLists.txt": CMAKE.replace("-Wno-conversion", "-Wextra").replace(" -w /wd4244", " -O2")},
                CONFIGURATION,
            ),
            [],
        )


def _workflow(*steps: Mapping[str, object], on: object = "pull_request", matrix: bool = False) -> dict[str, str]:
    job: dict[str, object] = {"runs-on": "ubuntu-latest", "steps": list(steps)}
    if matrix:
        job["strategy"] = {"matrix": {"py": ["3.12", "3.13"]}}
    return {"a.py": "x = 1\n", GITHUB_WORKFLOW: json.dumps({"on": on, "jobs": {"lint": job}}, indent=1)}


class CiTests(unittest.TestCase):
    def test_a_command_whose_failure_cannot_fail_the_job_is_a_silence_once_for_all_its_jobs(self) -> None:
        files = _workflow({"run": "ruff check . || true"}, {"run": "mypy .", "continue-on-error": True}, matrix=True)
        [masked, tolerated] = _found(files, CI)
        self.assertEqual(
            masked,
            Silence(
                category=CI,
                tool="ruff",
                path=GITHUB_WORKFLOW,
                line=masked.line,
                scope="command",
                off="its failure",
                justified=None,
                what="`ruff check . || true`: || true",
                jobs=("lint (3.12)", "lint (3.13)"),
            ),
        )
        self.assertGreater(tolerated.line, masked.line)
        self.assertEqual((tolerated.tool, tolerated.what), ("mypy", "`mypy .`: continue-on-error"))

    def test_a_step_that_uses_an_action_and_cannot_fail_is_one_too(self) -> None:
        [found] = _found(_workflow({"uses": "codecov/codecov-action@v5", "continue-on-error": True}), CI)
        self.assertEqual(
            (found.tool, found.what, found.jobs, found.off),
            ("codecov/codecov-action@v5", "continue-on-error", ("lint",), "its failure"),
        )

    def test_a_job_is_named_as_ci_shows_it_and_a_step_that_can_fail_is_no_silence(self) -> None:
        job = {"name": "Lint it", "runs-on": "ubuntu-latest"}
        steps = [{"uses": "actions/checkout@v4"}, {"run": "ruff check . || true"}]
        workflow = {"on": "pull_request", "jobs": {"lint": {**job, "steps": steps}}}
        found = _found({"a.py": "x = 1\n", GITHUB_WORKFLOW: json.dumps(workflow, indent=1)}, CI)
        self.assertEqual([(each.tool, each.jobs) for each in found], [("ruff", ("Lint it",))])

    def test_a_command_that_only_runs_late_is_none(self) -> None:
        """After merge or by hand it checks late, and its failure still fails its run."""
        for on in ("push", "workflow_dispatch"):
            # Outside a subtest: CI's mutation run counts no subtest failure.
            self.assertEqual(_found(_workflow({"run": "ruff check ."}, on=on), CI), [], on)

    def test_a_test_filter_that_selects_nothing_is_a_silence_of_every_test(self) -> None:
        files = {**_workflow({"run": "pytest -k nothing_matches"}), "tests/test_a.py": "def test_a(): pass\n"}
        [found] = _found(files, CI)
        self.assertEqual(
            (found.tool, found.off, found.what, found.jobs),
            (
                "pytest",
                "every test",
                "`pytest -k nothing_matches`: no test's name matches -k nothing_matches",
                ("lint",),
            ),
        )


class MarkedTests(unittest.TestCase):
    def test_each_tool_s_markers_are_counted_against_the_lines_of_the_languages_they_are_written_in(self) -> None:
        files = {
            "app.py": "import os  # noqa\nimport re  # noqa: F401\nX = 1  # noqa: E501 - a long table\n",
            "lib.py": "Y = 1\n",
            "a.cpp": "int a; // NOLINT\nint b;\n",
            "ruff.toml": 'ignore = ["F401"]\n',
        }
        facts = project_facts(files)
        found = [each for each in marked(silences(facts), facts) if each.tool in ("ruff check", "clang-tidy")]
        self.assertEqual(
            found,
            [
                Marked(tool="clang-tidy", silences=1, everything=1, unreasoned=1, of=2),
                Marked(tool="ruff check", silences=3, everything=1, unreasoned=2, of=4),
            ],
        )


class TotalTests(unittest.TestCase):
    def test_the_product_comes_first_and_a_role_with_no_file_has_no_lines(self) -> None:
        facts = project_facts({"a.py": "x = 1  # noqa: E501\n", "examples/demo/e.py": "y = 1  # noqa: E501\n"})
        found = [each for each in silences(facts) if each.tool == "ruff check"]
        self.assertEqual(
            totals(found, facts),
            (Total(role="product", silences=1, lines=1, of=1), Total(role="example", silences=1, lines=1, of=1)),
        )
        late = Silence(category=CI, tool="ruff", path="ci.yml", scope="command", off="its failure")
        self.assertEqual(totals([late], Facts()), (Total(role="no file", silences=1, lines=0, of=0),))

    def test_a_ci_script_s_silenced_lines_are_its_role_s_and_a_ci_command_reaches_no_file(self) -> None:
        files = {".github/scripts/x.py": "import os  # noqa: F401\nX = 1\n", **_workflow({"run": "make || true"})}
        facts = project_facts(files)
        found = [each for each in silences(facts) if each.tool in ("ruff check", "make")]
        self.assertEqual(
            totals(found, facts),
            (
                Total(role="product", silences=0, lines=0, of=1),
                Total(role="ci", silences=1, lines=1, of=15),
                Total(role="no file", silences=1, lines=0, of=0),
            ),
        )

    def test_code_named_auxiliary_is_counted_apart_from_the_product(self) -> None:
        # The product is most of the code, or the failsafe would keep what is named as product.
        files = {"src/a.py": "x = 1  # noqa: E501\n" + "w = 0\n" * 39, "gen/g.py": "y = 1  # noqa: E501\nz = 2\n"}
        with temp_project(files) as root:
            facts = make_context(root, auxiliary=("gen/",)).facts
        found = [each for each in silences(facts) if each.tool == "ruff check"]
        self.assertEqual(
            [(each.path, each.reach[0].role) for each in found], [("gen/g.py", "auxiliary"), ("src/a.py", "product")]
        )
        self.assertEqual(
            totals(found, facts),
            (Total(role="product", silences=1, lines=1, of=40), Total(role="auxiliary", silences=1, lines=1, of=2)),
        )

    def test_a_marker_for_the_rest_of_a_file_leaves_the_lines_above_it_to_their_own_markers(self) -> None:
        source = "a = 1  # noqa: F401\n# fmt: off\nb = 2\nc = 3  # noqa: F401\nd = 4\n"
        facts = project_facts({"m.py": source})
        found = [each for each in silences(facts) if each.tool in ("ruff check", "black")]
        self.assertEqual(totals(found, facts), (Total(role="product", silences=3, lines=5, of=5),))
        # A setting that covers the whole file is not undone by the smaller reach listed after it.
        every = project_facts({"m.py": source, "ruff.toml": '[lint]\nignore = ["E501"]\n'})
        found = [each for each in silences(every) if each.tool in ("ruff check", "black")]
        self.assertEqual(totals(found, every)[0], Total(role="product", silences=4, lines=5, of=7))
        self.assertEqual(totals(reversed(found), every)[0], Total(role="product", silences=4, lines=5, of=7))

    def test_code_the_failsafe_keeps_as_product_is_the_product_s_here_too(self) -> None:
        """All the code named auxiliary: the report keeps it as the product, and so do the totals."""
        with temp_project({"pkg/m.py": "y = 1  # noqa: E501\n"}) as root:
            facts = make_context(root, auxiliary=("pkg/",)).facts
        found = [each for each in silences(facts) if each.tool == "ruff check"]
        self.assertEqual(totals(found, facts), (Total(role="product", silences=1, lines=1, of=1),))

    def test_a_language_only_tests_use_leaves_its_files_with_the_tests(self) -> None:
        """What the tests alone are written in is auxiliary to the report, but its files' role here is still `test`."""
        files = {"src/m.py": "x = 1\n" * 40, "tests/test_m.py": "y = 1  # noqa: E501\n", "tests/run.sh": "true\n"}
        facts = project_facts(files)
        found = [each for each in silences(facts) if each.tool == "ruff check"]
        self.assertEqual(
            totals(found, facts),
            (Total(role="product", silences=0, lines=0, of=40), Total(role="test", silences=1, lines=1, of=2)),
        )

    def test_a_file_whose_lines_are_counted_another_way_has_no_more_silenced_than_it_has(self) -> None:
        """A marker's line counts carriage returns and form feeds as line ends; a file's lines are its newlines."""
        source = "a = 1  # noqa: F401\rb = 2  # noqa: F401\rc = 3  # noqa: F401\r# fmt: off\rd = 4\n"
        facts = project_facts({"m.py": source})
        found = [each for each in silences(facts) if each.tool in ("ruff check", "black")]
        self.assertEqual([each.reach[0].lines for each in found if each.tool == "black"], [1])
        self.assertEqual(totals(found, facts), (Total(role="product", silences=4, lines=1, of=1),))

    def test_a_language_named_auxiliary_is_counted_apart_too(self) -> None:
        with temp_project({"a.c": "int a; // NOLINT\n" + "int b;\n" * 39, "tool.py": "y = 1  # noqa: E501\n"}) as root:
            facts = make_context(root, auxiliary=("python",)).facts
        roles = {reached.path: reached.role for each in silences(facts) for reached in each.reach}
        self.assertEqual(roles, {"a.c": "product", "tool.py": "auxiliary"})

    def test_silences_and_silenced_lines_are_counted_by_the_role_of_the_code_they_reach(self) -> None:
        """A file's lines count once, however many silences reach it: all of them where one covers the file. A
        role's lines are those of its every file, settings and workflows too."""
        files = {
            "ruff.toml": 'ignore = ["F401"]\n',
            "app.py": "import os  # noqa: F401\nimport re  # noqa: F401\nX = 1\nY = 2\n",
            "lib.py": "x = 1  # noqa: E501\ny = 2  # noqa: E501\nz = 3\n",
            "tests/test_a.py": "import os\n",
            **_workflow({"run": "ruff check . || true"}),
        }
        facts = project_facts({key: value for key, value in files.items() if key != "a.py"})
        found = [each for each in silences(facts) if each.tool in ("ruff check", "ruff")]
        self.assertEqual(
            totals(found, facts),
            (
                Total(role="product", silences=5, lines=7, of=8),
                Total(role="ci", silences=0, lines=0, of=13),
                Total(role="test", silences=1, lines=1, of=1),
                Total(role="no file", silences=1, lines=0, of=0),
            ),
        )
        inline = [each for each in found if each.category == INLINE]
        self.assertEqual(
            totals(inline, facts),
            (
                Total(role="product", silences=4, lines=4, of=8),
                Total(role="ci", silences=0, lines=0, of=13),
                Total(role="test", silences=0, lines=0, of=1),
            ),
        )


class UnreadTests(unittest.TestCase):
    def test_what_was_not_read_is_listed_once_with_its_line(self) -> None:
        job = Unknown(
            origin=Origin(path="ci.yml", span=Span(4)), subject="the build job", reason="no steps", hides="jobs"
        )
        self.assertEqual(
            unread(Facts([job, job])),
            (Unread(path="ci.yml", line=4, subject="the build job", reason="no steps", hides="jobs"),),
        )


if __name__ == "__main__":
    unittest.main()
