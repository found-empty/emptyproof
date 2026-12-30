"""The pinning question: which reusable steps does CI refer to, and what is each pinned to?

Answered for the whole project, whether or not a step runs. Local steps (`./.github/actions/x`) are not references.
Yes when every reference is pinned to a full commit; the policy decides any exceptions (tags of GitHub's own actions).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from emptyproof import policy_tables
from emptyproof.ci import CiProvider
from emptyproof.components import known
from emptyproof.facts import CiConfiguration, Facts, Origin, StepReference
from emptyproof.facts.dependencies import Fetched
from emptyproof.facts.updates import BaseImage
from emptyproof.questions import Answer, LanguageAnswers, Question, answer_dict

FULL_COMMIT = re.compile(r"[0-9a-f]{40}")
SHORT_COMMIT = re.compile(r"[0-9a-f]{7,39}")
# A tag's name: a version, or a name before one of two numbers or more (`release-1.12.1`, `curl-8_5_0`). A name before
# one number (`stable-2`) or holding none is a branch's.
VERSION_TAG = re.compile(r"(?:v?\d+(?:[._]\d+)*|[A-Za-z]\w*[-_]v?\d+(?:[._]\d+)+)(?:[-+][\w.]+)?")
_GIT = policy_tables.load("fetches")["git"]
_TABLE = policy_tables.load("pinning")
OFFICIAL_OWNERS = tuple(_TABLE["official_owners"])
LOCAL_PREFIXES = tuple(_TABLE["local_prefixes"])
_LONGEST_PATTERN: int = _TABLE["longest_made_up_pattern"]


def _said(pin: str) -> str:
    """How a reference with this kind of pin (`policy/fetches.toml`'s `pins`) is pinned."""
    said: str = _PINS[pin]["said"]
    return said.removeprefix("is ")


_PINS = policy_tables.load("fetches")["pins"]
UNPINNED = _said("none")
BRANCH = _said("branch")
TAG = _said("tag")
SHORT = _said("short")
MADE_UP = _said("made-up")
# A base image whose tag, or name, is given only when the image is built (`FROM node:${VERSION}`).
ARGUMENT_TAG = "its tag is a build argument"
ARGUMENT = "a build argument names it"


def pinning(reference: str) -> str | None:
    """How loosely `reference` is pinned; None when it is pinned to a commit (or a digest) or is local."""
    if reference.startswith(LOCAL_PREFIXES):
        return None
    if reference.startswith("docker://"):
        return _tagged(reference)  # as a base image is: no tag or `latest` is no pin (#891)
    pin = ref_pin(reference.partition("@")[2])
    return None if pin == "commit" else _said(pin)


def ref_pin(ref: str) -> str:
    """The kind of pin a git ref is (`policy/fetches.toml`'s `pins`): a commit, an abbreviated or made-up one, a tag
    (version-shaped, or under `refs/tags/`), a branch (any other name), or none."""
    if not ref:
        return "none"
    if FULL_COMMIT.fullmatch(ref):
        return "made-up" if _repeats(ref) else "commit"
    if SHORT_COMMIT.fullmatch(ref):
        return "short"
    for kind, prefix in _GIT["refs"].items():
        if ref.startswith(prefix):
            return str(kind)
    return "tag" if VERSION_TAG.fullmatch(ref) else "branch"


# A git archive's URL: the ref it is of, and whether the URL says it is a branch (GitHub's `refs/heads/`).
_ARCHIVE_REF = re.compile(
    r"/(?:archive|tarball|zipball)/(?:refs/(?P<kind>tags|heads)/)?(?P<ref>[^/]+?)(?:\.tar\.\w+|\.tgz|\.zip)?$"
)
_NEWEST = frozenset(policy_tables.load("fetches")["archives"]["newest"])
_PATH_WORDS = re.compile(r"[^/._-]+")


def fetch_pin(fetched: Fetched) -> str:
    """The kind of pin a dependency a manifest fetches has (#985): the one its form gives it; else a git dependency's
    by its ref; an archive's by its content hash, else by the ref its URL names, else by its name (one of whatever is
    newest is no pin)."""
    if fetched.pin or fetched.hashed:
        return fetched.pin or "hash"
    if "$" in (fetched.url if fetched.archive else fetched.ref):
        return "unresolved"
    if not fetched.archive:
        return ref_pin(fetched.ref)
    if (found := _ARCHIVE_REF.search(fetched.url)) is not None:
        return "branch" if found["kind"] == "heads" else ref_pin(found["ref"])
    words = {word.lower() for word in _PATH_WORDS.findall(urlsplit(fetched.url).path)}
    return "none" if words & _NEWEST else "release"


def image_pinning(reference: str) -> str | None:
    """How loosely a Dockerfile's base image is pinned: None to a digest, a tag, or not at all (no tag, `latest`, or
    one that a build argument gives)."""
    if "$" in reference and "@sha256:" not in reference:
        return ARGUMENT_TAG if "$" in _tag(reference) else ARGUMENT
    return _tagged(reference)


def _tag(reference: str) -> str:
    """An image's tag, "" when it has none (a registry's port is no tag: `localhost:5000/tool`)."""
    return reference.rpartition("/")[2].partition(":")[2]


def _tagged(reference: str) -> str | None:
    """How loosely an image is pinned: None to a digest, a tag, or not at all (no tag, or `latest`)."""
    if "@sha256:" in reference:
        return None
    tag = _tag(reference)
    return TAG if tag and tag != "latest" else UNPINNED


def _repeats(sha: str) -> bool:
    """Whether `sha` repeats a pattern of at most `_LONGEST_PATTERN` characters (upstream #480: `0000…`, `0123…`).

    Checking the SHA really exists would need the network.
    """
    return any(sha[period:] == sha[:-period] for period in range(1, _LONGEST_PATTERN + 1))


@dataclass(frozen=True, slots=True, kw_only=True)
class Reference:
    """A step reference in CI file `path`: `how` loosely it is pinned (None: to a commit), whether GitHub publishes
    it, and where the file first writes it."""

    path: str
    reference: str
    how: str | None
    origin: Origin
    official: bool = False
    # A Dockerfile's base image (pinned to a digest), not a CI step (pinned to a commit).
    image: bool = False

    @property
    def digest(self) -> bool:
        """Whether a digest pins it, not a commit: a base image, or a `docker://` step (#891)."""
        return self.image or self.reference.startswith("docker://")


@dataclass(frozen=True, slots=True, kw_only=True)
class PinningAnswer:
    """Yes when every reference is pinned to a commit; impossible when no CI provider used has reusable steps."""

    language: str = ""
    unit: str = "."
    answer: Answer
    references: tuple[Reference, ...] = ()

    def loose(self) -> tuple[Reference, ...]:
        return tuple(reference for reference in self.references if reference.how)

    def as_dict(self) -> dict[str, object]:
        return answer_dict(
            self,
            self.answer,
            references=[
                {"path": found.path, "reference": found.reference, "pinning": found.how} for found in self.references
            ],
        )


def _has_reusable_steps(facts: Facts) -> bool:
    providers = {provider.name: provider for provider in known(CiProvider)}
    used = (providers.get(configuration.provider) for configuration in facts.of(CiConfiguration))
    return any(provider is not None and provider.step_references is not None for provider in used)


def pinning_answer(facts: Facts, language: str = "") -> PinningAnswer:
    """What CI's reusable steps, and Dockerfiles' base images, are pinned to."""
    images = _images(facts)
    if not _has_reusable_steps(facts):
        # Nothing to pin unless a Dockerfile builds from an image.
        answer = _answered(images) if images else Answer.IMPOSSIBLE
        return PinningAnswer(language=language, answer=answer, references=images)
    references = _steps(facts) + images
    return PinningAnswer(language=language, answer=_answered(references), references=references)


def _steps(facts: Facts) -> tuple[Reference, ...]:
    """The reusable steps CI refers to, other than local ones."""
    # A local composite action's references are recorded per job using it; count them once.
    written: dict[tuple[str, str], Origin] = {}
    for fact in facts.of(StepReference):
        written.setdefault((fact.origin.path, fact.reference), fact.origin)
    return tuple(
        Reference(
            path=path,
            reference=reference,
            how=pinning(reference),
            official=reference.startswith(OFFICIAL_OWNERS),
            origin=origin,
        )
        for (path, reference), origin in written.items()
        if not reference.startswith(LOCAL_PREFIXES)
    )


def _images(facts: Facts) -> tuple[Reference, ...]:
    """The images Dockerfiles build from."""
    return tuple(
        Reference(
            path=image.origin.path,
            reference=image.reference,
            how=image_pinning(image.reference),
            origin=image.origin,
            image=True,
        )
        for image in facts.of(BaseImage)
    )


def _answered(references: tuple[Reference, ...]) -> Answer:
    """No when one is loosely pinned, else yes."""
    return Answer.NO if any(reference.how for reference in references) else Answer.YES


def pinned_steps(language: str, facts: Facts) -> LanguageAnswers[PinningAnswer]:
    return LanguageAnswers(language=language, units=(pinning_answer(facts, language),))


PINNING_QUESTION = Question(
    name="action-pinning",
    description="Which reusable steps does CI refer to, and what is each pinned to?",
    answer=pinned_steps,
)

__all__ = [
    "ARGUMENT",
    "ARGUMENT_TAG",
    "BRANCH",
    "MADE_UP",
    "PINNING_QUESTION",
    "SHORT",
    "TAG",
    "UNPINNED",
    "PinningAnswer",
    "Reference",
    "fetch_pin",
    "image_pinning",
    "pinned_steps",
    "pinning",
    "pinning_answer",
    "ref_pin",
]
