"""Upstream #987: a documentation site's dependencies are judged by its generator's manifest, in the site's place."""

from __future__ import annotations

import unittest
from typing import ClassVar

from emptyproof.checks.dependency_management import dependency_management
from emptyproof.checks.dependency_updates import dependency_updates
from emptyproof.core import Check, Result, Status
from emptyproof.facts import Facts, Origin
from emptyproof.facts.dependencies import Declared, known_package_managers
from emptyproof.facts.structure import ContentLanguages
from emptyproof.questions.dependencies import dependency_answer
from tests.support import make_context, temp_project

MKDOCS = {"mkdocs.yml": "site_name: x\n", "docs/index.md": "# x\n"}
SPHINX = {"docs/conf.py": "project = 'x'\nextensions = []\n", "docs/index.rst": "x\n=\n"}
VITEPRESS = {"docs/.vitepress/config.mts": "export default {}\n", "docs/index.md": "# x\n"}
HASHED = "mkdocs==1.6.0 --hash=sha256:0a1b\n"
PACKAGE = '{"devDependencies": {"left-pad": "1.0.0"}}'
LIBRARY = {
    "pyproject.toml": "[project]\nname = 'a'\ndependencies = ['requests']\n",
    "src/a/__init__.py": "X = 1\n",
}
# Generator -> (its site, its manifest, its lock).
SITES = {
    "MkDocs": (MKDOCS, {"requirements.txt": "mkdocs\n"}, {"requirements.txt": HASHED}),
    "Sphinx": (SPHINX, {"docs/requirements.txt": "sphinx\n"}, {"docs/requirements.txt": HASHED}),
    "Hugo": (
        {"hugo.toml": "title = 'x'\n", "content/a.md": "# a\n"},
        {"go.mod": "module x\n\nrequire github.com/a/theme v1.0.0\n"},
        {"go.sum": "github.com/a/theme v1.0.0 h1:abc=\n"},
    ),
    "Jekyll": (
        {"_config.yml": "theme: minima\n", "_posts/2026-01-01-a.md": "---\n---\n# a\n"},
        {"Gemfile": "source 'https://rubygems.org'\ngem 'jekyll'\n"},
        {"Gemfile.lock": "GEM\n"},
    ),
    "Docusaurus": (
        {"website/docusaurus.config.js": "module.exports = {};\n", "website/docs/a.md": "# a\n"},
        {"website/package.json": PACKAGE},
        {"website/package-lock.json": "{}"},
    ),
    "VitePress": (VITEPRESS, {"package.json": PACKAGE}, {"package-lock.json": "{}"}),
}


def _run(check: Check, *files: dict[str, str]) -> Result:
    merged = {path: text for each in files for path, text in each.items()}
    with temp_project(merged) as root:
        return check.run(make_context(root))


SITE = "Documentation site"


def _place(result: Result, ecosystem: str = SITE) -> tuple[Status, str] | None:
    """The status and message of the ecosystem's first place, or None where it has none."""
    found = [place.result for place in result.places if place.ecosystem == ecosystem]
    return (found[0].status, found[0].message) if found else None


def _status(result: Result, ecosystem: str = SITE) -> Status | None:
    return found[0] if (found := _place(result, ecosystem)) else None


def _message(result: Result, ecosystem: str = SITE) -> str:
    return found[1] if (found := _place(result, ecosystem)) else ""


class SiteDependencyTests(unittest.TestCase):
    def test_each_generator_s_manifest_is_judged_in_the_site_s_place(self) -> None:
        for generator, (site, manifest, lock) in SITES.items():
            with self.subTest(generator=generator):
                (declared,) = manifest
                status, message = _place(_run(dependency_management, site, manifest)) or (None, "")
                self.assertEqual(status, Status.WARN)
                self.assertIn(f"dependencies are declared in {declared} (", message)
                self.assertIn("but not locked", message)
                (locked,) = lock
                status, message = _place(_run(dependency_management, site, manifest, lock)) or (None, "")
                self.assertEqual(status, Status.PASS)
                self.assertIn(f"and locked in {locked}", message)

    def test_a_site_with_no_manifest_and_a_generator_with_no_manager_are_not_warned_about(self) -> None:
        book = {"book.toml": "[book]\ntitle = 'x'\n", "src/SUMMARY.md": "# s\n", "Cargo.toml": "[package]\nname='a'\n"}
        nothing = (Status.SKIP, "no dependencies are declared")
        self.assertEqual(_place(_run(dependency_management, MKDOCS)), nothing)
        # mdBook has no manager to ask: the check has no place for its site (#993).
        self.assertIsNone(_place(_run(dependency_management, book)))
        self.assertEqual(_run(dependency_management, book).status, Status.SKIP)

    def test_a_site_always_needs_a_lock_whatever_the_product_beside_it_is(self) -> None:
        """A gem need not lock; the site beside it is built, never depended on."""
        site, manifest, _ = SITES["Jekyll"]
        gem = {"a.gemspec": "Gem::Specification.new { |s| s.name = 'a' }\n", "lib/a.rb": "X = 1\n"}
        result = _run(dependency_management, site, manifest, gem)
        self.assertEqual(_status(result, "Ruby"), Status.PASS)
        self.assertEqual(_place(result), (Status.WARN, "dependencies are declared in Gemfile (Bundler) but not locked"))

    def test_a_manifest_in_the_site_s_folder_is_the_site_s_and_one_above_is_not(self) -> None:
        result = _run(dependency_management, SPHINX, LIBRARY, {"docs/requirements.txt": HASHED})
        self.assertEqual(
            _place(result),
            (
                Status.PASS,
                "dependencies are declared in docs/requirements.txt (Python packages) and locked in "
                "docs/requirements.txt",
            ),
        )

    def test_with_none_in_its_folder_a_site_uses_the_manifest_above_it(self) -> None:
        result = _run(dependency_management, SPHINX, LIBRARY)
        self.assertEqual(
            _place(result),
            (Status.WARN, "dependencies are declared in pyproject.toml (Python packages) but not locked"),
        )

    def test_another_manager_s_manifest_in_the_site_s_folder_is_not_the_site_s(self) -> None:
        other = {"docs/environment.yml": "dependencies:\n  - sphinx\n", "requirements.txt": "sphinx\n"}
        result = _run(dependency_management, SPHINX, other)
        self.assertEqual(
            _place(result),
            (Status.WARN, "dependencies are declared in requirements.txt (Python packages) but not locked"),
        )
        # It stays the unit's: no site has taken it.
        self.assertIn("docs/environment.yml", _message(result, "Python"))

    def test_a_manifest_above_a_site_deep_in_the_project_is_the_site_s(self) -> None:
        deep = {f"a/{path}": text for path, text in SPHINX.items()}
        for manifest, locked in (("sphinx\n", Status.WARN), (HASHED, Status.PASS)):
            with self.subTest(manifest=manifest):
                result = _run(
                    dependency_management, deep, {"a/requirements.txt": manifest, "b/requirements.txt": "x\n"}
                )
                self.assertEqual(_status(result), locked)
                self.assertIn("dependencies are declared in a/requirements.txt (Python packages)", _message(result))

    def test_what_locks_the_unit_locks_a_site_that_uses_its_manifest(self) -> None:
        """A hashed requirements file locks wherever the unit has it, as for the unit's code."""
        locks = {".github/requirements/docs.txt": HASHED}
        self.assertEqual(_status(_run(dependency_management, SPHINX, LIBRARY, locks)), Status.PASS)

    def test_a_lock_between_the_unit_and_its_site_locks_the_site(self) -> None:
        deep = {"w/site/hugo.toml": "title = 'x'\n", "w/site/content/a.md": "# a\n"}
        module = {"w/site/go.mod": "module x\n\nrequire github.com/a/theme v1.0.0\n"}
        self.assertEqual(_status(_run(dependency_management, deep, module)), Status.WARN)
        self.assertEqual(_status(_run(dependency_management, deep, module, {"w/go.sum": ""})), Status.PASS)

    def test_a_lock_above_the_site_locks_it(self) -> None:
        result = _run(dependency_management, SPHINX, LIBRARY, {"docs/requirements.txt": "sphinx\n", "uv.lock": ""})
        self.assertEqual(_status(result), Status.PASS)

    def test_another_unit_s_manifest_is_not_the_site_s(self) -> None:
        other = {"tool/package.json": PACKAGE, "tool/index.js": "module.exports = 1;\n"}
        result = _run(dependency_management, MKDOCS, other)
        self.assertEqual(_place(result), (Status.SKIP, "no dependencies are declared"))

    def test_another_unit_in_the_site_s_folder_leaves_the_site_the_manifest_above_it(self) -> None:
        """Review of #987: a plugin's own package in the site's folder is no manifest of the site's."""
        plugin = {"docs/plugin/pyproject.toml": "[project]\nname = 'g'\ndependencies = ['b']\n", "docs/plugin/g.py": ""}
        result = _run(dependency_management, SPHINX, plugin, {"requirements.txt": "sphinx\n"})
        self.assertEqual(
            _place(result),
            (Status.WARN, "dependencies are declared in requirements.txt (Python packages) but not locked"),
        )

    def test_a_site_s_own_manifest_is_not_the_product_s(self) -> None:
        """Judged in the site's place, not merged into the product's."""
        result = _run(dependency_management, SPHINX, LIBRARY, {"docs/requirements.txt": "sphinx\n", "uv.lock": ""})
        self.assertEqual(
            _place(result, "Python"),
            (Status.PASS, "dependencies are declared in pyproject.toml (Python packages) and locked in uv.lock"),
        )
        self.assertIn("declared in docs/requirements.txt (Python packages)", _message(result))

    def test_a_site_below_another_keeps_its_own_manifest(self) -> None:
        manual = {"manual/conf.py": "project = 'x'\n", "manual/index.rst": "x\n=\n"}
        own = {"manual/requirements.txt": "sphinx\n"}
        root = "dependencies are declared in requirements.txt (Python packages) and locked in requirements.txt"
        result = _run(dependency_management, MKDOCS, manual, own, {"requirements.txt": HASHED})
        self.assertEqual(
            _message(result),
            f"MkDocs: {root}; Sphinx: dependencies are declared in manual/requirements.txt (Python packages) and "
            "locked in requirements.txt",
        )
        # Whichever generator's site is the one below.
        guide = {"guide/mkdocs.yml": "site_name: x\n", "guide/docs/index.md": "# x\n", "guide/requirements.txt": "m\n"}
        sphinx = {"conf.py": "project = 'x'\n", "index.rst": "x\n=\n", "requirements.txt": HASHED}
        self.assertEqual(
            _message(_run(dependency_management, guide, sphinx)),
            "MkDocs: dependencies are declared in guide/requirements.txt (Python packages) and locked in "
            f"requirements.txt; Sphinx: {root}",
        )
        # With none of its own it has the one above it, though that is the site's it is below.
        book = {f"guide/{path}": text for path, text in manual.items()}
        self.assertEqual(
            _message(_run(dependency_management, guide, book, LIBRARY)),
            "MkDocs: dependencies are declared in guide/requirements.txt (Python packages) but not locked; Sphinx: "
            "dependencies are declared in guide/requirements.txt, pyproject.toml (Python packages) but not locked",
        )
        # With none of its own, it has the one above it, which the site there shares with the unit.
        self.assertEqual(_message(_run(dependency_management, MKDOCS, manual, {"requirements.txt": HASHED})), root)

    def test_a_manifest_is_the_deepest_site_s_in_whatever_order_the_sites_are_found(self) -> None:
        for sites in (("guide", "."), (".", "guide")):
            with self.subTest(sites=sites):
                found = [
                    ContentLanguages(origin=Origin(path=site), ecosystem=SITE, languages=frozenset({"MkDocs"}))
                    for site in sites
                ]
                manifests = [
                    Declared(origin=Origin(path=path), manager="Python packages")
                    for path in ("requirements.txt", "guide/requirements.txt")
                ]
                answer = dependency_answer("MkDocs", Facts([*found, *manifests]), known_package_managers())
                self.assertEqual(
                    answer.declared,
                    (("Python packages", "requirements.txt"), ("Python packages", "guide/requirements.txt")),
                )
                unit = dependency_answer("Python", Facts([*found, *manifests]), known_package_managers(), apart=True)
                self.assertEqual(unit.declared, (("Python packages", "requirements.txt"),))

    def test_a_site_in_a_unit_below_has_no_manifest_of_the_unit_above(self) -> None:
        below = {f"a/{path}": text for path, text in {**LIBRARY, **SPHINX}.items()}
        result = _run(dependency_management, below, {"requirements.txt": "sphinx\n", "tool.py": "x = 1\n"})
        self.assertEqual(
            _place(result),
            (Status.WARN, "dependencies are declared in a/pyproject.toml (Python packages) but not locked"),
        )


class SiteUpdateTests(unittest.TestCase):
    def test_an_updater_is_asked_for_a_site_s_manifest(self) -> None:
        site, manifest, _ = SITES["MkDocs"]
        self.assertEqual(_run(dependency_updates, site, manifest).status, Status.FAIL)
        dependabot = {
            ".github/dependabot.yml": "version: 2\nupdates:\n  - package-ecosystem: pip\n    directory: /\n"
            "    schedule:\n      interval: weekly\n    cooldown:\n      default-days: 7\n"
        }
        result = _run(dependency_updates, site, manifest, dependabot)
        self.assertEqual(_status(result), Status.PASS)

    def test_a_site_s_own_manifest_is_asked_in_the_site_s_place_alone(self) -> None:
        other = {".github/dependabot.yml": "version: 2\nupdates:\n  - package-ecosystem: npm\n    directory: /\n"}
        result = _run(dependency_updates, SPHINX, LIBRARY, {"docs/requirements.txt": "sphinx\n"}, other)
        self.assertEqual(
            _message(result, "Python"), "the dependencies in pyproject.toml (Python packages) are not updated"
        )
        self.assertEqual(
            _message(result), "the dependencies in docs/requirements.txt (Python packages) are not updated"
        )


class LockRequiredTests(unittest.TestCase):
    """Whether a lock is asked is each manager's own: another's application or library beside it says nothing."""

    GEMFILE: ClassVar = {"Gemfile": "source 'https://rubygems.org'\ngem 'rake'\n", "lib/a.rb": "X = 1\n"}

    def test_another_manager_s_application_asks_no_lock_of_a_library(self) -> None:
        gem = {"a.gemspec": "Gem::Specification.new { |s| s.name = 'a' }\n"}
        binary = {"Cargo.toml": "[package]\nname = 'a'\nversion = '0.1.0'\n", "src/main.rs": "fn main() {}\n"}
        result = _run(dependency_management, self.GEMFILE, gem, binary)
        self.assertEqual(_status(result, "Ruby"), Status.PASS)

    def test_another_manager_s_library_excuses_no_application(self) -> None:
        library = {"composer.json": '{"require": {"a/b": "^1"}}', "src/a.php": "<?php\n"}
        result = _run(dependency_management, self.GEMFILE, library)
        self.assertEqual(_status(result, "Ruby"), Status.WARN)


class OwnedTests(unittest.TestCase):
    """What `_Unit.owns` leaves out of a unit's manifests, sites or none."""

    PYTHON: ClassVar = {
        "pyproject.toml": "[project]\nname = 'a'\nversion = '1'\ndependencies = ['requests']\n",
        "src/a/__init__.py": "X = 1\n",
    }
    OWN = "dependencies are declared in pyproject.toml (Python packages) but not locked"

    def test_an_example_s_manifest_and_a_vendored_one_are_not_the_unit_s(self) -> None:
        for folder in ("examples/demo", "third_party/lib"):
            apart = {f"{folder}/requirements.txt": "flask\n", f"{folder}/app.py": "import flask\n"}
            found = _place(_run(dependency_management, self.PYTHON, apart), "Python")
            self.assertEqual(found, (Status.WARN, self.OWN), folder)

    def test_a_vendored_manifest_is_not_the_unit_s_where_one_is_read(self) -> None:
        """Vendored manifests are not read today; one given as a fact is still left out."""
        paths = ("requirements.txt", "vendor/lib/requirements.txt")
        manifests = [Declared(origin=Origin(path=path), manager="Python packages") for path in paths]
        answer = dependency_answer("Python", Facts(manifests), known_package_managers())
        self.assertEqual(answer.declared, (("Python packages", "requirements.txt"),))
