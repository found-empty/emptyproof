"""What the repository itself fetches, outside any package manager (#985): git submodules and dev container features.

Pre-commit hook repositories are read with their updates (`tools.updaters`).
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from emptyproof.facts import Fact, Origin
from emptyproof.facts.dependencies import Fetched
from emptyproof.facts.manifests import load_json
from emptyproof.facts.settings import SettingsReader
from emptyproof.facts.submodules import GITMODULES, read_submodules
from emptyproof.facts.updates import DEVCONTAINER_FEATURES, GIT_SUBMODULES, PINNED_FEATURES, Reused


def _unparsed(path: str, manager: str) -> Fetched:
    """What a file that does not parse fetches: unknown, so it is not taken for a file that fetches nothing."""
    return Fetched(origin=Origin(path=path), manager=manager, shown="what it fetches", pin="unparsed")


def _submodules(path: str, text: str) -> Iterator[Fact]:
    """Each submodule, pinned by the commit the repository records for it, and as a reference an updater can move."""
    try:
        found = read_submodules(text)
    except ValueError:
        yield _unparsed(path, GIT_SUBMODULES)
        return
    for submodule in found:
        origin = Origin(path=path, at=(submodule.path,))
        branch = submodule.branch
        note = f"{submodule.path} names a branch ({branch}) in {path}: the commit recorded still pins it"
        yield Fetched(
            origin=origin,
            manager=GIT_SUBMODULES,
            shown=submodule.path,
            url=submodule.url,
            pin="commit",
            note=note if branch else "",
        )
        yield Reused(origin=origin, kind=GIT_SUBMODULES, reference=submodule.path)


# A feature's tag, after its last path segment (a registry's port has a `:` too); `latest` names no version.
_TAG = re.compile(r":(?!latest$)([^/:]+)$")


def _features(path: str, text: str) -> Iterator[Fact]:
    """Each feature a dev container installs from a registry or an archive: one at a digest is pinned, as an image
    is; a tag other than `latest` can be moved. A local feature (`./tool`) is the project's own."""
    try:
        found = load_json(text, comments=True)
    except ValueError:
        yield _unparsed(path, DEVCONTAINER_FEATURES)
        return
    features = found.get("features") if isinstance(found, dict) else None
    for feature in features if isinstance(features, dict) else ():
        origin = Origin(path=path, at=("features", feature))
        if "://" in feature:
            yield Fetched(origin=origin, manager=DEVCONTAINER_FEATURES, shown=feature, url=feature, archive=True)
        elif not feature.startswith("."):
            name, _, digest = feature.partition("@")
            tag = _TAG.search(name)
            ref = tag[1] if tag else ""
            pin = "digest" if digest else ""
            yield Fetched(origin=origin, manager=DEVCONTAINER_FEATURES, shown=feature, url=name, ref=ref, pin=pin)
            if ref or digest:  # a version an updater can move (#988)
                kind = PINNED_FEATURES if digest else DEVCONTAINER_FEATURES
                yield Reused(origin=origin, kind=kind, reference=feature)


GITMODULES_READER = SettingsReader(name="git submodules", files=(GITMODULES,), read=_submodules)
# Where a dev container is the repository's own: one elsewhere is a fixture or an example.
DEVCONTAINER_FEATURES_READER = SettingsReader(
    name="dev container features",
    files=(".devcontainer.json", ".devcontainer/devcontainer.json", ".devcontainer/*/devcontainer.json"),
    read=_features,
)

__all__ = ["DEVCONTAINER_FEATURES_READER", "GITMODULES_READER"]
