"""C and C++ package managers: vcpkg and Conan, suggested to projects that declare no dependencies, with the locks
`policy/package_managers.toml` gives them (#986); and the auditors reading Conan's lock file (osv-scanner, trivy, #734).

CPM, FetchContent and Meson wraps belong to the build systems (`emptyproof.build_systems`)."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator

from emptyproof import policy_tables
from emptyproof.build_systems.model import C_AND_CXX
from emptyproof.ecosystems.model import C_FAMILY
from emptyproof.facts import Fact, Origin, PartlyRead
from emptyproof.facts.dependencies import (
    Dependencies,
    Fetched,
    Lock,
    PackageManager,
    key_lock_reader,
    lockfile_reader,
    manifest_reader,
)
from emptyproof.facts.manifests import load_json
from emptyproof.parsing import Span
from emptyproof.tools.audits import multi_ecosystem_audits

_MANAGERS = policy_tables.load("package_managers")
_CONAN = policy_tables.load("fetches")["conan"]


def _declares(_path: str, _text: str) -> bool:
    return True


def _vcpkg_dependencies(_path: str, text: str) -> Dependencies:
    """The ports vcpkg.json depends on (names or objects with a name); vcpkg has no development dependencies."""
    manifest = load_json(text)
    listed = manifest.get("dependencies") if isinstance(manifest, dict) else None
    names = (entry.get("name") if isinstance(entry, dict) else entry for entry in listed or ())
    return [name for name in names if isinstance(name, str)], []


# A section of a conanfile.txt: its name, and the lines up to the next section. Conan strips each line, and a comment
# may follow a section's name.
_SECTION = re.compile(r"^[ \t]*\[(\w+)\].*$((?:\n(?![ \t]*\[).*)*)", re.MULTILINE)
_BYTE_ORDER_MARK = "\ufeff"


def _listed_references(text: str) -> Iterator[str]:
    """The references in a conanfile.txt's requirement sections: one a line, a `#` line being a comment."""
    for section, body in _SECTION.findall(text.removeprefix(_BYTE_ORDER_MARK)):
        if section in _CONAN["requires"]:
            yield from (line for line in map(str.strip, body.splitlines()) if line and not line.startswith("#"))


def _texts(node: ast.expr) -> Iterator[str]:
    """The text of a string, or of each string of a tuple or list; of a tuple in one, its first (Conan 1's
    `("zlib/1.2.11", "private")`); none of anything computed."""
    for item in node.elts if isinstance(node, (ast.Tuple, ast.List)) else (node,):
        first = item.elts[0] if isinstance(item, ast.Tuple) and item.elts else item
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            yield first.value


def _in_order(tree: ast.AST) -> Iterator[ast.AST]:
    """Every node of `tree`, as written: a parent before its children, each child before the next."""
    waiting = [tree]
    while waiting:
        node = waiting.pop()
        yield node
        waiting += reversed(list(ast.iter_child_nodes(node)))


def _requiring(function: ast.expr) -> bool:
    """Whether a call requires what it is given: `self.requires(...)`, or Conan 1's `self.requires.add(...)`."""
    if not isinstance(function, ast.Attribute):
        return False
    of = function.value
    added = function.attr == _CONAN["adds"] and isinstance(of, ast.Attribute)
    return (of.attr if added else function.attr) in _CONAN["requires"]  # type: ignore[attr-defined]  # checked above


def _coded_references(tree: ast.AST) -> Iterator[str]:
    """The references a conanfile.py names as text: its `requires = ...` attributes and `self.requires(...)` calls,
    in the order written."""
    for node in _in_order(tree):
        if isinstance(node, ast.Assign) and isinstance(target := node.targets[0], ast.Name):
            yield from _texts(node.value) if target.id in _CONAN["requires"] else ()
        elif isinstance(node, ast.Call) and node.args:
            yield from _texts(node.args[0]) if _requiring(node.func) else ()


def _references(origin: Origin, text: str) -> Iterator[str | PartlyRead]:
    """A recipe's references. A conanfile.py that does not parse (one for Conan 1 may be Python 2) is still a recipe:
    what it requires is not read, which is a note."""
    if not origin.path.endswith(".py"):
        yield from _listed_references(text)
        return
    try:
        yield from _coded_references(ast.parse(text))
    except SyntaxError as error:
        line = error.lineno or 1  # pragma: no mutate (ast.parse always says the line)
        yield PartlyRead(
            origin=Origin(path=origin.path, span=Span(line)),
            subject=f"the Conan recipe {origin.path}",
            reason=f"its requirements are not read: {error.msg}",
        )


def _conan_fetches(origin: Origin, text: str) -> Iterator[Fact]:
    """Each reference of a recipe, by whether it names its recipe revision: Conan's lock settles either."""
    for reference in _references(origin, text):
        if isinstance(reference, PartlyRead):
            yield reference
        else:
            pin = "revision" if _CONAN["revision"] in reference else "version"
            yield Fetched(origin=origin, manager="Conan", shown=reference, pin=pin)


VCPKG_MANIFESTS = manifest_reader(
    name="vcpkg manifest", manager="vcpkg", files=("vcpkg.json",), declares=_declares, lists=_vcpkg_dependencies
)
CONAN_MANIFESTS = manifest_reader(
    name="Conan recipe",
    manager="Conan",
    files=("conanfile.txt", "conanfile.py"),
    declares=_declares,
    fetches=_conan_fetches,
)

C_FAMILY_PACKAGE_MANAGERS = tuple(
    PackageManager(
        name=name,
        languages=C_FAMILY,
        lock=Lock(told["lock"]),
        lock_hint=told["lock_hint"],
        suggested=True,
        nested_locks=told["nested_locks"],
    )
    for name, told in _MANAGERS.items()
)
C_FAMILY_LOCKFILES = tuple(
    lockfile_reader(manager=name, files=tuple(told["lockfiles"]))
    for name, told in _MANAGERS.items()
    if "lockfiles" in told
)
C_FAMILY_LOCK_KEYS = tuple(
    key_lock_reader(manager=name, keys=told["lock_keys"]) for name, told in _MANAGERS.items() if "lock_keys" in told
)
AUDITORS = multi_ecosystem_audits(C_AND_CXX)
