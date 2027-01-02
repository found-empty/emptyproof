"""Reading manifests: JSON or YAML documents that are mappings (#913)."""

from __future__ import annotations

import unittest

from emptyproof.facts import Origin
from emptyproof.facts.manifests import Unreadable, read_json, read_mapping, read_toml
from emptyproof.parsing import Span


class ReadMappingTests(unittest.TestCase):
    def test_a_json_or_yaml_mapping(self) -> None:
        for text in ('{"name": "x"}', "name: x\n", '{\t"name": "x"}'):
            with self.subTest(text=text):
                self.assertEqual(read_mapping(text), {"name": "x"})

    def test_anything_else_is_none(self) -> None:
        for text in ("[1, 2]\n", "just text\n", "a: [\n", "5\n"):
            with self.subTest(text=text):
                self.assertIsNone(read_mapping(text))


class UnreadableTests(unittest.TestCase):
    def test_what_stands_for_an_unreadable_manifest_says_why_and_where(self) -> None:
        for read, text, reason, span in (
            (read_toml, "a = 1\nb = = 2\n", "Invalid value", Span(2, 5)),
            (read_json, '{"a": 1,\n "b": }\n', "Expecting value", Span(2, 7)),
        ):
            with self.subTest(read=read.__name__):
                found = read(text)
                unknown = found.unknown("m", "the task x") if isinstance(found, Unreadable) else None
                self.assertEqual(
                    (unknown and unknown.reason, unknown and unknown.origin), (reason, Origin(path="m", span=span))
                )
        self.assertEqual(Unreadable(ValueError("no")).unknown("m", "the task x").origin, Origin(path="m"))
