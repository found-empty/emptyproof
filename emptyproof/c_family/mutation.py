"""C-family mutation testing: Mull (`mull-runner`, `mull-cxx`), which mutates the LLVM code Clang makes of any of
them, and dextool mutate and mutant_strain, C and C++ only.

Mull's compiler plugin only embeds mutants; a build with it is not a run. What `mutant_strain.toml` keeps from
mutation or lets pass, and a `// mutate-off` comment, are suppressions (docs/rules.md section 7, #974)."""

from __future__ import annotations

import re
from collections.abc import Iterator

from emptyproof import policy_tables
from emptyproof.ecosystems.model import C_AND_CXX, C_FAMILY
from emptyproof.facts import Setting
from emptyproof.facts.mutation import incremental_when, mutated, mutation_tool
from emptyproof.facts.settings import SettingsReader, file_reader, toml_settings
from emptyproof.facts.suppressions import FILE, GLOBAL, Disabler, Marker, listed
from emptyproof.facts.tools import defined_by, starts, when

MULL_SETTINGS = file_reader("Mull", ("mull.yml",))
DEXTOOL_SETTINGS = file_reader("dextool mutate", (".dextool_mutate.toml",))
MUTANT_STRAIN_SETTINGS = SettingsReader(
    name="mutant_strain",
    files=("mutant_strain.toml",),
    read=lambda path, text: toml_settings("mutant_strain", path, text),
)

MULL = mutation_tool(
    name="Mull",
    languages=C_FAMILY,
    how="mull-runner",
    runs=when(starts(("mull-runner",), ("mull-cxx",)), mutated),
    defined=defined_by(files=(MULL_SETTINGS.name,)),
)
DEXTOOL = mutation_tool(
    name="dextool mutate",
    languages=C_AND_CXX,
    how="dextool mutate",
    runs=when(starts(("dextool", "mutate")), mutated),
    defined=defined_by(files=(DEXTOOL_SETTINGS.name,)),
)
MUTANT_STRAIN = mutation_tool(
    name="mutant_strain",
    languages=C_AND_CXX,
    how="mutant_strain run",
    # `--since <ref>` mutates only the lines changed since the ref.
    runs=incremental_when("mutant_strain", "run", options=("--since",)),
    defined=defined_by(files=(MUTANT_STRAIN_SETTINGS.name,)),
    incremental_how="mutant_strain run --since <ref>",
)


_SAFETY_NET = "safety_nets."
# A safety net's levels below `error`, the lowest first; the nets `warns_by_default` names start at `warn`.
_RELAXED = ("ignore", "warn")
_WARNS = frozenset(policy_tables.load("strength")["mutant_strain_safety_nets"]["warns_by_default"])


def _relaxed(setting: Setting) -> Iterator[tuple[str, ...]]:
    """Each file glob `exclude` never mutates, each name `arid` keeps from mutation, each surviving mutant
    `ignore.mutants` accepts, and each safety net set below its default."""
    if setting.key == "exclude":
        yield from ((glob, FILE, glob) for glob in listed(setting.value))
    elif setting.key in ("arid", "ignore.mutants"):
        yield from ((name, FILE) for name in listed(setting.value))
    elif setting.key.startswith(_SAFETY_NET):
        net = setting.key.removeprefix(_SAFETY_NET)
        if setting.value in (_RELAXED[:1] if net in _WARNS else _RELAXED):
            yield net, GLOBAL


MUTANT_STRAIN_RELAXED = Disabler(tool="mutant_strain", settings="mutant_strain", disabled=_relaxed)
# A comment holding `mutate-off` keeps its line from mutation; a reason follows it.
MUTATE_OFF = Marker(
    tool="mutant_strain",
    languages=C_AND_CXX,
    pattern=re.compile(r"(?://|/\*)[^\n]*?mutate-off(?P<codes>)[ \t:,-]*(?P<reason>[^\n*]*)"),
)
