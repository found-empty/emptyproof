"""Dependency management question: per language and unit, are dependencies declared for a package manager and locked?

A manifest belongs to the unit owning its directory; a lockfile locks its unit and every unit below (a workspace root
lockfile locks its members); an untracked lockfile locks nothing.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath

from emptyproof import policy_tables
from emptyproof.facts import Command, Facts, Origin, Unknown
from emptyproof.facts.auxiliary import selectors
from emptyproof.facts.dependencies import (
    SITE_MANAGERS,
    Application,
    Declared,
    Fetched,
    Library,
    Lock,
    Locked,
    PackageManager,
    directory_of,
    known_package_managers,
    managers_of,
)
from emptyproof.facts.repository import Untracked
from emptyproof.facts.roles import role
from emptyproof.facts.structure import ContentLanguages, Unit
from emptyproof.facts.tools import owner, within
from emptyproof.facts.updates import GIT_SUBMODULES
from emptyproof.questions import Answer, LanguageAnswers, Question, answer_dict, per_unit, unread
from emptyproof.questions.pinning import fetch_pin


@dataclass(frozen=True, slots=True, kw_only=True)
class Fetch:
    """A dependency a manifest fetches itself (#985): where, as written, and the kind of pin it has
    (`policy/fetches.toml`'s `pins`)."""

    origin: Origin
    shown: str
    pin: str
    manager: str = ""
    note: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class DependencyAnswer:
    """Whether the dependencies of `language` in `unit` are managed and, where required, locked.

    `declared`: (manager, manifest) pairs; `locked`: what locks them. `answer` is yes when nothing is declared or the
    declared is locked or need not be; no when a lock is missing; unknown when a manifest could not be read."""

    language: str
    unit: str = "."
    answer: Answer
    declared: tuple[tuple[str, str], ...] = ()
    locked: tuple[str, ...] = ()
    lock_required: bool = False
    lock_hints: tuple[str, ...] = ()
    suggested: tuple[str, ...] = ()
    unknowns: tuple[str, ...] = ()
    fetched: tuple[Fetch, ...] = ()

    @property
    def none_declared(self) -> bool:
        """Whether the unit is known to declare nothing: the one test of every dependency question (#984). Not so
        where no package manager is known, or a manifest could not be read."""
        return self.answer is not Answer.IMPOSSIBLE and not self.declared and not self.unknowns

    def managers(self) -> tuple[str, ...]:
        return tuple(sorted({manager for manager, _ in self.declared}))

    def manifests(self) -> tuple[str, ...]:
        return tuple(sorted({path for _, path in self.declared}))

    def as_dict(self) -> dict[str, object]:
        return answer_dict(
            self,
            self.answer,
            declared=[{"manager": manager, "manifest": path} for manager, path in self.declared],
            locked=list(self.locked),
            lock_required=self.lock_required,
            fetched=[
                {"manifest": found.origin.path, "dependency": found.shown, "pin": found.pin} for found in self.fetched
            ],
            unknowns=list(self.unknowns),
        )


type _Managers = tuple[PackageManager, ...]
type _Named = tuple[str, ...]


class _Unit:
    """Where facts belong among the units of the project."""

    def __init__(self, facts: Facts, unit: str, auxiliary: _Named = (), *, sites_apart: bool = False) -> None:
        self.unit = unit
        self.units = tuple(found.directory for found in facts.of(Unit))
        self.concerns, self.named = frozenset(auxiliary), selectors(facts)
        self.untracked = {fact.origin.path for fact in facts.of(Untracked)}
        # Each manifest in a documentation site's folder, with that site; none while they are being found.
        self.sites_apart, self.sited = sites_apart, dict[str, str]()
        self.sited = self._sited(facts)

    def _sited(self, facts: Facts) -> dict[str, str]:
        """Each of the unit's manifests that is in a documentation site's folder, by its generator's manager, with the
        deepest such site (#987): that site's own, and the unit's too only where the site is the unit's folder."""
        found: dict[str, str] = {}
        for content in facts.of(ContentLanguages):
            for holds in {SITE_MANAGERS[name] for name in content.languages if name in SITE_MANAGERS}:
                for fact in facts.where(Declared, manager=holds):
                    path, site = fact.origin.path, content.origin.path
                    deeper = within(site, found.get(path, "."))
                    if within(directory_of(path), site) and deeper and _Unit.owns(self, path):
                        found[path] = site
        return found

    def owns(self, path: str) -> bool:
        """Whether a manifest is the unit's own: in its directory, not in a unit below, and not vendored or auxiliary
        code (see `Selectors.apart`) the answer is not about (`concerns`). Where the unit's sites are asked apart, a
        manifest in the folder of a site below the unit's is that site's alone."""
        by = self.named.apart(path, self.unit)
        apart = role(path) == "vendored" or (by != "" and by not in self.concerns)
        sited = self.sites_apart and self.sited.get(path, self.unit) != self.unit
        return owner(directory_of(path), self.units) == self.unit and not apart and not sited

    def under(self, directory: str) -> bool:
        """Whether the place is in `directory` or below it."""
        return within(self.unit, directory)

    def locked_by(self, path: str, *, nested: bool) -> bool:
        """Whether a committed lockfile locks the place: at or above its directory, or, with `nested` (such as
        `requirements/*.txt`), anywhere the unit owns."""
        return path not in self.untracked and (self.under(directory_of(path)) or (nested and _Unit.owns(self, path)))


class _Site(_Unit):
    """Where a site generator's facts belong in a unit (#987): the manifests in a site's folder or below, or, where
    there are none, those above it. What locks the unit locks its sites, as a lock between the two does."""

    def __init__(self, facts: Facts, unit: str, generator: str) -> None:
        super().__init__(facts, unit)
        found = facts.of(ContentLanguages)
        sites = [each.origin.path for each in found if generator in each.languages]
        self.sites = tuple(site for site in sites if owner(site, self.units) == unit)
        # The manifests of the sites that have their own, and the sites left to the manifests above them.
        self.own = {path for path, site in self.sited.items() if site in self.sites}
        self.bare = tuple(site for site in self.sites if site not in {self.sited[path] for path in self.own})

    def owns(self, path: str) -> bool:
        above = any(within(site, directory_of(path)) for site in self.bare)
        return path in self.own or (above and super().owns(path))

    def under(self, directory: str) -> bool:
        return any(within(site, directory) for site in self.sites)


def _lock_required(manager: PackageManager, facts: Facts, place: _Unit) -> bool:
    if manager.lock is not Lock.APPLICATIONS:
        return manager.lock is Lock.ALWAYS
    if isinstance(place, _Site):
        return True  # built, never depended on: an application (#987)
    if any(place.owns(fact.origin.path) for fact in facts.where(Application, manager=manager.name)):
        return True
    library = any(place.owns(fact.origin.path) for fact in facts.where(Library, manager=manager.name))
    return manager.applications_by_default and not library


def _hidden(path: str) -> bool:
    return any(part.startswith(".") for part in PurePosixPath(path).parent.parts)


def _lockfiles(managers: tuple[PackageManager, ...], facts: Facts, place: _Unit) -> Iterator[Locked]:
    """The lockfiles of `managers` that lock the unit."""
    nested = {manager.name: manager.nested_locks for manager in managers}
    for fact in facts.of(Locked):
        if fact.manager in nested and place.locked_by(fact.origin.path, nested=nested[fact.manager]):
            yield fact


def _locks(managers: tuple[PackageManager, ...], facts: Facts, place: _Unit) -> tuple[str, ...]:
    """What locks the unit's dependencies: its lockfiles (those in hidden, CI-owned directories only when no other
    does) and CI commands that verify them."""
    found = [fact.origin.path for fact in _lockfiles(managers, facts, place)]
    files = [path for path in found if not _hidden(path)] or found
    verified = (
        f"CI ({command.origin.path})"
        for command in facts.of(Command)
        if any(manager.verified_by(command) for manager in managers)
    )
    return tuple(dict.fromkeys((*files, *verified)))


def _declared(names: set[str], facts: Facts, place: _Unit) -> tuple[tuple[str, str], ...]:
    found = facts.of(Declared)
    return tuple(
        (fact.manager, fact.origin.path) for fact in found if fact.manager in names and place.owns(fact.origin.path)
    )


def _fetched(managers: tuple[PackageManager, ...], facts: Facts, place: _Unit) -> tuple[Fetch, ...]:
    """What the unit's manifests fetch themselves, each with the kind of pin it has: `locked` where its manager's
    lockfile settles it (one that records what was resolved: `Locked.resolves`)."""
    names = {manager.name for manager in managers}
    locked = {lock.manager for lock in _lockfiles(managers, facts, place) if lock.resolves}
    return tuple(
        Fetch(origin=fact.origin, shown=fact.shown, pin="locked" if fact.manager in locked else fetch_pin(fact))
        for fact in facts.of(Fetched)
        if fact.manager in names and place.owns(fact.origin.path)
    )


_REPOSITORY = policy_tables.load("fetches")["repository"]


def _in_order(words: list[str], wanted: list[str]) -> bool:
    """Whether a command is of `wanted`'s program and holds the rest of `wanted` in that order, whatever lies between
    (`git -C ext submodule update --init --remote`)."""
    rest = iter(words[1:])
    return words[:1] == wanted[:1] and all(word in rest for word in wanted[1:])


def _followed(facts: Facts) -> str:
    """The kind of pin every submodule has where a command moves them to whatever their branches have (`git submodule
    update --remote`), or where a command CI runs could not be read and may; "" where the recorded commits hold."""
    commands = [" ".join(command.argv).split() for command in facts.of(Command)]
    if any(_in_order(words, follows) for words in commands for follows in _REPOSITORY["follows"]):
        return "followed"
    return "unread" if any(unknown.hides == "commands" for unknown in facts.of(Unknown)) else ""


def repository_fetches(facts: Facts) -> tuple[Fetch, ...]:
    """What the repository itself fetches, outside any package manager (pre-commit hooks, dev container features,
    submodules), each with the kind of pin it has (#985)."""
    followed = _followed(facts)
    return tuple(
        Fetch(
            origin=fact.origin,
            shown=fact.shown,
            pin=followed if followed and fact.manager == GIT_SUBMODULES else fetch_pin(fact),
            manager=fact.manager,
            note=fact.note,
        )
        for fact in facts.of(Fetched)
        if fact.manager in _REPOSITORY["fetched"]
    )


def _unknowns(names: set[str], facts: Facts, place: _Unit) -> tuple[str, ...]:
    """The unit's own manifests that could not be read."""
    return tuple(unread(fact) for fact in facts.of(Unknown) if names & set(fact.tools) and place.owns(fact.origin.path))


def _answer(declared: bool, settled: bool, unknown: bool) -> Answer:
    """Unknown when a manifest could not be read and what was read does not settle it."""
    if unknown and not (declared and settled):
        return Answer.UNKNOWN
    return Answer.YES if settled else Answer.NO


def _place(facts: Facts, unit: str, language: str, auxiliary: _Named, *, apart: bool) -> _Unit:
    """Where `language`'s facts belong in `unit`: a site generator's are its sites'."""
    site = language in SITE_MANAGERS
    return _Site(facts, unit, language) if site else _Unit(facts, unit, auxiliary, sites_apart=apart)


def dependency_answer(
    language: str, facts: Facts, managers: _Managers, unit: str = ".", auxiliary: _Named = (), *, apart: bool = False
) -> DependencyAnswer:
    """Whether `language`'s dependencies in `unit` (or its `auxiliary` code) are managed and locked. With `apart`,
    for a check that asks each documentation site too: a site's own manifest is then not the unit's."""
    known = managers_of(language, managers)
    if not known:
        return DependencyAnswer(language=language, unit=unit, answer=Answer.IMPOSSIBLE)
    place = _place(facts, unit, language, auxiliary, apart=apart)
    names = {manager.name for manager in known}
    declared = _declared(names, facts, place)
    declaring = tuple(manager for manager in known if manager.name in {name for name, _ in declared})
    required = any(_lock_required(manager, facts, place) for manager in declaring)
    locked = _locks(declaring, facts, place) if required else ()
    unknowns = _unknowns(names, facts, place)
    return DependencyAnswer(
        language=language,
        unit=unit,
        answer=_answer(bool(declared), not declared or not required or bool(locked), bool(unknowns)),
        declared=declared,
        locked=locked,
        lock_required=required,
        lock_hints=tuple(dict.fromkeys(manager.lock_hint for manager in declaring if manager.lock_hint)),
        suggested=tuple(manager.name for manager in known if manager.suggested),
        unknowns=unknowns,
        fetched=_fetched(declaring, facts, place),
    )


def dependency_management(language: str, facts: Facts) -> LanguageAnswers[DependencyAnswer]:
    """Whether `language`'s dependencies are managed and locked in each unit that has it."""
    managers = known_package_managers()
    return per_unit(
        language,
        facts,
        lambda unit, named: dependency_answer(language, facts, managers, unit, named, apart=True),
    )


DEPENDENCY_MANAGEMENT_QUESTION = Question(
    name="dependency-management",
    description="Are each language's dependencies in each unit declared for a package manager, and locked?",
    answer=dependency_management,
)

__all__ = [
    "DEPENDENCY_MANAGEMENT_QUESTION",
    "DependencyAnswer",
    "Fetch",
    "dependency_answer",
    "dependency_management",
    "repository_fetches",
]
