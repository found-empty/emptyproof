"""Git submodules, as `.gitmodules` declares them: dependencies pinned by the commit the repository records (#985)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from emptyproof.facts.manifests import ini_sections

GITMODULES = ".gitmodules"
_SECTION = re.compile(r'submodule\s+"(?P<name>.*)"')
# The host and owner of a repository URL: https://host/owner/repo, ssh://git@host/owner/repo, git@host:owner/repo.
_OWNER = re.compile(r"^(?:[\w+]+://)?(?:[^@/]+@)?([^/:]+)[:/]+([^/]+)/")


@dataclass(frozen=True, slots=True, kw_only=True)
class Submodule:
    """A submodule: where it is checked out, where it comes from, and the branch `.gitmodules` names for it."""

    path: str
    url: str = ""
    branch: str = ""


def read_submodules(text: str) -> tuple[Submodule, ...]:
    """The submodules a `.gitmodules` file declares; a ValueError when it does not parse."""
    sections = ini_sections(text, comments=True)
    found = (
        (match["name"], {key: value.strip('"') for key, value in keys.items()})
        for section, keys in sections.items()
        if (match := _SECTION.fullmatch(section))
    )
    return tuple(
        Submodule(path=keys.get("path", name).strip("/"), url=keys.get("url", ""), branch=keys.get("branch", ""))
        for name, keys in found
    )


def submodules(text: str) -> tuple[Submodule, ...]:
    """The submodules a `.gitmodules` file declares; none when it does not parse (the reader of what the repository
    fetches says so)."""
    try:
        return read_submodules(text)
    except ValueError:
        return ()


def _owner(url: str) -> tuple[str, str] | None:
    found = _OWNER.match(url)
    return (found[1].casefold(), found[2].casefold()) if found else None


def foreign(submodule: Submodule, origin: str | None) -> bool:
    """Whether a submodule is another owner's: not one at a relative URL, or of the host and owner of the
    repository's `origin` (#246)."""
    own = _owner(origin) if origin else None
    return not submodule.url.startswith(("../", "./")) and (own is None or _owner(submodule.url) != own)


__all__ = ["GITMODULES", "Submodule", "foreign", "read_submodules", "submodules"]
