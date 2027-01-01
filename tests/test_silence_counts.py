"""Upstream #1033: the silences counted by category and tool, and compared against a baseline."""

from __future__ import annotations

import json
import unittest

from emptyproof import api
from emptyproof.api import Changed, SilenceCount, SilenceCounts, Unread
from tests.support import temp_project
from tests.test_output_schemas import schema_errors
from tests.test_silences import RUFF, SOURCES

PROJECT = {**SOURCES, "ruff.toml": RUFF, "lib.py": "import sys  # noqa\nimport re  # type: ignore\n"}


def _counts(*counts: tuple[str, str, int]) -> SilenceCounts:
    found = tuple(SilenceCount(category=category, tool=tool, silences=silences) for category, tool, silences in counts)
    return SilenceCounts(version="1", counts=found, incomplete=())


def _counted(files: dict[str, str]) -> SilenceCounts:
    with temp_project(files) as root:
        return api.silence_counts(api.silences(api.analyse(root, scored=False)))


class CountTests(unittest.TestCase):
    def test_each_category_and_tool_has_one_count_in_one_order(self) -> None:
        found = _counted(PROJECT)
        self.assertEqual(
            [(each.category, each.tool, each.silences) for each in found.counts],
            [
                ("configuration", "ruff check", 2),
                ("inline", "flake8", 2),
                ("inline", "mypy", 1),
                ("inline", "ruff check", 2),
            ],
        )
        self.assertEqual((found.version, found.incomplete), ("1", ()))

    def test_what_was_not_read_is_carried_so_that_fewer_is_not_taken_for_known(self) -> None:
        found = _counted({**PROJECT, "pyproject.toml": "[tool.ruff\n"})
        self.assertEqual({(each.path, each.hides) for each in found.incomplete}, {("pyproject.toml", "settings")})
        self.assertEqual(found.counts, _counted(PROJECT).counts)

    def test_the_json_form_follows_its_schema_and_reads_back_the_same(self) -> None:
        found = _counted({**PROJECT, "pyproject.toml": "[tool.ruff\n"})
        shown = found.as_dict()
        self.assertEqual((shown["format"], shown["version"]), ("silence-counts", "1"))
        self.assertEqual(schema_errors(shown, "silence-counts"), [])
        self.assertEqual(api.read_silence_counts(json.dumps(shown)), found)


def _with(count: dict[str, object] | None = None, /, **top: object) -> str:
    """A baseline's text with one count's fields, or the document's, replaced."""
    good = _counts(("inline", "mypy", 1)).as_dict()
    counts = [{"category": "inline", "tool": "mypy", "silences": 1, **count}] if count is not None else []
    return json.dumps({**good, **({"silence-counts": counts} if counts else {}), **top})


UNREAD = {"path": "a.toml", "line": 1, "subject": "a", "reason": "b", "hides": "settings"}
REFUSED = {
    "{": "not JSON",
    "[" * 100_000: "not JSON",
    "[]": "not an object",
    _with(format="silences"): "its format is 'silences', not 'silence-counts'",
    _with(version="2"): "its version is '2', and this emptyproof reads '1'",
    _with(extra=1): "it has 'extra', which is no part of it",
    _with(incomplete=None): "its 'incomplete' is no list",
    _with(extra=None): "it has 'extra', which is no part of it",
    _with({"tool": 3}): "a count's 'tool' is no text",
    _with({"silences": "1"}): "a count's 'silences' is no number",
    _with({"silences": True}): "a count's 'silences' is no number",
    _with({"silences": 0}): "a count's 'silences' is below 1",
    _with({"category": "bogus"}): "a count's 'category' is 'bogus', not one of configuration, inline, ci",
    _with({"extra": 1}): "a count has 'extra', which is no part of it",
    _with(**{"silence-counts": [{"category": "inline"}]}): "a count lacks 'tool'",
    _with(**{"silence-counts": ["inline"]}): "a count is no object",
    _with(**{"silence-counts": {"category": "inline"}}): "its 'silence-counts' is no list",
    _with(incomplete=UNREAD): "its 'incomplete' is no list",
    _with(**{"silence-counts": [{"category": "inline", "tool": "mypy", "silences": n} for n in (1, 9)]}): (
        "inline mypy is counted twice"
    ),
    _with(incomplete=[{**UNREAD, "line": -1}]): "something not read's 'line' is below 0",
    _with(incomplete=[{**UNREAD, "line": False}]): "something not read's 'line' is no number",
    json.dumps({"format": "silence-counts", "version": "1", "incomplete": []}): "it lacks 'silence-counts'",
}


class ReadTests(unittest.TestCase):
    def test_what_is_no_baseline_is_refused_with_its_reason(self) -> None:
        for text, why in REFUSED.items():
            with self.assertRaises(api.UsageError) as raised:
                api.read_silence_counts(text)
            self.assertEqual(str(raised.exception), f"not a baseline of silence counts: {why}", text[:80])

    def test_everything_refused_breaks_the_schema_or_counts_twice(self) -> None:
        for text, why in REFUSED.items():
            if why not in ("not JSON", "inline mypy is counted twice"):
                self.assertNotEqual(schema_errors(json.loads(text), "silence-counts"), [], why)

    def test_counts_are_read_in_one_order_whatever_the_file_s(self) -> None:
        ordered = _counts(("ci", "ruff check", 2), ("inline", "mypy", 1))
        backwards = _counts(("inline", "mypy", 1), ("ci", "ruff check", 2))
        self.assertEqual(api.read_silence_counts(json.dumps(backwards.as_dict())), ordered)

    def test_what_was_not_read_is_read_back(self) -> None:
        self.assertEqual(api.read_silence_counts(_with(incomplete=[UNREAD])).incomplete, (Unread(**UNREAD),))  # type: ignore[arg-type]  # the fixture's values


class CompareTests(unittest.TestCase):
    BEFORE = _counts(("inline", "mypy", 3), ("inline", "ruff check", 2), ("ci", "clang-tidy", 1))
    NOW = _counts(("configuration", "mypy", 1), ("inline", "mypy", 4), ("inline", "ruff check", 1))

    def test_each_count_that_rose_and_each_that_fell_is_named_whatever_the_others_did(self) -> None:
        found = api.compare_silence_counts(self.BEFORE, self.NOW)
        self.assertEqual(
            found.rose,
            (
                Changed(category="configuration", tool="mypy", before=0, now=1),
                Changed(category="inline", tool="mypy", before=3, now=4),
            ),
        )
        self.assertEqual(
            found.fell,
            (
                Changed(category="ci", tool="clang-tidy", before=1, now=0),
                Changed(category="inline", tool="ruff check", before=2, now=1),
            ),
        )

    def test_nothing_changed_is_neither(self) -> None:
        found = api.compare_silence_counts(self.BEFORE, self.BEFORE)
        self.assertEqual((found.rose, found.fell), ((), ()))

    def test_lowering_lowers_what_fell_raises_nothing_and_drops_what_is_gone(self) -> None:
        lowered = api.lower_silence_counts(self.BEFORE, self.NOW)
        self.assertEqual(lowered, _counts(("inline", "mypy", 3), ("inline", "ruff check", 1)))

    def test_lowering_carries_what_is_not_read_now(self) -> None:
        now = _counted({**PROJECT, "pyproject.toml": "[tool.ruff\n"})
        self.assertEqual(api.lower_silence_counts(self.BEFORE, now).incomplete, now.incomplete)


if __name__ == "__main__":
    unittest.main()
