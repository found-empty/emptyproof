"""Dependencies: where they are declared, which package manager resolves them, and where they are locked.

Settings readers record `Declared`, `Locked`, and `Application` or `Library` (which decides whether a lock is
required). A `PackageManager` says how its facts are judged.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from emptyproof import policy_tables
from emptyproof.components import known
from emptyproof.facts import Command, Fact, Origin
from emptyproof.facts.manifests import load_toml, nested, read_json
from emptyproof.facts.paths import directory_of
from emptyproof.facts.settings import Read, SettingsReader, unreadable


@dataclass(frozen=True, slots=True, kw_only=True)
class Declared(Fact):
    """A manifest that declares dependencies for a package manager.

    `direct` and `development` name them where readable (upstream #412); `direct` is None for a manifest written in
    code (setup.py, CMake). The project's own packages (path or workspace dependencies) are excluded.
    """

    manager: str
    direct: tuple[str, ...] | None = None
    development: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class Fetched(Fact):
    """A dependency a manifest fetches itself, from a git repository or an archive, as written (#985).

    `shown` names it as the manifest does (`fmt (GIT_TAG 11.0.2)`). A git dependency has its `ref` ("" when it names
    none); an archive its `url`, and `hashed` when its content hash is given. `pin` is the kind of pin its form gives
    it whatever it names (a submodule's recorded commit, a digest); `note`, what a report says of it besides.
    """

    manager: str
    shown: str
    url: str = ""
    ref: str = ""
    archive: bool = False
    hashed: bool = False
    pin: str = ""
    note: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class Locked(Fact):
    """A lockfile or setting that pins or verifies dependencies for its directory and those below.

    `resolves`: it records what each dependency resolved to, a git repository's commit included, so it settles what
    its manager fetches (#985). Hashes in a requirements file are of archives alone.
    """

    manager: str
    resolves: bool = True


@dataclass(frozen=True, slots=True, kw_only=True)
class Application(Fact):
    """A package that is an application, which should lock its dependencies."""

    manager: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Library(Fact):
    """A package that is a library, whose users resolve its dependencies."""

    manager: str


class Lock(enum.StrEnum):
    """When a lock is required: `always` (the lockfile is not published, so libraries commit one too), for
    `applications` only, or `never` (the manager has no lock)."""

    ALWAYS = "always"
    APPLICATIONS = "applications"
    NEVER = "never"


def _never(_command: Command) -> bool:
    return False


@dataclass(frozen=True, slots=True, kw_only=True)
class PackageManager:
    """A package manager and how its facts are judged.

    `applications_by_default`: an unclassified package is an application. `suggested`: offered to a project that
    declares no dependencies (C and C++ have no own manager). `verified_by`: a CI command that verifies dependencies.
    `vendor_outputs`: files that mark a vendored directory as the manager's output (`vendor/modules.txt`).
    """

    name: str
    languages: frozenset[str]
    lock: Lock = Lock.ALWAYS
    applications_by_default: bool = True
    lock_hint: str = ""
    suggested: bool = False
    verified_by: Callable[[Command], bool] = _never
    # Whether a lockfile deeper in a unit locks it (`requirements/dev.txt`), or only one beside or above it
    # (`cabal.project.freeze`).
    nested_locks: bool = True
    vendor_outputs: tuple[str, ...] = ()


def known_package_managers() -> tuple[PackageManager, ...]:
    """Every package manager defined by the build systems, shared tools or profiles."""
    return known(PackageManager)


type Recognise = Callable[[str, str], bool]
# A manifest's (direct, development) dependency names.
type Dependencies = tuple[Iterable[str], Iterable[str]]
type ListDependencies = Callable[[str, str], Dependencies]


# What a manifest fetches itself, and what of it could be read only in part.
type Fetches = Callable[[Origin, str], Iterable[Fact]]
_TABLES = policy_tables.load("fetches")["tables"]
_SPECIFIERS = policy_tables.load("fetches")["specifiers"]


def shown(name: str, pin: str) -> str:
    """`fmt (GIT_TAG 11.0.2)`: a fetched dependency and how it is pinned, as written; its name alone with no pin."""
    return f"{name} ({pin})" if pin else name


def _written(value: object) -> str:
    """A key's value as text: the first of a list (`urls = [...]`)."""
    first = value[0] if isinstance(value, list) and value else value
    return first if isinstance(first, str) else ""


def fetched_from(origin: Origin, manager: str, name: str, table: object) -> Iterator[Fetched]:
    """What `manager`'s table of keys for the dependency `name` fetches (`policy/fetches.toml`'s `tables`): a git
    repository at the commit, tag or branch it names, or an archive; nothing when it names neither (a registry
    version, a path)."""
    fields = _TABLES[manager]
    if not isinstance(table, dict):
        return
    if url := _written(table.get(fields.get("url"))):
        branch = fields.get("branch")
        key = next((key for key in (*fields["refs"], branch) if key in table), None)
        value = _written(table.get(key))
        ref = f"refs/heads/{value}" if key is not None and key == branch else value
        yield Fetched(
            origin=origin, manager=manager, shown=shown(name, f"{key} = {value}" if key else ""), url=url, ref=ref
        )
        return
    for key in fields.get("archives", ()):
        if url := _written(table.get(key)):
            hashed = any(table.get(key) for key in fields["hashes"])
            yield Fetched(origin=origin, manager=manager, shown=shown(name, url), url=url, archive=True, hashed=hashed)
            return


def fetched_specifier(
    origin: Origin, manager: str, name: str, written: str, *, hashed: bool = False
) -> Iterator[Fetched]:
    """What a requirement's text fetches (`policy/fetches.toml`'s `specifiers`): a git repository at the ref it
    names, or an archive; nothing for a registry version. Without a `name`, the repository's, or the archive's URL."""
    fields = _SPECIFIERS[manager]
    marker: str = fields["marker"]
    requirement = written.partition(marker)[0] if marker else written
    address, _, fragment = requirement.strip().partition("#")
    shorthand = fields["shorthand"] and ":" not in address and address.count("/") == 1 and address[:1].isalpha()
    if address.startswith(tuple(fields["git"])) or shorthand:
        url, ref = address, fragment
        if fields["ref"] != "#":
            # pip takes what follows the path's last `@` as the ref: the host may hold one too (`git@host`).
            parts = urlsplit(address)
            path, marked, ref = parts.path.rpartition(fields["ref"])
            url = f"{parts.scheme}://{parts.netloc}{path}" if marked else address
            ref = ref if marked else ""
        named = shown(name or PurePosixPath(url).stem, ref)
        pin = "tag" if ref.startswith(tuple(fields["tags"])) else ""
        yield Fetched(origin=origin, manager=manager, shown=named, url=url, ref=ref, pin=pin)
    elif address.startswith(tuple(fields["archives"])):
        named = shown(name, address) if name else address
        hashed = hashed or fragment.startswith(tuple(fields["hashes"]))
        yield Fetched(origin=origin, manager=manager, shown=named, url=address, archive=True, hashed=hashed)


def fetched_tables(
    manager: str, tables: Callable[[dict[str, object]], Iterable[object]]
) -> Callable[[Origin, str], Iterator[Fetched]]:
    """What a TOML manifest of `manager` fetches: each entry of the dependency `tables` it holds. One that does not
    parse raises the ValueError its reader reports."""

    def fetches(origin: Origin, text: str) -> Iterator[Fetched]:
        for table in tables(load_toml(text)):
            for name, entry in table.items() if isinstance(table, dict) else ():
                # One entry, or one for each environment (uv's sources by marker).
                for each in entry if isinstance(entry, list) else (entry,):
                    yield from fetched_from(origin, manager, name, each)

    return fetches


def declared(origin: Origin, manager: str, text: str, lists: ListDependencies | None) -> Declared:
    """A `Declared` fact for the manifest at `origin`, with the dependencies `lists` reads."""
    if lists is None:
        return Declared(origin=origin, manager=manager)
    direct, development = lists(origin.path, text)
    return Declared(
        origin=origin,
        manager=manager,
        direct=tuple(sorted(set(direct))),
        development=tuple(sorted(set(development))),
    )


def _no(_path: str, _text: str) -> bool:
    return False


def _manifest(
    manager: str,
    declares: Recognise,
    application: Recognise,
    library: Recognise,
    lists: ListDependencies | None,
    fetches: Fetches | None,
) -> Read:
    def read(path: str, text: str) -> Iterator[Fact]:
        origin = Origin(path=path)
        try:
            found: list[Fact] = [declared(origin, manager, text, lists)] if declares(path, text) else []
            found += fetches(origin, text) if fetches is not None and found else ()
            found += [
                kind(origin=origin, manager=manager)
                for kind, recognises in ((Application, application), (Library, library))
                if recognises(path, text)
            ]
        except ValueError as error:  # TOML and JSON parse errors are ValueErrors
            yield unreadable(manager, path, error)
            return
        yield from found

    return read


def manifest_reader(
    *,
    name: str,
    manager: str,
    files: tuple[str, ...],
    declares: Recognise,
    application: Recognise = _no,
    library: Recognise = _no,
    lists: ListDependencies | None = None,
    fetches: Fetches | None = None,
) -> SettingsReader:
    """A reader of `manager`'s manifests: whether each declares dependencies (which, if `lists`; which it `fetches`
    itself), and is an application or library. An unparsable manifest is unknown."""
    read = _manifest(manager, declares, application, library, lists, fetches)
    return SettingsReader(name=name, files=files, read=read)


def key_lock_reader(*, manager: str, keys: Mapping[str, Iterable[Iterable[str]]]) -> SettingsReader:
    """A reader of the JSON files of `manager` that lock where one of their `keys` is set (vcpkg's baseline). One
    that does not parse locks nothing: its manifest's reader, or data-wellformed, reports it."""

    def read(path: str, text: str) -> Iterator[Fact]:
        document = read_json(text)
        if any(nested(document, *key) for key in keys[PurePosixPath(path).name]):
            yield Locked(origin=Origin(path=path), manager=manager)

    return SettingsReader(name=f"{manager} lock settings", files=tuple(keys), read=read)


def lockfile_reader(*, manager: str, files: tuple[str, ...], name: str = "") -> SettingsReader:
    """A reader of `manager`'s lockfiles, which lock by being present."""
    return SettingsReader(
        name=name or f"{manager} lockfile",
        files=files,
        read=lambda path, _text: iter((Locked(origin=Origin(path=path), manager=manager),)),
    )


# Site generator -> the package manager that holds its dependencies (#987).
SITE_MANAGERS: Mapping[str, str] = policy_tables.load("site_dependencies")["managers"]


def managers_of(language: str, managers: Iterable[PackageManager]) -> tuple[PackageManager, ...]:
    """The managers of `language`'s dependencies, or of a site generator's."""
    held_by = SITE_MANAGERS.get(language)
    return tuple(manager for manager in managers if language in manager.languages or manager.name == held_by)


def managed_languages() -> frozenset[str]:
    """Every language and site generator a known package manager holds the dependencies of."""
    return frozenset(SITE_MANAGERS).union(*(manager.languages for manager in known_package_managers()))


__all__ = [
    "SITE_MANAGERS",
    "Application",
    "Declared",
    "Dependencies",
    "Fetched",
    "Fetches",
    "Library",
    "ListDependencies",
    "Lock",
    "Locked",
    "PackageManager",
    "declared",
    "directory_of",
    "fetched_from",
    "fetched_specifier",
    "fetched_tables",
    "known_package_managers",
    "lockfile_reader",
    "managed_languages",
    "managers_of",
    "manifest_reader",
    "shown",
]
