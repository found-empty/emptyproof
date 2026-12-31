"""What a project turns off in its tools (upstream #295): diagnostics disabled in configuration (`Disabled`) and
suppressions in the code (`Suppressions`, per file and tool). The score uses them; nothing here judges.

A disabled diagnostic is `BLANKET` (everything: ruff's `ALL`), `KEY` (bug-finding: clang-tidy's `bugprone-*`) or
`STYLISTIC` (a lint rule not known to find bugs). Its scope is `GLOBAL` or `FILE` (per-file ignores). It is justified
by a comment with a reason or link on its line or the line above; an inline suppression by text after it
(`# noqa: E501 - a long URL`), or by a comment above it or its run of attributes (docs/rules.md section 7).
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from functools import cache
from itertools import dropwhile
from pathlib import PurePosixPath

from emptyproof import policy_tables
from emptyproof.components import known
from emptyproof.core import Project
from emptyproof.facts import Command, Fact, Facts, Origin, Setting, resolved
from emptyproof.facts.arguments import COMPILERS
from emptyproof.facts.paths import directory_of
from emptyproof.facts.roles import fixture_data
from emptyproof.facts.tools import GLOB, pattern_matches
from emptyproof.parsing import Span

BLANKET, KEY, STYLISTIC = "blanket", "key", "stylistic"
GLOBAL, FILE = "global", "file"


@dataclass(frozen=True, slots=True, kw_only=True)
class Disabled(Fact):
    """A tool diagnostic that the project's configuration turns off."""

    tool: str
    diagnostic: str
    kind: str
    scope: str = GLOBAL
    justified: bool = False
    why: str = ""  # what the diagnostic guards against, if known
    glob: str = ""  # the paths a `FILE` one covers, relative to its settings file (`tests/*`); see `covers`

    @property
    def excludes(self) -> bool:
        """Whether it switches every rule off for some paths: they are out of the tool's reach, as an exclusion's
        (docs/rules.md section 7), not a suppression."""
        return self.scope == FILE and self.kind == BLANKET and bool(self.glob)

    @property
    def base(self) -> str:
        """The folder `glob` is relative to: the settings file's, or for one in `.cargo/`, the package above it."""
        folder = directory_of(self.origin.path)
        return directory_of(folder) if PurePosixPath(folder).name == ".cargo" else folder

    def covers(self, path: str) -> bool:
        """Whether `glob` matches project file `path` (see `base`)."""
        return bool(self.glob) and pattern_matches(path, self.base, self.glob, GLOB)


@dataclass(frozen=True, slots=True, kw_only=True)
class Suppression:
    """One suppression in the code: the diagnostics it names (none: all), whether it says why, and its kind.

    `KEY` when it turns off a bug-finding diagnostic (or names none); `STYLISTIC` when all it names find no bugs.
    """

    rules: tuple[str, ...] = ()
    justified: bool = False
    kind: str = KEY
    line: int = 0
    # The tool it silences, when its marker covers two (Rust's `#[allow]`: clippy's lints, else rustc's).
    tool: str = ""
    reason: str = ""  # the reason it gives, as written
    what: str = ""  # what it is, when not a comment of its tool (`an unsafe block`)


@dataclass(frozen=True, slots=True, kw_only=True)
class Suppressions(Fact):
    """The suppressions of one tool's diagnostics written in one source file.

    `blanket`: one turns off every diagnostic in the file (`/* eslint-disable */`).
    """

    tool: str
    found: tuple[Suppression, ...] = ()
    blanket: bool = False

    @property
    def count(self) -> int:
        return len(self.found)

    @property
    def justified(self) -> int:
        return sum(each.justified for each in self.found)

    def silenced(self, found: Suppression) -> str:
        """The tool `found` silences: its own, when its marker covers two (#898)."""
        return found.tool or self.tool


@dataclass(frozen=True, slots=True, kw_only=True)
class Diagnostics:
    """A tool's `blanket` and bug-finding (`key`, globs) diagnostics, and `reasons` (glob, why), from
    `policy/diagnostics.toml` (upstream #440)."""

    blanket: tuple[str, ...] = ()
    key: tuple[str, ...] = ()
    reasons: tuple[tuple[str, str], ...] = ()

    def why(self, diagnostic: str) -> str:
        return next((why for glob, why in self.reasons if fnmatchcase(diagnostic, glob)), "")

    def kind(self, diagnostic: str) -> str:
        if diagnostic in self.blanket:
            return BLANKET
        found = any(fnmatchcase(diagnostic, glob) for glob in self.key) or bool(self.why(diagnostic))
        return KEY if found else STYLISTIC


@cache
def diagnostics(tool: str) -> Diagnostics:
    """`policy/diagnostics.toml`'s entry for `tool` (`key_of` borrows another tool's key list). An unlisted tool's
    diagnostics all count as bug-finding."""
    table = policy_tables.load("diagnostics")
    entry = table.get(tool, {"key": ["*"]})
    return Diagnostics(
        blanket=tuple(entry.get("blanket", ())),
        key=tuple(table[entry["key_of"]]["key"] if "key_of" in entry else entry.get("key", ())),
        reasons=tuple((reason["glob"], reason["why"]) for reason in entry.get("reasons", ())),
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Disabler:
    """How a settings reader's settings turn off `tool` diagnostics: `disabled` yields (diagnostic, scope) per
    setting, and for a `FILE` scope the glob of the paths it covers."""

    tool: str
    settings: str
    disabled: Callable[[Setting], Iterable[tuple[str, ...]]]

    def why(self, diagnostic: str) -> str:
        return diagnostics(self.tool).why(diagnostic)

    def kind(self, diagnostic: str) -> str:
        return diagnostics(self.tool).kind(diagnostic)


@dataclass(frozen=True, slots=True, kw_only=True)
class Marker:
    """An inline suppression syntax: `pattern` (with `codes` and `reason` groups) finds one, or `find` finds them in a
    file's text; `blanket` finds a whole-file one, and `whole` (with the same groups) one that names the rules it turns
    off for the whole file (`# ruff: noqa: F401`, #1024). `enforced` says whether CI makes each give a reason in a
    path."""

    tool: str
    languages: frozenset[str]
    pattern: re.Pattern[str] | None = None
    find: Callable[[str], Iterable[Suppression]] | None = None
    enforced: Callable[[Facts, str], bool] | None = None
    blanket: re.Pattern[str] | None = None
    whole: re.Pattern[str] | None = None
    # What ends a region the marker opens (`NOLINTEND`): with `pattern`, what makes a comment a marker's own.
    closes: re.Pattern[str] | None = None
    switches: tuple[re.Pattern[str], ...] = ()  # the comments `find` looks for (a formatter's off and on)
    prefix: str = ""  # code prefix the policy's names omit (`-W`, `clippy::`)
    # The tool a suppression naming no `prefix` code silences instead (rustc for `#[allow(dead_code)]`); "" for none.
    unprefixed: str = ""

    def marks(self) -> tuple[re.Pattern[str], ...]:
        """Every pattern a comment of this marker matches."""
        return tuple(filter(None, (self.pattern, self.blanket, self.whole, self.closes, *self.switches)))

    def rules(self, codes: str | None) -> tuple[str, ...]:
        """The diagnostics `codes` name, as the policy names them."""
        return tuple(code.removeprefix(self.prefix) for code in _CODE.findall(codes or ""))


# A diagnostic name in a suppression's codes, without surrounding quotes, commas and brackets.
_CODE = re.compile(r"[\w@/.:-]+")


def finding_bugs(tool: str, rules: tuple[str, ...]) -> tuple[str, ...]:
    """Which of `rules` find bugs per policy; `("*",)` when none are named."""
    if not rules:
        return ("*",)
    return tuple(rule for rule in rules if diagnostics(tool).kind(rule) != STYLISTIC)


def listed(value: object) -> tuple[str, ...]:
    """A setting's diagnostics: a list, or a comma-separated string."""
    if isinstance(value, tuple | list):
        return tuple(str(item).strip() for item in value if str(item).strip())
    return tuple(part.strip() for part in str(value).replace("\n", ",").split(",") if part.strip())


def keyed(*keys: str, per_file: tuple[str, ...] = ()) -> Callable[[Setting], Iterator[tuple[str, ...]]]:
    """Diagnostics listed under `keys` (global) and the `per_file` tables (keyed `<table>.<glob>`), with their glob."""

    def disabled(setting: Setting) -> Iterator[tuple[str, ...]]:
        if setting.key in keys:
            yield from ((code, GLOBAL) for code in listed(setting.value))
        elif table := next((table for table in per_file if setting.key.startswith(f"{table}.")), None):
            glob = setting.key.removeprefix(f"{table}.")
            yield from ((code, FILE, glob) for code in listed(setting.value))
        elif setting.key in per_file:  # flake8's per-file-ignores: `path: codes` lines
            for line in str(setting.value).splitlines():
                glob, colon, codes = line.partition(":")
                yield from ((code, FILE, glob.strip()) for code in listed(codes) if colon)

    return disabled


# Comment text after `#`, `//`, `;` or `<!--`.
_COMMENT = re.compile(r"(?:#|//|;|<!--)\s*(?P<text>.*)$")
_REASON = re.compile(r"\w{2,}|https?://")


# A diagnostic glob (`cppcoreguidelines-pro-bounds-*`).
_GLOB = re.compile(r"(?<![\w*-])[\w.-]*\*[\w.*-]*")


def _named(line: str, diagnostic: str) -> str | None:
    """How `line` names `diagnostic`: itself or a covering glob; None if not."""
    if re.search(rf"(?<!\w){re.escape(diagnostic)}(?![\w-])", line):
        return diagnostic
    # Stars alone name a path (`"**" = [...]`), not every rule (#1023).
    return next((glob for glob in _GLOB.findall(line) if set(glob) != {"*"} and fnmatchcase(diagnostic, glob)), None)


# A comment after a setting on its line: its brackets are not the setting's.
_TRAILING = re.compile(r"\s#.*")


def _entry(lines: list[str], glob: str) -> range:
    """The lines of the entry that turns rules off for the paths `glob` names: the line where the glob is a key
    (`"a/*" = [...]`, `a/*: E501`), through the line closing a list it opens and leaves open. None where it is no
    key (an object's `files: ["a/*"]`, a folder's own settings): nothing there says which lines are its own."""
    key = re.compile(rf"""(?<![\w/*.-]){re.escape(glob)}["']?\s*[=:]""")
    code = [_TRAILING.split(line)[0] for line in lines]
    keyed = [number for number, line in enumerate(code) if key.search(line)]
    if not keyed:
        return range(0)
    start = keyed[0]
    closes = [number for number in range(start, len(lines)) if "]" in code[number]]
    return range(start, (closes[0] if "[" in code[start] and closes else start) + 1)


def _written(lines: list[str], diagnostic: str, glob: str, globs: Iterable[str]) -> Iterator[tuple[int, str]]:
    """Each line (from 0) that turns `diagnostic` off for `glob`, with how it names it: a line of the glob's entry,
    or for one off everywhere, or for paths with no entry of their own, a line of no path's entry."""
    scoped = {number for each in globs for number in _entry(lines, each)}
    own = _entry(lines, glob) if glob else range(0)
    for number in own or [number for number in range(len(lines)) if number not in scoped]:
        if (name := _named(lines[number], diagnostic)) is not None:
            yield number, name


def _placed(setting: Setting, text: str | None, diagnostic: str, glob: str, globs: Iterable[str]) -> Origin:
    """The setting's origin with the line that turns `diagnostic` off, where its reader kept none and one names it:
    the first line of code naming it at or after the setting's own key, or with no such key in the file, the first."""
    if setting.origin.span or text is None:
        return setting.origin
    lines = text.splitlines()
    code = [
        number for number, _ in _written(lines, diagnostic, glob, globs) if not _COMMENT.match(lines[number].strip())
    ]
    key = re.compile(rf"""^\s*(?:[\w"'-]+\.)*["']?{re.escape(setting.key.split(".")[-1])}["']?\s*[=:]""")
    keyed = [number for number, line in enumerate(lines) if key.search(line)]
    under = [number for number in code if keyed and number >= keyed[0]]
    return replace(setting.origin, span=Span((under or code)[0] + 1)) if code else setting.origin


def _justified(text: str, diagnostic: str, glob: str, globs: Iterable[str]) -> bool:
    """Whether a comment on the line naming `diagnostic`, or the line above, gives a reason. For a rule off for the
    paths `glob` names, a line of that entry; for one off everywhere, or for paths with no entry of their own, a
    line of no path's entry (`globs`: every path's of the file), so a reason is of what it is written for (#1023)."""
    lines = text.splitlines()
    for number, name in _written(lines, diagnostic, glob, globs):
        line = lines[number]
        here = _COMMENT.search(line.split(name, 1)[1])
        above = _COMMENT.match(lines[number - 1].strip()) if number else None
        if any(found and _REASON.search(found["text"].replace(name, "")) for found in (here, above)):
            return True
    return False


def disabled_facts(project: Project, facts: Facts, disablers: Iterable[Disabler]) -> Iterator[Disabled]:
    """Each diagnostic the tools' settings turn off, with kind, scope and justification."""
    found = [
        (disabler, setting, diagnostic, scope, "".join(glob))  # pragma: no mutate (none or one: joined is the one)
        for disabler in disablers
        for setting in facts.where(Setting, tool=disabler.settings)
        for diagnostic, scope, *glob in disabler.disabled(setting)
    ]
    paths = {setting.path for _, setting, *_ in found}
    texts = {path: project.read_text(path) for path in paths if project.exists(path)}
    globs = {path: {glob for _, setting, _, _, glob in found if glob and setting.path == path} for path in paths}
    for disabler, setting, diagnostic, scope, glob in found:
        yield Disabled(
            origin=_placed(setting, texts.get(setting.path), diagnostic, glob, globs[setting.path]),
            tool=disabler.tool,
            diagnostic=diagnostic,
            kind=disabler.kind(diagnostic),
            scope=scope,
            # A setting of no file (one a plugin gives) has no comment to give a reason, nor a line.
            justified=setting.path in texts and _justified(texts[setting.path], diagnostic, glob, globs[setting.path]),
            why=disabler.why(diagnostic),
            glob=glob,
        )


# Compiler warnings turned off on a command line: all (policy/command_lines.toml's `all_warnings_off`) or one
# (`-Wno-conversion`, `/wd4244`).
_COMPILER_OFF = re.compile(
    "^(?:"
    + "|".join(
        map(
            re.escape,
            sorted({word for off in policy_tables.load("command_lines")["all_warnings_off"].values() for word in off}),
        )
    )
    + r"|-Wno-(?:error=)?(?P<gnu>[\w=+-]+)|/wd(?P<msvc>\d+))$"
)


def compiler_off(word: str) -> str | None:
    """The kind of warnings a compiler option turns off (`BLANKET` for all of them); None for any other option."""
    found = _COMPILER_OFF.match(word)
    return None if found is None else diagnostics("compiler").kind(found["gnu"] or found["msvc"] or "*")


def compiler_disabled(commands: Iterable[Command]) -> Iterator[Disabled]:
    """Compiler warnings turned off on CI compiler command lines; only compilers, as `-w` means other things
    elsewhere (`grep -w`)."""
    for command in commands:
        argv = resolved(command)  # `$CC -w` with `CC=gcc` (#843)
        if not argv or not COMPILERS.match(argv[0]):
            continue
        for word in argv[1:]:
            if (kind := compiler_off(word)) is not None:
                yield Disabled(origin=command.origin, tool="compiler", diagnostic=word, kind=kind)


# A reason in the suppression's own syntax, inside its codes (Rust `reason = "..."`).
_OWN_REASON = re.compile(r'\breason\s*=\s*"(?P<text>[^"]*)"')


@cache
def _comments(language: str | None) -> tuple[re.Pattern[str], ...]:
    """What matches a line that is one comment in `language`, its text in `text` (policy/comments.toml): nothing in a
    language the table lacks."""
    patterns: list[str] = []
    for entry in policy_tables.load("comments")["comments"]:
        if language in entry["languages"]:
            patterns += [rf"(?:{start})\s*(?P<text>.*)$" for start in entry["line"]]
            patterns += [rf"(?:{opens})\s*(?P<text>.*?)\s*(?:{closes})$" for opens, closes in entry["block"]]
    return tuple(re.compile(pattern) for pattern in patterns)


@cache
def _run(language: str | None) -> tuple[re.Pattern[str], ...]:
    """What matches a line of a run in `language` (policy/comments.toml `runs`): a directive, attribute or annotation
    that may stand between one that is a suppression and the comment giving its reason."""
    runs = policy_tables.load("comments")["runs"]
    return tuple(re.compile(start) for entry in runs if language in entry["languages"] for start in entry["starts"])


def _in_run(line: str, language: str | None) -> bool:
    return any(pattern.match(line.strip()) for pattern in _run(language))


@cache
def _marks(language: str | None) -> tuple[re.Pattern[str], ...]:
    """What a comment of any known marker in `language` matches."""
    return tuple(mark for marker in known_markers() if language in marker.languages for mark in marker.marks())


def _reason_above(lines: list[str], number: int, language: str | None) -> str:
    """The reason a comment above line `number` (1-based) gives, or "" (docs/rules.md section 7): a comment in
    `language`, so neither C's `#pragma` nor Rust's `#[inline]`, on the line above, or above the unbroken run of such
    lines that line `number` is one of. A comment that is a marker of any tool is that marker's own, no reason
    (#1023)."""
    above: Iterator[str] = reversed(lines[: number - 1])
    if _in_run(lines[number - 1], language):
        above = dropwhile(lambda line: _in_run(line, language), above)
    nearest = next(above, None)
    if nearest is None or any(mark.search(nearest) for mark in _marks(language)):
        return ""
    found = next(filter(None, (pattern.match(nearest.strip()) for pattern in _comments(language))), None)
    return found["text"].strip() if found is not None and _REASON.search(found["text"]) else ""


def _given(*reasons: str) -> str:
    """The first of `reasons` that is one (docs/rules.md section 7), or ""."""
    return next((reason.strip() for reason in reasons if _REASON.search(reason)), "")


@cache
def _lexed(language: str | None) -> re.Pattern[str] | None:
    """What matches a comment or a string literal in `language`, the literal in group `literal` (policy/comments.toml);
    None in a language whose strings the table lacks."""
    table = policy_tables.load("comments")
    literals = [found for entry in table["strings"] if language in entry["languages"] for found in entry["literals"]]
    if not literals:
        return None
    comments = [
        pattern
        for entry in table["comments"]
        if language in entry["languages"]
        for pattern in (*(f"(?:{start}).*" for start in entry["line"]), *_blocks(entry["block"]))
    ]
    return re.compile("|".join((*comments, f"(?P<literal>{'|'.join(f'(?:{found})' for found in literals)})")))


def _blocks(pairs: list[list[str]]) -> Iterator[str]:
    return (rf"(?:{opens})[\s\S]*?(?:{closes})" for opens, closes in pairs)


def _literals(text: str, language: str | None) -> tuple[tuple[int, int], ...]:
    """Where `text`'s string literals are, in order (#969): a comment holds none."""
    lexed = _lexed(language)
    return tuple(found.span() for found in lexed.finditer(text) if found["literal"]) if lexed else ()


def string_values(text: str, language: str) -> Iterator[str]:
    """The text of each of `text`'s plain string literals (no `${...}` in it), in order: one in a comment is none."""
    for start, end in _literals(text, language):
        if "${" not in (value := text[start + 1 : end - 1]):
            yield value


def _outside(pattern: re.Pattern[str], text: str, literals: tuple[tuple[int, int], ...]) -> Iterator[re.Match[str]]:
    """The matches of `pattern` in `text` that start in no literal: one that does is looked past a character at a time,
    so it hides no marker after the literal (`"# noqa"  # noqa: E501`). A plugin's marker may match empty: past each
    empty match, and past the text's end, the scan moves on."""
    starts = [start for start, _ in literals]
    at = 0
    while at <= len(text) and (match := pattern.search(text, at)) is not None:
        index = bisect_right(starts, match.start()) - 1
        if index >= 0 and match.start() < literals[index][1]:
            at = match.start() + 1
            continue
        yield match
        at = max(match.end(), match.start() + 1)


def _blanked(text: str, literals: tuple[tuple[int, int], ...]) -> str:
    """`text` with its string literals blanked, lines kept."""
    pieces, at = [], 0
    for start, end in literals:
        pieces += [text[at:start], re.sub(r"[^\n]", " ", text[start:end])]
        at = end
    return "".join((*pieces, text[at:]))


def _found(text: str, marker: Marker, language: str | None) -> tuple[tuple[Suppression, ...], bool]:
    """Each `marker` suppression in `text`, a file in `language`, and whether one covers the whole file. A marker in a
    string literal is none (#969); a suppression's own strings (`reason = "..."`, `@SuppressWarnings("x")`) stay."""
    literals = _literals(text, language)
    blanket = marker.blanket is not None and next(_outside(marker.blanket, text, literals), None) is not None
    if marker.find is not None:
        return tuple(marker.find(_blanked(text, literals))), blanket
    lines = text.splitlines()
    patterns = [(pattern, whole) for pattern, whole in ((marker.pattern, False), (marker.whole, True)) if pattern]
    found = [
        suppression
        for pattern, whole in patterns
        for match in _outside(pattern, text, literals)
        for suppression in _suppressed(
            marker,
            text,
            match,
            above=_reason_above(lines, _line(text, match), language),
            what=_whole(text, match) if whole else "",
        )
    ]
    return tuple(found), blanket


def _line(text: str, match: re.Match[str]) -> int:
    return text[: match.start()].count("\n") + 1


def _whole(text: str, match: re.Match[str]) -> str:
    return f"`{_shown(text[match.start() : match.start('reason')])}` for the whole file"


def _suppressed(marker: Marker, text: str, match: re.Match[str], *, above: str, what: str) -> Iterator[Suppression]:
    """The suppressions one match of a marker is, one for each tool its codes silence, with the reason it gives: after
    it, in its own syntax, or `above` it."""
    codes = match.groupdict().get("codes") or ""
    inside = _OWN_REASON.search(codes)
    reason = _given(match["reason"] or "", inside["text"] if inside else "", above)
    for tool, part in _by_tool(marker, _OWN_REASON.sub("", codes)):
        rules = marker.rules(part)
        kind = KEY if finding_bugs(tool, rules) else STYLISTIC
        yield Suppression(
            rules=rules,
            justified=bool(reason),
            kind=kind,
            line=_line(text, match),
            tool=tool,
            reason=reason,
            what=what,
        )


def _shown(marker: str) -> str:
    """A marker as shown: without its comment's opener (not Rust's `#![`)."""
    return re.sub(r"^(?:#(?!!)|//|/\*)\s*", "", marker.strip())


def _by_tool(marker: Marker, codes: str) -> tuple[tuple[str, str], ...]:
    """A suppression's codes by the tool each silences: those with the marker's prefix its tool's, the rest its
    `unprefixed` tool's (`#[allow(unused_variables, clippy::all)]` is one of rustc's and one of clippy's, #898)."""
    named = _CODE.findall(codes)
    if not marker.unprefixed or not named:
        return ((marker.tool, codes),)
    own = [code for code in named if code.startswith(marker.prefix)]
    other = [code for code in named if not code.startswith(marker.prefix)]
    return tuple((tool, " ".join(part)) for tool, part in ((marker.tool, own), (marker.unprefixed, other)) if part)


def formatter_marker(
    tool: str,
    languages: frozenset[str],
    language: str,
    *,
    switches: tuple[str, str] | None = None,
    whole: tuple[str, str] | None = None,
) -> Marker:
    """A formatter's markers (docs/rules.md section 7): a region (`switches`, off then on) or one statement needs no
    reason; an off never turned back on, or a whole-file skip, covers the rest of the file and needs one. `whole` is
    the skip and the lines that may precede it in the file's header (comments, other inner attributes): further down
    it skips only an inner item (Rust's `mod m { #![rustfmt::skip] }`). `language` names the comment syntax of the
    reason above."""
    toggles = re.compile(rf"(?P<off>{switches[0]})|(?P<on>{switches[1]})") if switches else None
    skips, header = (re.compile(whole[0]), re.compile(whole[1])) if whole else (None, None)

    def find(text: str) -> Iterator[Suppression]:
        lines = text.splitlines()
        left = None
        heading = skips is not None
        for number, line in enumerate(lines, 1):
            if heading and skips and (found := skips.search(line)):
                yield _file_wide(lines, number, line[found.end() :], language, found[0])
            heading = heading and header is not None and header.match(line) is not None
            for switch in toggles.finditer(line) if toggles is not None else ():
                left = (number, line[switch.end() :], switch["off"]) if switch["off"] else None
        if left is not None:
            yield _file_wide(lines, *left[:2], language, left[2], unclosed=True)

    return Marker(tool=tool, languages=languages, find=find, switches=tuple(filter(None, (toggles,))))


def _file_wide(
    lines: list[str], number: int, after: str, language: str, marker: str, *, unclosed: bool = False
) -> Suppression:
    """A formatter marker covering the rest of a file, with the reason after it on its line or above it."""
    after = _COMMENT_TEXT.sub("", after)
    reason = _given(after, _reason_above(lines, number, language))
    what = f"`{_shown(marker)}` {'never turned back on' if unclosed else 'skipping the whole file'}"
    return Suppression(justified=bool(reason), kind=BLANKET, line=number, reason=reason, what=what)


# What separates a marker from the reason after it: `-`, `--`, `:`, a comment's end (`*/`).
_COMMENT_TEXT = re.compile(r"^\s*(?:\*/|-->)?\s*(?:--?|:|#|//)?")


def suppression_facts(project: Project, facts: Facts, markers: Iterable[Marker]) -> Iterator[Suppressions]:
    """The suppressions in each source file but test data, per tool: examples, tooling and tests are judged
    (docs/rules.md section 3, #712); vendored code has no lines."""
    from emptyproof.facts.structure import SourceFile  # structure reads the profiles, which define markers

    markers = tuple(markers)
    for source in facts.of(SourceFile):
        matching = [marker for marker in markers if source.language in marker.languages]
        if not matching or not source.lines or fixture_data(source.path):
            continue
        text = project.read_text(source.path)
        for marker in matching:
            found, blanket = _found(text, marker, source.language)
            if found or blanket:
                yield Suppressions(origin=Origin(path=source.path), tool=marker.tool, found=found, blanket=blanket)


def known_disablers() -> tuple[Disabler, ...]:
    return known(Disabler)


def known_markers() -> tuple[Marker, ...]:
    return known(Marker)


def configured_off(project: Project, facts: Facts) -> Iterator[Disabled]:
    """What the tools' settings turn off: read before the tool runs, as a rule off for some paths keeps them out of
    the tool's reach (`facts.tools`, docs/rules.md section 7)."""
    return disabled_facts(project, facts, known_disablers())


def suppressions(project: Project, facts: Facts) -> Iterator[Fact]:
    """The project's other `Disabled` facts, on compiler command lines, and its `Suppressions`."""
    yield from compiler_disabled(facts.of(Command))
    yield from suppression_facts(project, facts, known_markers())


__all__ = [
    "BLANKET",
    "FILE",
    "GLOBAL",
    "KEY",
    "STYLISTIC",
    "Diagnostics",
    "Disabled",
    "Disabler",
    "Marker",
    "Suppression",
    "Suppressions",
    "compiler_disabled",
    "compiler_off",
    "configured_off",
    "diagnostics",
    "finding_bugs",
    "formatter_marker",
    "keyed",
    "known_disablers",
    "known_markers",
    "listed",
    "suppressions",
]
