"""Bazel as a build system (upstream #207), recognised by `MODULE.bazel`, `WORKSPACE` or `BUILD.bazel`.

BUILD files are read for their rule kinds and test rules (any `*_test`), which `bazel test`/`coverage` runs. A test
rule tests the language of its sources, else its kind's (`cc_test`: C and C++), else an unknown one.

`--compilation_mode` (`-c`) is the build type: `dbg` Debug, `opt` Release, `fastbuild` (default) neither. `bazel-*`
output directories are build trees.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterator, Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path, PurePosixPath
from typing import cast

from emptyproof import policy_tables
from emptyproof.build_systems.bazel.syntax import Opaque, Rule, Value, constants, rules
from emptyproof.build_systems.model import BuildSystem
from emptyproof.facts import Command, Fact, Facts, Origin, PartlyRead, Setting, Unknown, resolved
from emptyproof.facts.arguments import option_values, program
from emptyproof.facts.build import BuildUse, CompilerOption, disjuncts
from emptyproof.facts.conditions import only
from emptyproof.facts.dependencies import Declared, Fetched, Lock, PackageManager, fetched_from, lockfile_reader
from emptyproof.facts.settings import SettingsReader, unreadable
from emptyproof.facts.testing import test_runner, tested
from emptyproof.facts.tools import Definition, Run
from emptyproof.parsing import ParseError, Problem, Span

BAZEL_NAME = "Bazel"
_PROGRAMS = frozenset({"bazel", "bazelisk"})
# Subcommands that build, and so have a compilation mode.
_BUILDING = frozenset({"build", "test", "run", "coverage"})
_TESTING = frozenset({"test", "coverage"})
_MODES = {"dbg": "debug", "opt": "release"}


def bazel_command(argv: tuple[str, ...]) -> tuple[str, tuple[str, ...]] | None:
    """A bazel (or bazelisk) command's subcommand and later words, past startup options; None if there is none."""
    if program(argv) not in _PROGRAMS:
        return None
    for index, word in enumerate(argv[1:], start=1):
        if not word.startswith("-"):
            return word, argv[index + 1 :]
    return None


def bazel_build_types(command: Command) -> frozenset[str]:
    """The build types a bazel command builds: its last `--compilation_mode` (`-c`)."""
    found = bazel_command(resolved(command))
    if found is None or found[0] not in _BUILDING:
        return frozenset()
    modes = option_values(("bazel", *found[1]), "-c", "--compilation_mode")
    return frozenset({_MODES[modes[-1]]}) if modes and modes[-1] in _MODES else frozenset()


_MODULE_FILE = "MODULE.bazel"
WORKSPACE_FILES = (_MODULE_FILE, "WORKSPACE", "WORKSPACE.bazel")


def _is_build_tree(directory: Path) -> bool:
    """Bazel's output directory links at the workspace top (`bazel-bin`, `bazel-<workspace>`)."""
    return directory.name.startswith("bazel-") and any((directory.parent / name).exists() for name in WORKSPACE_FILES)


BAZEL = BuildSystem(
    name=BAZEL_NAME,
    files=(*WORKSPACE_FILES, "BUILD.bazel"),
    is_build_tree=_is_build_tree,
    build_types=bazel_build_types,
)


# The languages common test rules test; other kinds (a macro, `api_cc_test`) go by their sources.
_KIND_LANGUAGES: dict[str, frozenset[str]] = {
    "cc_test": frozenset({"C", "C++"}),
    "swift_test": frozenset({"Swift"}),
    "py_test": frozenset({"Python"}),
    "sh_test": frozenset({"Shell"}),
    "go_test": frozenset({"Go"}),
    "java_test": frozenset({"Java"}),
    "rust_test": frozenset({"Rust"}),
    "kt_jvm_test": frozenset({"Kotlin"}),
}


def _sources(build_file: str, rule: Rule) -> tuple[str, ...]:
    """The files a rule's `srcs` lists, from the workspace top; labels (`:gen`) and computed sources are left out."""
    listed = rule.attributes.get("srcs")
    if not isinstance(listed, list):
        return ()
    directory = posixpath.dirname(build_file)
    return tuple(
        posixpath.normpath(posixpath.join(directory, source))
        for source in listed
        if isinstance(source, str) and not source.startswith((":", "//", "@"))
    )


def _test_rule(path: str, rule: Rule, name: str) -> Iterator[Fact]:
    """A test rule's kind and sources; unknown when neither tells its language."""
    sources = _sources(path, rule)
    origin = Origin(path=path, at=(name,))
    yield Setting(origin=Origin(path=path), tool=BAZEL_NAME, key=f"test.{name}", value=(rule.kind, *sources))
    if not sources and rule.kind not in _KIND_LANGUAGES:
        reason = f"its kind, {rule.kind}, and its sources do not say which language it tests"
        yield Unknown(
            origin=origin, subject=f"the Bazel test rule {name}", reason=reason, hides="settings", tools=(BAZEL_NAME,)
        )


_OPTIONS = ("copts", "linkopts")


def _partly_read(path: str, problems: tuple[Problem, ...]) -> Iterator[PartlyRead]:
    """A file read in part: the rules read are kept (#853)."""
    for problem in problems:
        yield PartlyRead(origin=Origin(path=path, span=problem.span), subject=f"the file {path}", reason=problem.reason)


def _read_build_file(path: str, text: str) -> Iterator[Fact]:
    """The kinds of rule a BUILD file calls, its test rules, and the compiler and linker options its rules list."""
    found, problems = rules(text)
    if problems and not found:
        first = problems[0]
        line = first.span.line if first.span else None  # pragma: no mutate (`rules` gives each problem a span)
        yield unreadable(BAZEL_NAME, path, ParseError(first.reason, line))
        return
    yield from _partly_read(path, problems)
    kinds = tuple(sorted({rule.kind for rule in found if rule.kind != "load"}))
    if kinds:
        yield Setting(origin=Origin(path=path), tool=BAZEL_NAME, key="rules", value=kinds)
    for rule in found:
        if rule.kind.endswith("_test") and rule.name is not None:
            yield from _test_rule(path, rule, rule.name)
        yield from _options(path, rule)


# The languages a rule's `copts` are options of, by its kind's prefix; C and C++ for the rest (`cc_library`, macros).
# swift_library's are Swift's, which ecosystems/swift.py reads from the BUILD file's text.
_COPTS_LANGUAGES = {"objc_": ("Objective-C", "Objective-C++"), "swift_": ()}


def _options(path: str, rule: Rule) -> Iterator[BuildUse | CompilerOption]:
    """The words a rule's `copts` and `linkopts` list, as written (`-pthread`); and, for the C family, as compiler
    and linker options counting build-wide (#817)."""
    prefix = next((prefix for prefix in _COPTS_LANGUAGES if rule.kind.startswith(prefix)), None)
    languages = _COPTS_LANGUAGES[prefix] if prefix is not None else ("C", "C++")
    for kind in _OPTIONS:
        listed = rule.attributes.get(kind)
        words = [word for word in listed if isinstance(word, str)] if isinstance(listed, list) else []
        origin = Origin(path=path, at=(rule.name or rule.kind, kind))
        yield from (BuildUse(origin=origin, build_system=BAZEL_NAME, kind=kind, name=word) for word in words)
        for word in words:  # a swift_ rule's languages are none: its options give no compiler option
            for applies in disjuncts(only("languages", languages)):
                yield CompilerOption(
                    origin=origin, build_system=BAZEL_NAME, option=word, applies=applies, linking=kind == "linkopts"
                )


_RULES = policy_tables.load("fetches")["bazel"]
BAZEL_MODULES, REPOSITORY_RULES = "Bazel modules", "Bazel repository rules"
# What a MODULE.bazel fetches itself (`git_override`, `archive_override`): no updater reads these as it does a
# WORKSPACE file's rules (#988).
MODULE_OVERRIDES = "Bazel module overrides"


def _as_written(value: Value, constants: Mapping[str, str]) -> Value:
    """An attribute's value for the pin scale, each of a list's too: a name the file sets to a string is that string;
    anything else computed is a pin nothing here resolves."""
    if isinstance(value, list):
        return [_as_written(item, constants) for item in value]
    if isinstance(value, Opaque):
        return constants.get(value.text, f"${{{value.text}}}")
    return value


def _read_workspace_file(path: str, text: str) -> Iterator[Fact]:
    """What a MODULE.bazel or WORKSPACE file declares: registry versions (`bazel_dep`), and what its repository rules
    fetch themselves (#985)."""
    found, problems = rules(text)
    yield from _partly_read(path, problems)
    if any(rule.kind in _RULES["registry"] for rule in found):
        yield Declared(origin=Origin(path=path), manager=BAZEL_MODULES)
    fetched: list[Fetched] = []
    set_here = constants(text)
    manager = MODULE_OVERRIDES if PurePosixPath(path).name == _MODULE_FILE else REPOSITORY_RULES
    for rule in found:
        if rule.kind in _RULES["fetching"]:
            name = rule.name or rule.attributes.get("module_name")
            attributes = {key: _as_written(value, set_here) for key, value in rule.attributes.items()}
            origin = Origin(path=path, span=Span(rule.line))
            found_ = fetched_from(origin, REPOSITORY_RULES, name if isinstance(name, str) else rule.kind, attributes)
            fetched += [replace(fact, manager=manager) for fact in found_]
    if fetched:
        yield Declared(origin=Origin(path=path), manager=manager)
    yield from fetched


# The languages Bazel is a build system of here.
_BUILT = ("C", "C++", "Objective-C", "Objective-C++", "Swift")
BAZEL_WORKSPACE_FILES = SettingsReader(name="Bazel dependencies", files=WORKSPACE_FILES, read=_read_workspace_file)
BAZEL_LOCKFILE = lockfile_reader(manager=BAZEL_MODULES, files=("MODULE.bazel.lock",))
BAZEL_MODULES_MANAGER = PackageManager(
    name=BAZEL_MODULES,
    languages=frozenset(_BUILT),
    lock_hint="commit MODULE.bazel.lock (bazel mod deps --lockfile_mode=update) and build with --lockfile_mode=error",
)
# A repository rule pins what it fetches itself: there is no lockfile for it.
BAZEL_REPOSITORY_RULES_MANAGERS = tuple(
    PackageManager(name=name, languages=frozenset(_BUILT), lock=Lock.NEVER)
    for name in (REPOSITORY_RULES, MODULE_OVERRIDES)
)
BAZEL_BUILD_FILES = SettingsReader(name=BAZEL_NAME, files=("BUILD", "BUILD.bazel"), read=_read_build_file)


def _tests_of(language: str, facts: Facts) -> Iterator[str]:
    """The BUILD files defining a test rule of `language`, by its sources, else by its kind."""
    from emptyproof.facts.structure import SourceFile  # structure reads the profiles, which define runners

    languages = {source.path: source.language for source in facts.of(SourceFile) if source.language}
    for setting in facts.where(Setting, tool=BAZEL_NAME):
        if not setting.key.startswith("test."):
            continue
        kind, *sources = cast(tuple[str, ...], setting.value)  # pragma: no mutate (a cast does nothing at run time)
        tested_languages = frozenset(languages[source] for source in sources if source in languages)
        if language in (tested_languages or _KIND_LANGUAGES.get(kind, frozenset())):
            yield setting.path


def _bazel_test(command: Command, _facts: Facts) -> Run | None:
    found = bazel_command(resolved(command))
    return tested() if found is not None and found[0] in _TESTING else None


# `bazel test` per language: it runs that language's test rules.
BAZEL_TEST = tuple(
    test_runner(
        name="bazel test",
        languages=frozenset({language}),
        how="bazel test",
        runs=_bazel_test,
        tests=Definition(
            found=partial(_tests_of, language),
            default=False,
            describe="tests defined by Bazel test rules (cc_test, swift_test, sh_test, …) in BUILD files",
        ),
        reads=(BAZEL_NAME,),
    )
    for language in _BUILT
)


__all__ = [
    "BAZEL",
    "BAZEL_BUILD_FILES",
    "BAZEL_LOCKFILE",
    "BAZEL_MODULES_MANAGER",
    "BAZEL_NAME",
    "BAZEL_REPOSITORY_RULES_MANAGERS",
    "BAZEL_TEST",
    "BAZEL_WORKSPACE_FILES",
    "WORKSPACE_FILES",
    "bazel_build_types",
    "bazel_command",
]
