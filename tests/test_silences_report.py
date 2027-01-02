"""Upstream #974: `--silences` and `emptyproof.api.silences`, in each format."""

from __future__ import annotations

import dataclasses
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict
from unittest.mock import patch

from emptyproof import __version__, api
from emptyproof.cli import _parser, main
from emptyproof.silences import CI, CONFIGURATION, INLINE, Marked, Silence, Total, Unread
from emptyproof.views import html as html_view
from emptyproof.views import silences as silences_view
from tests.support import GITHUB_WORKFLOW, temp_project

WORKFLOW = {
    "on": "pull_request",
    "jobs": {"lint": {"runs-on": "ubuntu-latest", "steps": [{"run": "ruff check . || true"}]}},
}
FILES = {
    "ruff.toml": '[lint]\nignore = ["F401"]  # re-exports\n[lint.per-file-ignores]\n"gen/*" = ["E501"]\n',
    "app.py": (
        "import os  # noqa: F401 - the plugin imports it\nimport re  # noqa: F401 - the plugin imports it\n"
        "X = 1  # noqa\n"
    ),
    "gen/a.py": "Y = 1\nZ = 2\n",
    GITHUB_WORKFLOW: json.dumps(WORKFLOW),
}
TEXT = """\
Silences: 9, reaching 5 of 10 lines

Configuration (one line here silences many files):
  ruff.toml:2: ruff check F401 off everywhere (bug-finding rules, with a reason)
    reaches 2 files, 5 lines: app.py (3 lines), gen/a.py (2 lines)
  ruff.toml:4: ruff check E501 off for gen/* (non-bug lint rules, no reason)
    reaches 1 file, 2 lines: gen/a.py (2 lines)

Inline:
  flake8: 3 silences (1 of everything, 1 with no reason; 600.0 per thousand lines)
    "- the plugin imports it" (2: app.py:1, app.py:2)
    no reason (app.py:3)
  ruff check: 3 silences (1 of everything, 1 with no reason; 600.0 per thousand lines)
    "- the plugin imports it" (2: app.py:1, app.py:2)
    no reason (app.py:3)

CI (a failure that cannot fail the job, or tests left out):
  .github/workflows/ci.yml:1: ruff: `ruff check . || true`: || true (job lint)

Totals (a file's lines count once):
  product: 8 silences reach 5 of 9 lines
  ci: 0 silences reach 0 of 1 line
  no file: 1 silence
"""

# The second silence of `FILES`, as the JSON has it.
RECORD = {
    "category": "configuration",
    "tool": "ruff check",
    "path": "ruff.toml",
    "line": 4,
    "scope": "paths",
    "rules": ["E501"],
    "off": "non-bug lint rules",
    "reason": "",
    "justified": False,
    "reach": [{"path": "gen/a.py", "lines": 2, "role": "product"}],
    "reach_known": True,
    "what": "gen/*",
    "jobs": [],
}


def _shown(*options: str) -> str:
    with temp_project(FILES) as root, redirect_stdout(io.StringIO()) as out:
        status = main([str(root), "--silences", *options])
    return out.getvalue() if status == 0 else f"exit {status}"


class ReportTests(unittest.TestCase):
    maxDiff = None

    def test_the_text_lists_configuration_first_then_inline_by_reason_then_ci_and_the_totals(self) -> None:
        self.assertEqual(_shown(), TEXT)

    def test_the_api_gives_the_same_report_and_every_record(self) -> None:
        with temp_project(FILES) as root:
            analysis = api.analyse(root)
            found = api.silences(analysis)
            self.assertEqual(api.render_silences(analysis), TEXT)
            self.assertEqual(api.render_silences(analysis, "json"), _shown("--format", "json"))
        self.assertEqual(len(found.silences), 9)
        self.assertEqual(found.as_dict()["version"], api.JSON_FORMATS["silences"])

    def test_markdown_has_a_heading_for_each_part_and_a_list_under_it(self) -> None:
        shown = _shown("--format", "markdown")
        self.assertTrue(shown.startswith("# Silences: 9, reaching 5 of 10 lines\n\n## Configuration (one line here"))
        self.assertIn(
            "\n- ruff.toml:4: ruff check E501 off for gen/* (non-bug lint rules, no reason)\n"
            "  - reaches 1 file, 2 lines: gen/a.py (2 lines)\n\n## Inline\n\n- flake8: 3 silences",
            shown,
        )
        self.assertTrue(
            shown.endswith(
                "\n## Totals (a file's lines count once)\n\n- product: 8 silences reach 5 of 9 lines\n"
                "- ci: 0 silences reach 0 of 1 line\n- no file: 1 silence\n"
            )
        )

    def test_html_is_one_page_with_each_part_and_what_is_written_escaped(self) -> None:
        shown = _shown("--format", "html")
        self.assertTrue(shown.startswith("<!DOCTYPE html>"))
        self.assertIn("<title>Silences · emptyproof</title>", shown)
        self.assertIn("<h1>Silences: 9, reaching 5 of 10 lines</h1>", shown)
        self.assertIn("<section><h2>CI (a failure that cannot fail the job, or tests left out)</h2><ul><li>", shown)
        self.assertIn("ruff: `ruff check . || true`: || true (job lint)</li>", shown)
        self.assertIn(
            "<li>&quot;- the plugin imports it&quot; (2: app.py:1, app.py:2)</li><li>no reason (app.py:3)</li></ul>",
            shown,
        )
        self.assertIn("<section><h2>Totals (a file&#x27;s lines count once)</h2>", shown)

    def test_it_is_no_analysis_so_the_gates_refuse_it(self) -> None:
        with temp_project(FILES) as root, redirect_stderr(io.StringIO()) as said:
            status = main([str(root), "--silences", "--min-completeness", "50"])
        self.assertEqual(status, 2)
        self.assertIn("--require and --min-completeness need the analysis, not --silences", said.getvalue())

    def test_a_project_with_no_silence_says_so(self) -> None:
        with temp_project({"a.py": "X = 1\n"}) as root, redirect_stdout(io.StringIO()) as out:
            main([str(root), "--silences"])
        self.assertEqual(
            out.getvalue(),
            "Silences: 0, reaching 0 of 1 line\n\n"
            "Totals (a file's lines count once):\n  product: 0 silences reach 0 of 1 line\n",
        )

    def test_the_json_holds_one_record_for_each_silence_and_the_totals(self) -> None:
        shown = json.loads(_shown("--format", "json"))
        self.assertEqual((shown["format"], shown["version"], len(shown["silences"])), ("silences", "1", 9))
        self.assertEqual(shown["silences"][1], RECORD)
        self.assertEqual(
            shown["inline"][0], {"tool": "flake8", "silences": 3, "everything": 1, "unreasoned": 1, "of": 5}
        )
        self.assertEqual(
            shown["totals"],
            [
                {"role": "product", "silences": 8, "lines": 5, "of": 9},
                {"role": "ci", "silences": 0, "lines": 0, "of": 1},
                {"role": "no file", "silences": 1, "lines": 0, "of": 0},
            ],
        )


def _silence(category: str, **fields: object) -> Silence:
    given: dict[str, object] = {"tool": "tool", "path": "a.cfg", "scope": "everywhere", "off": "everything", **fields}
    return Silence(category=category, **given)  # type: ignore[arg-type]  # the fields are given by name in each test


class ViewTests(unittest.TestCase):
    """The report's wording, from records given by hand: what the project above does not have."""

    maxDiff = None

    def test_a_setting_with_no_line_no_rule_or_no_reach_says_so(self) -> None:
        found = [
            _silence(CONFIGURATION, justified=None),
            _silence(CONFIGURATION, justified=None, scope="targets", what="b", reach_known=False, line=4),
            _silence(CONFIGURATION, rules=("A", "B"), scope="paths", what="gen/*", off="bug-finding rules"),
            _silence(CONFIGURATION, rules=("impl Debug",), scope="paths", justified=True),
        ]
        self.assertEqual(
            silences_view.text(found, [], [], []),
            "Silences: 4, reaching 0 of 0 lines\n\nConfiguration (one line here silences many files):\n"
            "  a.cfg: tool every warning off everywhere (everything)\n    reaches no file\n"
            "  a.cfg:4: tool every warning off for target b (everything)\n    reach not worked out\n"
            "  a.cfg: tool A B off for gen/* (bug-finding rules, no reason)\n    reaches no file\n"
            "  a.cfg: tool impl Debug off for what it matches (everything, with a reason)\n    reaches no file\n",
        )

    def test_one_silence_is_worded_as_the_report_words_it(self) -> None:
        setting = _silence(CONFIGURATION, rules=("A",), scope="paths", what="gen/*", off="bug-finding rules")
        command = _silence(CI, path="ci.yml", line=3, scope="command", what="`x || true`: || true", jobs=("lint",))
        late = Unread(path="ci.yml", line=4, subject="the build job", reason="its matrix is computed", hides="jobs")
        self.assertEqual(
            [api.silence_lines(each) for each in (setting, command, late, dataclasses.replace(late, line=0))],
            [
                ("a.cfg: tool A off for gen/* (bug-finding rules, no reason)", "reaches no file"),
                ("ci.yml:3: tool: `x || true`: || true (job lint)",),
                ("ci.yml:4: the build job: its matrix is computed", "may hide jobs"),
                ("ci.yml: the build job: its matrix is computed", "may hide jobs"),
            ],
        )

    def test_an_inline_silence_says_what_it_turns_off_what_it_covers_and_its_reason(self) -> None:
        line = _silence(INLINE, path="a.py", line=2, scope="line", rules=("E1", "E2"), off="bug-finding rules")
        self.assertEqual(
            [
                api.silence_lines(each)
                for each in (
                    dataclasses.replace(line, reason="- generated", justified=True),
                    line,
                    _silence(INLINE, path="a.py", scope="file", justified=None),
                )
            ],
            [
                ("a.py:2: tool E1 E2 off for the line (bug-finding rules)", '"- generated"'),
                ("a.py:2: tool E1 E2 off for the line (bug-finding rules)", "no reason"),
                ("a.py: tool every warning off for the file (everything)",),
            ],
        )

    def test_reasons_of_as_many_places_are_in_their_own_order_under_a_part_with_no_note(self) -> None:
        found = [
            _silence(INLINE, path="a.py", line=1, scope="line", reason="b", justified=True),
            _silence(INLINE, path="a.py", line=2, scope="line", reason="a", justified=True),
        ]
        counts = [Marked(tool="tool", silences=2, everything=2, unreasoned=0, of=4)]
        self.assertEqual(
            silences_view.text(found, counts, [], []),
            "Silences: 2, reaching 0 of 0 lines\n\nInline:\n"
            "  tool: 2 silences (2 of everything, 0 with no reason; 500.0 per thousand lines)\n"
            '    "a" (a.py:2)\n    "b" (a.py:1)\n',
        )

    def test_one_job_or_several_and_one_silence_or_several_are_worded_apart(self) -> None:
        found = [
            _silence(CI, path="ci.yml", line=3, scope="command", what="`x || true`: || true", jobs=("lint", "test")),
            _silence(CI, path="ci.yml", line=9, scope="command", what="`y || true`: || true", jobs=("lint",)),
        ]
        totals = [Total(role="product", silences=1, lines=2, of=5), Total(role="test", silences=2, lines=1, of=1)]
        self.assertEqual(
            silences_view.text(found, [], totals, []),
            "Silences: 2, reaching 3 of 6 lines\n\nCI (a failure that cannot fail the job, or tests left out):\n"
            "  ci.yml:3: tool: `x || true`: || true (jobs lint, test)\n"
            "  ci.yml:9: tool: `y || true`: || true (job lint)\n\n"
            "Totals (a file's lines count once):\n"
            "  product: 1 silence reaches 2 of 5 lines\n  test: 2 silences reach 1 of 1 line\n",
        )

    def test_the_html_page_lists_each_entry_with_what_is_under_it(self) -> None:
        found = [_silence(CONFIGURATION, justified=None), _silence(CONFIGURATION, justified=None, line=4)]
        shown = silences_view.html(found, [], [], [], "1.2.3")
        self.assertIn(
            '<ul><li>a.cfg: tool every warning off everywhere (everything)<ul class="under"><li>reaches no file</li>'
            "</ul></li><li>a.cfg:4: tool",
            shown,
        )
        self.assertIn('<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>Silences', shown)
        self.assertIn('<nav aria-label="Sections"></nav>', shown)
        self.assertIn("<footer>Generated by emptyproof 1.2.3.</footer>", shown)

    def test_a_page_has_the_links_it_is_given(self) -> None:
        shown = html_view.page("T", "<p>b</p>", "1.2.3", '<a href="#x">X</a>')
        self.assertIn('<nav aria-label="Sections"><a href="#x">X</a></nav>', shown)
        self.assertIn("<main><p>b</p></main>\n<footer>Generated by emptyproof 1.2.3.</footer>", shown)


class EdgeTests(unittest.TestCase):
    def test_the_version_is_the_format_s_and_the_page_names_the_emptyproof_that_ran(self) -> None:
        with temp_project(FILES) as root:
            analysis = api.analyse(root)
            self.assertEqual(api.silences(analysis).version, "1")
            footer = f"<footer>Generated by emptyproof {__version__}.</footer>"
            self.assertIn(footer, api.render_silences(analysis, "html"))
            self.assertTrue(api.render_silences(analysis, "json").startswith('{\n  "format": "silences",\n'))
            with self.assertRaises(api.UsageError) as refused:
                api.render_silences(analysis, "yaml")  # type: ignore[arg-type]  # the wrong format is the test
        self.assertEqual(str(refused.exception), "unknown format 'yaml': one of text, markdown, json, html")
        self.assertIn(footer, _shown("--format", "html"))

    def test_what_was_not_read_is_listed_as_it_may_hide_silences(self) -> None:
        """Upstream #975: no view reports "none" where a file was not read."""
        files = {"app.py": "X = 1\n", "ruff.toml": "[lint\nignore = [\n"}
        with temp_project(files) as root:
            found = api.silences(api.analyse(root))
        [unread] = found.incomplete
        self.assertEqual((unread.path, unread.subject, unread.hides), ("ruff.toml", "the ruff settings", "settings"))
        self.assertEqual(found.as_dict()["incomplete"], [asdict(unread)])
        shown = silences_view.text(found.silences, found.inline, found.totals, found.incomplete)
        self.assertEqual(
            shown,
            "Silences: 0, reaching 0 of 3 lines\n\nNot read (silences there are not listed):\n"
            f"  ruff.toml: the ruff settings: {unread.reason}\n\nTotals (a file's lines count once):\n"
            "  product: 0 silences reach 0 of 3 lines\n",
        )

    def test_what_was_not_read_has_its_line_where_one_is_known(self) -> None:
        late = Unread(path="ci.yml", line=4, subject="the build job", reason="its matrix is computed", hides="jobs")
        shown = silences_view.markdown([], [], [], [late])
        self.assertEqual(
            shown,
            "# Silences: 0, reaching 0 of 0 lines\n\n## Not read (silences there are not listed)\n\n"
            "- ci.yml:4: the build job: its matrix is computed\n",
        )

    def test_what_one_file_hides_for_one_reason_is_one_line(self) -> None:
        bad = [
            Unread(
                path="pyproject.toml",
                line=0,
                subject=f"the {tool} settings",
                reason="line 3: a key twice",
                hides="settings",
            )
            for tool in ("ruff", "black")
        ]
        other = Unread(path="pyproject.toml", line=0, subject="the mypy settings", reason="no table", hides="settings")
        shown = silences_view.text([], [], [], [*bad, other])
        self.assertEqual(
            shown,
            "Silences: 0, reaching 0 of 0 lines\n\nNot read (silences there are not listed):\n"
            "  pyproject.toml: the ruff settings, the black settings: line 3: a key twice\n"
            "  pyproject.toml: the mypy settings: no table\n",
        )

    def test_html_names_a_file_to_write_the_page_to(self) -> None:
        with temp_project(FILES) as root, redirect_stdout(io.StringIO()) as out:
            page = root / "silences.html"
            main([str(root), "--silences", "--html", str(page)])
            written = page.read_text(encoding="utf-8")
        self.assertEqual(out.getvalue(), TEXT)
        self.assertIn("<h1>Silences: 9, reaching 5 of 10 lines</h1>", written)
        self.assertIn(f"<footer>Generated by emptyproof {__version__}.</footer>", written)

    def test_a_dump_is_still_indented_json(self) -> None:
        with temp_project(FILES) as root, redirect_stdout(io.StringIO()) as out:
            main([str(root), "--map"])
        self.assertTrue(out.getvalue().startswith('{\n  "format": "map",\n'), out.getvalue()[:40])

    def test_the_terminal_view_is_given_the_project_and_the_checks(self) -> None:
        with temp_project(FILES) as root, patch("emptyproof.cli.tui_view.run", return_value=7) as run:
            status = main([str(root), "--tui", "--only", "code-formatting"])
            resolved = root.resolve()  # as the project resolves its root (a link, a short name)
        [(context, selected)] = [call.args for call in run.call_args_list]
        self.assertEqual(
            (status, context.project.root, [check.name for check in selected]),
            (7, resolved, ["code-formatting"]),
        )

    def test_each_listing_option_says_what_it_prints(self) -> None:
        shown = " ".join(_parser().format_help().split())
        for said in (
            "--support-matrix print what each check recognises for each ecosystem (markdown; as JSON with --format "
            "json) and exit",
            "--list list the checks (as JSON: with what each applies to; as markdown: a table with the same)",
            "--map print the detected project structure as JSON and exit",
            "--silences print every way the project silences its own checks, with what each reaches, and exit (see "
            "--format)",
            "--explain CHECK explain a check: what it looks for, why it matters, and the tools it recognises for each "
            "language",
        ):
            self.assertIn(said, shown)


if __name__ == "__main__":
    unittest.main()
