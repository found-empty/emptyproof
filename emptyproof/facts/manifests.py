"""Parsing the project's TOML and JSON files: the one place that calls the parsers (ruff TID251 bans them elsewhere).

`load_*` raise `ValueError` for a file that does not parse; `read_*` return it as `Unreadable`, so a caller can't take
it for "none".
"""

from __future__ import annotations

import configparser
import json
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial

from emptyproof import yaml_support
from emptyproof.facts import Origin, Unknown
from emptyproof.text import strip_json_comments


@dataclass(frozen=True, slots=True)
class Unreadable:
    """A file that does not parse, with the parser's error."""

    error: ValueError

    def unknown(self, path: str, subject: str) -> Unknown:
        """What it stands for when the commands a CI step runs come from it."""
        return Unknown(origin=Origin(path=path), subject=subject, reason=str(self.error), hides="commands")


def load_toml(text: str) -> dict[str, object]:
    return tomllib.loads(text)


def read_toml(text: str) -> dict[str, object] | Unreadable:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        return Unreadable(error)


def load_json(text: str, *, comments: bool = False) -> object:
    """A JSON document (JSONC with `comments`)."""
    return json.loads(strip_json_comments(text) if comments else text)


def read_json(text: str, *, comments: bool = False) -> object:
    try:
        return load_json(text, comments=comments)
    except ValueError as error:
        return Unreadable(error)


def read_mapping(text: str) -> Mapping[str, object] | None:
    """A JSON or YAML document that is a mapping (a descriptor, an API description); None if it does not parse or is
    no mapping (#913)."""
    document = read_json(text)
    if isinstance(document, Unreadable):
        try:
            document = yaml_support.load(text)
        except yaml_support.YamlError:
            return None
    return document if isinstance(document, dict) else None


# A key given twice keeps its last value, and one may have no value, as git's and Meson's own readers take it.
ini_parser = partial(configparser.RawConfigParser, strict=False, allow_no_value=True)
# What starts a comment after a value, after a space, where the format has such comments (git's).
_INLINE_COMMENTS = (";", "#")


def ini_sections(text: str, source: str = "<string>", *, comments: bool = False) -> dict[str, dict[str, str]]:
    """The sections of an INI text, each a table of its keys ("" for one with no value); a ValueError naming `source`
    when it does not parse. With `comments`, a value ends where a comment starts."""
    parser = ini_parser(inline_comment_prefixes=_INLINE_COMMENTS if comments else None)
    try:
        parser.read_string(text, source=source)
    except configparser.Error as error:
        raise ValueError(str(error)) from error
    return {name: {key: value or "" for key, value in parser[name].items()} for name in parser.sections()}


def nested(document: object, *keys: str) -> object:
    """The value at `keys` in nested tables; None when one is missing."""
    for key in keys:
        document = document.get(key) if isinstance(document, Mapping) else None
    return document


def table_at(document: object, *keys: str) -> Mapping[str, object]:
    """The table at `keys`; empty when missing or not a table."""
    found = nested(document, *keys)
    return found if isinstance(found, Mapping) else {}


__all__ = [
    "Unreadable",
    "ini_parser",
    "ini_sections",
    "load_json",
    "load_toml",
    "nested",
    "read_json",
    "read_mapping",
    "read_toml",
    "table_at",
]
