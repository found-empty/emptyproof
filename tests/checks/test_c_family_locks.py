"""Upstream #986: Conan's lockfile and vcpkg's baseline lock what their manifests declare, as other managers' do."""

from __future__ import annotations

import unittest

from emptyproof.checks.dependency_management import dependency_management
from emptyproof.core import Result, Status, itemized
from emptyproof.facts import Origin, PartlyRead
from emptyproof.facts.dependencies import Fetched, Locked, key_lock_reader, known_package_managers
from tests.support import project_facts, run_in_layout

CONAN_HINT, VCPKG_HINT = (
    next(manager.lock_hint for manager in known_package_managers() if manager.name == name)
    for name in ("Conan", "vcpkg")
)
REVISION_HINT = "lock them, or pin each to its recipe revision (name/version#revision)"
ZLIB = "[requires]\nzlib/1.3.1\n"


class _Layout(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_in_layout(self, "CMake C++", dependency_management, files)


class ConanTests(_Layout):
    def test_conan_lock_locks_a_recipe(self) -> None:
        for recipe in ("conanfile.txt", "conanfile.py"):
            with self.subTest(recipe=recipe):
                result = self._run({recipe: "", "conan.lock": "{}"})
                # A Python recipe makes the project one of two languages, so its lines name C++.
                self.assertEqual(
                    (result.status, result.message.removeprefix("C++: ")),
                    (Status.PASS, f"dependencies are declared in {recipe} (Conan) and locked in conan.lock"),
                )

    def test_a_recipe_without_conan_lock_is_declared_but_not_locked(self) -> None:
        result = self._run({"conanfile.txt": ""})
        self.assertEqual(
            (result.status, result.message, list(result.details)),
            (Status.WARN, "dependencies are declared in conanfile.txt (Conan) but not locked", [CONAN_HINT]),
        )
        self.assertIn("conan.lock", CONAN_HINT)

    def test_a_reference_without_a_revision_is_a_version_on_the_pin_scale(self) -> None:
        recipe = (
            "stray/1.0\n[requires]\nzlib/1.3.1\nfmt/10.2.1#f2b1c0a4e5f9d3c7\n\n"
            "[generators]\nCMakeDeps\n[tool_requires]  \n  cmake/[>=3.25]\n# a/1.0\n"
        )
        result = self._run({"conanfile.txt": recipe})
        self.assertEqual(result.status, Status.WARN)
        self.assertEqual(result.lines, itemized([("core-only",), (), ("core-only",), ("core-only",)]))
        self.assertEqual(
            result.message,
            "dependencies are declared in conanfile.txt (Conan) but not locked; of the 3 fetched, 2 are loosely pinned",
        )
        self.assertEqual(
            list(result.details),
            [
                "conanfile.txt: zlib/1.3.1 is a version, not a recipe revision",
                "conanfile.txt: cmake/[>=3.25] is a version, not a recipe revision",
                CONAN_HINT,
                REVISION_HINT,
            ],
        )

    def test_conan_lock_settles_every_reference(self) -> None:
        result = self._run({"conanfile.txt": ZLIB, "conan.lock": "{}"})
        self.assertEqual((result.status, result.lines), (Status.PASS, itemized([(), ()])))

    def test_a_python_recipe_s_references_are_read(self) -> None:
        recipe = (
            "from conan import ConanFile\n\n\n"
            "class App(ConanFile):\n"
            '    name = "app"\n'
            '    requires = "zlib/1.3.1", "fmt/10.2.1#f2b1c0a4e5f9d3c7", 5\n'
            '    tool_requires = ["cmake/3.28.1"]\n\n'
            "    def requirements(self):\n"
            '        self.output.info("resolving")\n'
            '        self.requires("boost/1.84.0")\n'
            "        self.requires(self.pinned)\n\n"
            "    def build_requirements(self):\n"
            '        self.test_requires("catch2/3.5.2")\n'
            '        self.tool_requires("ninja/1.11.1")\n'
        )
        result = self._run({"conanfile.py": recipe})
        references = ("zlib/1.3.1", "cmake/3.28.1", "boost/1.84.0", "catch2/3.5.2", "ninja/1.11.1")
        self.assertEqual(
            [detail.removeprefix("C++: ") for detail in result.details],
            [
                *(f"conanfile.py: {reference} is a version, not a recipe revision" for reference in references),
                CONAN_HINT,
                REVISION_HINT,
            ],
        )
        self.assertEqual(result.lines, itemized([("core-only",)] * 6 + [()]))

    def test_a_python_recipe_that_does_not_parse_is_still_a_recipe(self) -> None:
        """A recipe for Conan 1 may be Python 2: what it requires is not read, and that is a note."""
        files = {"conanfile.py": "class App:\n    def build(self):\n        print 'x'\n"}
        self.assertEqual(self._run(files).status, Status.WARN)
        self.assertEqual(self._run({**files, "conan.lock": "{}"}).status, Status.PASS)
        partly = [each for each in project_facts(files).of(PartlyRead) if each.origin.path == "conanfile.py"]
        self.assertEqual(
            [(str(each.origin), each.subject, each.reason[:29]) for each in partly],
            [("conanfile.py:3", "the Conan recipe conanfile.py", "its requirements are not read")],
        )

    def test_conan_1_s_other_ways_to_require_are_read(self) -> None:
        recipe = (
            "class App(ConanFile):\n"
            '    requires = (("zlib/1.2.11@conan/stable", "private"), "fmt/8.0@a/b", ((), 1), (2,))\n\n'
            "    def requirements(self):\n"
            '        self.requires.add("boost/1.70.0")\n'
            '        self.options.add("x/1.0")\n'
            '        add("y/1.0")\n'
            '        requires("w/1.0")\n'
            '        wanted.add("v/1.0")\n'
            '        self.tool.requires("u/1.0")\n'
        )
        fetched = [each.shown for each in project_facts({"conanfile.py": recipe}).of(Fetched)]
        self.assertEqual(fetched, ["zlib/1.2.11@conan/stable", "fmt/8.0@a/b", "boost/1.70.0", "u/1.0"])

    def test_a_text_recipe_s_sections_are_read_as_conan_reads_them(self) -> None:
        """A header may be indented or followed by a comment, and the file may start with a byte order mark."""
        for recipe in (
            "\ufeff[requires]\nzlib/1.3.1\n  [generators]\nCMakeDeps\n",
            "[requires] # what it needs\nzlib/1.3.1\n\t[options]\nzlib/*:shared=True\n",
            "[ requires ]\nx/1.0\n[requires]\n# a/1.0\n  zlib/1.3.1  \n[imports]\nbin, *.dll -> ./bin\n",
        ):
            with self.subTest(recipe=recipe):
                fetched = [each.shown for each in project_facts({"conanfile.txt": recipe}).of(Fetched)]
                self.assertEqual(fetched, ["zlib/1.3.1"])

    def test_a_lock_in_a_folder_below_locks_nothing_above_it(self) -> None:
        """Conan takes conan.lock from the recipe's folder, and a baseline is of its own manifest."""
        self.assertEqual(self._run({"conanfile.txt": ZLIB, "locks/conan.lock": "{}"}).status, Status.WARN)
        baseline = '{"builtin-baseline": "0a1b", "dependencies": ["fmt"]}'
        nested = {"vcpkg.json": '{"dependencies": ["fmt"]}', "tools/vcpkg.json": baseline}
        self.assertEqual(self._run(nested).status, Status.WARN)


class VcpkgTests(_Layout):
    MANIFEST = '{"dependencies": ["fmt"]%s}'

    def test_a_baseline_locks_the_manifest(self) -> None:
        baseline = '"baseline": "8fbf6d2b1c0a4e5f9d3c7b6a2e1f0d9c8b7a6f5e"'
        registry = f'{{"default-registry": {{"kind": "git", {baseline}}}}}'
        for files, where in (
            ({"vcpkg.json": self.MANIFEST % f', "builtin-{baseline[1:]}'}, "vcpkg.json"),
            ({"vcpkg.json": self.MANIFEST % f', "vcpkg-configuration": {registry}'}, "vcpkg.json"),
            ({"vcpkg.json": self.MANIFEST % "", "vcpkg-configuration.json": registry}, "vcpkg-configuration.json"),
        ):
            with self.subTest(files=files):
                result = self._run(files)
                self.assertEqual(
                    (result.status, result.message),
                    (Status.PASS, f"dependencies are declared in vcpkg.json (vcpkg) and locked in {where}"),
                )

    def test_a_manifest_without_a_baseline_is_declared_but_not_locked(self) -> None:
        for files in (
            {"vcpkg.json": self.MANIFEST % ""},
            {"vcpkg.json": self.MANIFEST % ', "builtin-baseline": ""'},
            {"vcpkg.json": self.MANIFEST % "", "vcpkg-configuration.json": '{"default-registry": null}'},
            {"vcpkg.json": self.MANIFEST % "", "vcpkg-configuration.json": "["},
        ):
            with self.subTest(files=files):
                result = self._run(files)
                self.assertEqual(
                    (result.status, result.message, list(result.details)),
                    (Status.WARN, "dependencies are declared in vcpkg.json (vcpkg) but not locked", [VCPKG_HINT]),
                )
        self.assertIn("builtin-baseline", VCPKG_HINT)


class KeyLockReaderTests(unittest.TestCase):
    """`key_lock_reader` builds its readers when a module loads, so no other test meets it while a test runs."""

    def test_a_file_locks_where_one_of_its_keys_is_set(self) -> None:
        reader = key_lock_reader(manager="m", keys={"a.json": [["x"], ["y", "z"]], "b.json": [["w"]]})
        self.assertEqual((reader.name, reader.files), ("m lock settings", ("a.json", "b.json")))
        for path, text, locks in (
            ("a.json", '{"x": "1"}', True),
            ("sub/a.json", '{"y": {"z": "1"}}', True),
            ("a.json", '{"x": "", "y": {"z": null}, "w": "1"}', False),
            ("b.json", '{"w": "1"}', True),
            ("b.json", '{"x": "1"}', False),
            ("a.json", "{", False),
            ("a.json", "[1]", False),
        ):
            with self.subTest(path=path, text=text):
                expected = [Locked(origin=Origin(path=path), manager="m")] if locks else []
                self.assertEqual(list(reader.read(path, text)), expected)
