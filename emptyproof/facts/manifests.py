"""Parsing the project's TOML and JSON files: the one place that calls the parsers (ruff TID251 bans them elsewhere).

`load_*` raise `ParseError`, with the place, for a file that does not parse; `read_*` return it as `Unreadable`, so a
caller can't take it for "none".
"""

from __future__ import annotations

import configparser
import json
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial

from emptyproof import yaml_support
from emptyproof.facts import Origin, Unknown
from emptyproof.parsing import ParseError, where
from emptyproof.text import strip_json_comments


@dataclass(frozen=True, slots=True)
class Unreadable:
    """A file that does not parse, with the parser's error."""

    error: ValueError

    def unknown(self, path: str, subject: str) -> Unknown:
        """What it stands for when the commands a CI step runs come from it."""
        origin = Origin(path=path, span=where(self.error))
        return Unknown(origin=origin, subject=subject, reason=str(self.error), hides="commands")


# The position tomllib writes into its message (Python 3.14 also sets `lineno` and `colno`).
_TOML_POSITION = re.compile(r" \(at line (\d+), column (\d+)\)$")


def load_toml(text: str) -> dict[str, object]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        message, position = str(error), _TOML_POSITION.search(str(error))
        if position is None:
            raise ParseError(message) from error
        raise ParseError(message[: position.start()], int(position[1]), int(position[2])) from error


def read_toml(text: str) -> dict[str, object] | Unreadable:
    try:
        return load_toml(text)
    except ParseError as error:
        return Unreadable(error)


def load_json(text: str, *, comments: bool = False) -> object:
    """A JSON document (JSONC with `comments`)."""
    try:
        return json.loads(strip_json_comments(text) if comments else text)
    except json.JSONDecodeError as error:
        raise ParseError(error.msg, error.lineno, error.colno) from error


def read_json(text: str, *, comments: bool = False) -> object:
    try:
        return load_json(text, comments=comments)
    except ParseError as error:
        return Unreadable(error)


def read_mapping(text: str) -> Mapping[str, object] | None:
    """A JSON or YAML document that is a mapping (a descriptor, an API description); None if it does not parse or is
    no mapping (#913)."""
    document = read_json(text)
    if isinstance(document, Unreadable):
        document = yaml_support.loaded(text)
    return document if isinstance(document, dict) else None


# A key given twice keeps its last value, and one may have no value, as git's and Meson's own readers take it.
ini_parser = partial(configparser.RawConfigParser, strict=False, allow_no_value=True)
# What starts a comment after a value, after a space, where the format has such comments (git's).
_INLINE_COMMENTS = (";", "#")


def ini_error(error: configparser.Error, above: int = 0) -> ParseError:
    """Why and where an INI text does not parse, `above` lines having been put above it."""
    if isinstance(error, configparser.MissingSectionHeaderError):
        return ParseError("no section header before its first setting", error.lineno)
    if isinstance(error, configparser.ParsingError):
        return ParseError("not INI", error.errors[0][0] - above)
    if isinstance(error, configparser.DuplicateOptionError):
        return ParseError(f"{error.option!r} is given twice", error.lineno)
    if isinstance(error, configparser.DuplicateSectionError):
        return ParseError(f"{error.section!r} is given twice", error.lineno)
    return ParseError(str(error))


def ini_sections(text: str, *, comments: bool = False) -> dict[str, dict[str, str]]:
    """The sections of an INI text, each a table of its keys ("" for one with no value); a `ParseError` when it does
    not parse. With `comments`, a value ends where a comment starts."""
    parser = ini_parser(inline_comment_prefixes=_INLINE_COMMENTS if comments else None)
    try:
        parser.read_string(text)
    except configparser.Error as error:
        raise ini_error(error) from error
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
    "ini_error",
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
