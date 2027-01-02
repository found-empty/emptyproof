"""The warnings-as-errors view (upstream #992): for each compiler, whether CI's builds fail on warnings."""

from __future__ import annotations

import unittest
from dataclasses import asdict, replace
from unittest import mock

from emptyproof import api
from emptyproof.core import ExtractionError
from emptyproof.facts import Facts
from emptyproof.facts.practices import ci_jobs_meeting
from emptyproof.questions.practices import error_answers
from emptyproof.silences import Unread
from emptyproof.warnings_as_errors import CompilerErrors, _of, _Read
from tests.support import GITHUB_WORKFLOW, project_facts, temp_project
from tests.test_output_schemas import schema_errors
from tests.test_warning_settings import CMAKE, SOURCES

# A job for each compiler: warnings are errors in both, but for one that is deprecated.
EACH = "".join(
    f"  {name}:\n    runs-on: ubuntu-latest\n    steps:\n      - run: {name} -Werror -Wno-error=deprecated main.cpp\n"
    for name in ("clang++", "g++")
)
FILES = {"CMakeLists.txt": CMAKE, **SOURCES, GITHUB_WORKFLOW: f"on: push\njobs:\n{EACH}"}
JOB = "on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n"
PLAIN = {"CMakeLists.txt": CMAKE, **SOURCES, GITHUB_WORKFLOW: f"{JOB}      - run: cmake -B b && cmake --build b\n"}
MATRIX = (
    "on: push\njobs:\n  build:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n"
    "        os: [ubuntu-latest, windows-latest]\n    steps:\n      - run: cmake -B b && cmake --build b\n"
)
MSVC_ONLY = (
    "cmake_minimum_required(VERSION 3.20)\nproject(p CXX)\nif(MSVC)\n  add_compile_options(/WX /wd4996)\n"
    "else()\n  add_compile_options(-Wno-error=deprecated-declarations)\nendif()\nadd_executable(app main.cpp)\n"
)


def _view(files: dict[str, str]) -> api.WarningsAsErrors:
    with temp_project(files) as root:
        return api.warnings_as_errors(api.analyse(root, scored=False))


def _compiled(files: dict[str, str]) -> tuple[CompilerErrors, ...]:
    """The answers for the compiled languages: CMake's own (`cmake -Werror=dev`) is apart."""
    return tuple(each for each in _view(files).compilers if each.language != "CMake")


class CompilerTests(unittest.TestCase):
    def test_each_compiler_ci_builds_with_says_whether_warnings_fail_its_builds_and_what_makes_them(self) -> None:
        self.assertEqual(
            _compiled(FILES),
            tuple(
                CompilerErrors(
                    language="C++",
                    unit=".",
                    compiler=compiler,
                    enforced="yes",
                    by=(("-Werror", (f"CI ({GITHUB_WORKFLOW})",)),),
                    missing=(),
                    exempt=("deprecated",),
                    switched_off=(),
                    unread=(),
                )
                for compiler in ("clang", "gcc")
            ),
        )

    def test_one_compiler_may_fail_on_warnings_where_another_does_not(self) -> None:
        found = _compiled({"CMakeLists.txt": MSVC_ONLY, **SOURCES, GITHUB_WORKFLOW: MATRIX})
        self.assertEqual(
            [(each.compiler, each.enforced, each.by, each.missing, each.exempt) for each in found],
            [
                ("gcc", "no", (), ("-Werror",), ("deprecated-declarations",)),
                ("msvc", "yes", (("/WX", ("CMakeLists.txt",)),), (), ()),
            ],
        )

    def test_a_flag_behind_a_switch_no_ci_build_sets_is_said(self) -> None:
        [gcc] = _compiled(PLAIN)
        self.assertEqual((gcc.enforced, gcc.by, gcc.missing), ("no", (), ("-Werror",)))
        self.assertEqual(gcc.switched_off, ("-Werror in CMakeLists.txt, with -DSTRICT=ON",))

    def test_with_something_not_read_no_is_not_known(self) -> None:
        files = {**PLAIN, GITHUB_WORKFLOW: PLAIN[GITHUB_WORKFLOW] + "      - run: $BUILD\n"}
        found = _view(files)
        [gcc] = (each for each in found.compilers if each.language == "C++")
        self.assertEqual(gcc.enforced, "unknown")
        [note] = gcc.unread
        self.assertTrue(note.startswith("the command '$BUILD': its program is the variable $BUILD"), note)
        self.assertEqual([(each.path, each.hides) for each in found.incomplete], [(GITHUB_WORKFLOW, "commands")])
        self.assertIsInstance(found.incomplete[0], Unread)

    def test_a_language_with_no_compilers_to_tell_apart_has_one_answer(self) -> None:
        python = {"pyproject.toml": '[project]\nname = "p"\nversion = "1"\n', "p.py": "X = 1\n"}
        workflow = f"{JOB}      - run: python -W error -m pytest\n"
        [found] = _view({**python, "test_p.py": "def test_p():\n    pass\n", GITHUB_WORKFLOW: workflow}).compilers
        self.assertEqual((found.language, found.compiler, found.enforced), ("Python", None, "yes"))
        self.assertEqual(found.by, (("all warnings as errors", (f"CI ({GITHUB_WORKFLOW})",)),))

    def test_only_the_project_s_languages_the_question_is_asked_of_are_listed(self) -> None:
        self.assertEqual({each.language for each in _view(FILES).compilers}, {"C++", "CMake"})
        self.assertEqual(_view({"README.md": "# p\n", "data.json": "{}\n"}).compilers, ())


STEPS = "    steps:\n      - run: "
TWO_JOBS = (
    f"on: push\njobs:\n  lin:\n    runs-on: ubuntu-latest\n{STEPS}cmake -B b -DCMAKE_CXX_FLAGS=-Werror\n"
    f"  mac:\n    runs-on: macos-latest\n{STEPS}cmake -B b\n"
)
PROJECT = "cmake_minimum_required(VERSION 3.20)\nproject(p CXX)\n"
PLAIN_CMAKE = f"{PROJECT}add_executable(app main.cpp)\n"


def _not_seen(flag: str, compiler: str) -> str:
    return (
        f"{flag} is found in CI, not in a job that builds with {compiler} alone: "
        "whether its builds have it is not known"
    )


def _behind(flag: str, compiler: str) -> str:
    return (
        f"{flag} is behind a build switch or preset, not seen on in a job that builds with {compiler} alone: "
        "whether its builds have it is not known"
    )


def _turned_off(line: int) -> str:
    return (
        f"CI turns the build's warnings-as-errors setting off ({GITHUB_WORKFLOW}:{line}): "
        "a flag that setting adds is not passed there"
    )


SWITCHED = f'{PLAIN_CMAKE}option(WERROR "w" %s)\nif(WERROR)\n  target_compile_options(app PRIVATE -Werror)\nendif()\n'


def _jobs(**steps: str) -> str:
    """A workflow with a job for each name, running its one step on Linux."""
    return "on: push\njobs:\n" + "".join(
        f"  {name}:\n    runs-on: ubuntu-latest\n{STEPS}{step}\n" for name, step in steps.items()
    )


def _compilers(files: dict[str, str]) -> dict[tuple[str, str | None], CompilerErrors]:
    return {(each.language, each.compiler): each for each in _compiled(files)}


class PerCompilerTests(unittest.TestCase):
    """Review of #992: the question credits a flag of one CI job to every compiler; the view does not."""

    def test_a_flag_only_on_another_compiler_s_jobs_leaves_this_one_not_known(self) -> None:
        found = _compilers({"CMakeLists.txt": PLAIN_CMAKE, **SOURCES, GITHUB_WORKFLOW: TWO_JOBS})
        gcc, apple = found["C++", "gcc"], found["C++", "appleclang"]
        self.assertEqual((gcc.enforced, gcc.unread), ("yes", ()))
        self.assertEqual(apple.by, gcc.by)
        self.assertEqual((apple.enforced, apple.unread), ("unknown", (_not_seen("-Werror", "appleclang"),)))

    def test_a_flag_a_build_file_has_behind_a_switch_that_is_off_is_not_this_compiler_s(self) -> None:
        behind = 'if(STRICT AND CMAKE_CXX_COMPILER_ID STREQUAL "AppleClang")\n'
        cmake = f'{PLAIN_CMAKE}option(STRICT "s" OFF)\n{behind}  target_compile_options(app PRIVATE -Werror)\nendif()\n'
        found = _compilers({"CMakeLists.txt": cmake, **SOURCES, GITHUB_WORKFLOW: TWO_JOBS})
        self.assertEqual((found["C++", "gcc"].enforced, found["C++", "appleclang"].enforced), ("yes", "unknown"))

    def test_the_other_compilers_are_those_of_ci_s_jobs_not_of_a_build_file(self) -> None:
        clang = f"  clang:\n    runs-on: ubuntu-latest\n{STEPS}cmake -B b -DCMAKE_CXX_COMPILER=clang++"
        workflow = f"{TWO_JOBS}{clang} -DCMAKE_CXX_FLAGS=-Werror\n"
        cmake = f"{PLAIN_CMAKE}if(MSVC)\n  target_compile_options(app PRIVATE -Werror)\nendif()\n"
        found = _compilers({"CMakeLists.txt": cmake, **SOURCES, GITHUB_WORKFLOW: workflow})
        self.assertEqual(found["C++", "appleclang"].unread, (_not_seen("-Werror", "appleclang"),))
        self.assertEqual({found["C++", name].enforced for name in ("clang", "gcc")}, {"yes"})

    def test_a_setting_that_stands_for_the_flag_in_one_compiler_s_job_is_that_compiler_s(self) -> None:
        workflow = _jobs(
            gcc="cmake -B b -DCMAKE_COMPILE_WARNING_AS_ERROR=ON", clang="cmake -B b -DCMAKE_CXX_COMPILER=clang++"
        )
        found = _compilers({"CMakeLists.txt": PLAIN_CMAKE, **SOURCES, GITHUB_WORKFLOW: workflow})
        self.assertEqual((found["C++", "gcc"].enforced, found["C++", "gcc"].unread), ("yes", ()))
        clang = found["C++", "clang"]
        self.assertEqual((clang.enforced, clang.unread), ("unknown", (_not_seen("-Werror", "clang"),)))

    def test_a_flag_found_in_ci_where_no_job_is_seen_to_have_it_is_not_known_for_any_of_several(self) -> None:
        workflow = _jobs(gcc="make EXTRA=-Werror", clang="make CC=clang")
        found = _compilers({"Makefile": "all:\n\tcc main.c\n", "main.c": "\n", GITHUB_WORKFLOW: workflow})
        # As the question reads CI: the word is on the gcc job's command line.
        self.assertEqual(
            {compiler: (each.enforced, each.unread) for (_, compiler), each in found.items()},
            {"gcc": ("yes", ()), "clang": ("unknown", (_not_seen("-Werror", "clang"),))},
        )

    def test_a_flag_behind_a_switch_is_the_compiler_s_whose_job_turns_it_on(self) -> None:
        workflow = _jobs(
            gcc="cmake -B b -DCMAKE_CXX_COMPILER=g++ -DWERROR=ON", clang="cmake -B b -DCMAKE_CXX_COMPILER=clang++"
        )
        found = _compilers({"CMakeLists.txt": SWITCHED % "OFF", **SOURCES, GITHUB_WORKFLOW: workflow})
        self.assertEqual(
            {compiler: (each.enforced, each.unread) for (_, compiler), each in found.items() if compiler},
            {"gcc": ("yes", ()), "clang": ("unknown", (_behind("-Werror", "clang"),))},
        )

    def test_a_flag_behind_a_switch_and_in_another_compiler_s_job_is_said_to_be_behind_the_switch(self) -> None:
        workflow = _jobs(
            gcc="cmake -B b -DCMAKE_CXX_COMPILER=g++ -DWERROR=ON -DCMAKE_CXX_FLAGS=-Werror",
            clang="cmake -B b -DCMAKE_CXX_COMPILER=clang++",
        )
        found = _compilers({"CMakeLists.txt": SWITCHED % "OFF", **SOURCES, GITHUB_WORKFLOW: workflow})
        self.assertEqual(found["C++", "clang"].unread, (_behind("-Werror", "clang"),))

    def test_a_flag_a_build_file_sets_plainly_holds_where_no_job_builds_with_one_compiler_alone(self) -> None:
        cmake = f"{PROJECT}add_compile_options(-Werror)\nadd_executable(app main.cpp)\n"
        workflow = _jobs(both="cmake -B a -DCMAKE_CXX_COMPILER=g++ && cmake -B b -DCMAKE_CXX_COMPILER=clang++")
        found = _compilers({"CMakeLists.txt": cmake, **SOURCES, GITHUB_WORKFLOW: workflow})
        self.assertEqual(
            {compiler: (each.enforced, each.unread) for (_, compiler), each in found.items() if compiler},
            {"gcc": ("yes", ()), "clang": ("yes", ())},
        )

    def test_a_word_of_another_program_turns_no_setting_off(self) -> None:
        cmake = f"{PLAIN_CMAKE}set(CMAKE_COMPILE_WARNING_AS_ERROR ON)\n"
        workflow = _jobs(gcc="cmake -B b && echo -DCMAKE_COMPILE_WARNING_AS_ERROR=OFF")
        found = _compilers({"CMakeLists.txt": cmake, **SOURCES, GITHUB_WORKFLOW: workflow})
        self.assertEqual((found["C++", "gcc"].enforced, found["C++", "gcc"].unread), ("yes", ()))

    def _switched(self, cmake: str, files: dict[str, str] | None = None, **steps: str) -> dict[str | None, str]:
        found = _compilers({"CMakeLists.txt": cmake, **SOURCES, **(files or {}), GITHUB_WORKFLOW: _jobs(**steps)})
        return {compiler: each.enforced for (language, compiler), each in found.items() if language == "C++"}

    def test_a_flag_behind_a_switch_that_must_be_off_is_the_compiler_s_whose_job_turns_it_off(self) -> None:
        cmake = (
            f'{PLAIN_CMAKE}option(LAX "l" OFF)\nif(NOT LAX)\n  target_compile_options(app PRIVATE -Werror)\nendif()\n'
        )
        found = self._switched(
            cmake,
            gcc="cmake -B b -DCMAKE_CXX_COMPILER=g++ -DLAX=OFF",
            clang="cmake -B b -DCMAKE_CXX_COMPILER=clang++ -DLAX=ON",
        )
        self.assertEqual(found, {"gcc": "yes", "clang": "unknown"})

    def test_a_default_that_depends_on_another_switch_is_not_seen_to_hold(self) -> None:
        options = (
            'option(MAINT "m" OFF)\nif(MAINT)\n  option(WERROR "w" OFF)\nelse()\n  option(WERROR "w" ON)\nendif()\n'
        )
        cmake = f"{PLAIN_CMAKE}{options}if(WERROR)\n  target_compile_options(app PRIVATE -Werror)\nendif()\n"
        found = self._switched(
            cmake,
            gcc="cmake -B b -DCMAKE_CXX_COMPILER=g++ -DMAINT=OFF",
            clang="cmake -B b -DCMAKE_CXX_COMPILER=clang++ -DMAINT=ON",
        )
        self.assertEqual(found, {"gcc": "unknown", "clang": "unknown"})

    def test_a_default_given_behind_a_switch_is_not_seen_to_hold(self) -> None:
        options = 'option(MAINT "m" OFF)\nif(NOT MAINT)\n  option(WERROR "w" ON)\nendif()\n'
        cmake = f"{PLAIN_CMAKE}{options}if(WERROR)\n  target_compile_options(app PRIVATE -Werror)\nendif()\n"
        found = self._switched(
            cmake, gcc="cmake -B b -DCMAKE_CXX_COMPILER=g++", clang="cmake -B b -DCMAKE_CXX_COMPILER=clang++"
        )
        self.assertEqual(found, {"gcc": "unknown", "clang": "unknown"})

    def test_a_default_given_for_some_builds_only_is_not_seen_to_hold(self) -> None:
        behind = "if(WERROR)\n  target_compile_options(app PRIVATE -Werror)\nendif()\n"
        for options in (
            'if(WIN32)\n  option(WERROR "w" ON)\nendif()\n',
            'include(CMakeDependentOption)\noption(MAINT "m" OFF)\ncmake_dependent_option(WERROR "w" ON "MAINT" OFF)\n',
        ):
            found = self._switched(
                f"{PLAIN_CMAKE}{options}{behind}",
                gcc="cmake -B b -DCMAKE_CXX_COMPILER=g++",
                clang="cmake -B b -DCMAKE_CXX_COMPILER=clang++ -DWERROR=ON",
            )
            self.assertEqual(found, {"gcc": "unknown", "clang": "yes"}, options)

    def test_a_variable_with_no_plain_default_is_not_seen_to_hold(self) -> None:
        cmake = f'{PLAIN_CMAKE}option(LAX "l" ${{HOW}})\nif(NOT LAX)\n  add_compile_options(-Werror)\nendif()\n'
        cmake = cmake.replace("add_executable(app main.cpp)\n", "") + "add_executable(app main.cpp)\n"
        found = self._switched(
            cmake, gcc="cmake -B b -DCMAKE_CXX_COMPILER=g++", clang="cmake -B b -DCMAKE_CXX_COMPILER=clang++"
        )
        self.assertEqual(found, {"gcc": "unknown", "clang": "unknown"})

    def test_a_flag_behind_a_switch_is_read_as_this_compiler_s_flag(self) -> None:
        flags = "  if(MSVC)\n    add_compile_options(/WX)\n  else()\n    add_compile_options(-Werror)\n  endif()\n"
        cmake = f'{PROJECT}option(WERROR "w" OFF)\nif(WERROR)\n{flags}endif()\nadd_executable(app main.cpp)\n'
        windows = f"  win:\n    runs-on: windows-latest\n{STEPS}cmake -B b\n"
        workflow = _jobs(gcc="cmake -B b -DCMAKE_CXX_COMPILER=g++ -DWERROR=ON") + windows
        found = _compilers({"CMakeLists.txt": cmake, **SOURCES, GITHUB_WORKFLOW: workflow})
        self.assertEqual(
            {compiler: each.enforced for (language, compiler), each in found.items() if language == "C++"},
            {"gcc": "yes", "msvc": "unknown"},
        )

    def test_a_default_a_preset_may_change_is_not_seen_to_hold(self) -> None:
        preset = '{"name": "ci", "binaryDir": "b", "cacheVariables": {"WERROR": "OFF"}}'
        presets = f'{{"version": 3, "configurePresets": [{preset}]}}'
        found = self._switched(
            SWITCHED % "ON",
            {"CMakePresets.json": presets},
            gcc="cmake --preset ci",
            clang="cmake -B b -DCMAKE_CXX_COMPILER=clang++ -DWERROR=ON",
        )
        self.assertEqual(found, {"gcc": "unknown", "clang": "yes"})

    def test_a_flag_behind_a_switch_that_is_on_by_default_is_each_compiler_s_whose_job_leaves_it(self) -> None:
        workflow = _jobs(
            gcc="cmake -B b -DCMAKE_CXX_COMPILER=g++",
            clang="cmake -B b -DCMAKE_CXX_COMPILER=clang++ -DWERROR=OFF",
            intel="cmake -B b -DCMAKE_CXX_COMPILER=icpx -DWERROR=ON",
        )
        found = _compilers({"CMakeLists.txt": SWITCHED % "ON", **SOURCES, GITHUB_WORKFLOW: workflow})
        self.assertEqual(
            {compiler: each.enforced for (_, compiler), each in found.items() if compiler},
            {"gcc": "yes", "clang": "unknown", "intel": "yes"},
        )

    def test_a_flag_of_one_compiler_s_preset_is_not_known_for_any(self) -> None:
        def preset(name: str, compiler: str, flags: str) -> str:
            variables = f'{{"CMAKE_CXX_COMPILER": "{compiler}", "CMAKE_CXX_FLAGS": "{flags}"}}'
            return f'{{"name": "{name}", "binaryDir": "b", "cacheVariables": {variables}}}'

        both = f"{preset('gcc', 'g++', '-Werror')}, {preset('clang', 'clang++', '-Wall')}"
        presets = f'{{"version": 3, "configurePresets": [{both}]}}'
        workflow = _jobs(gcc="cmake --preset gcc", clang="cmake --preset clang")
        files = {"CMakeLists.txt": PLAIN_CMAKE, "CMakePresets.json": presets, **SOURCES, GITHUB_WORKFLOW: workflow}
        found = _compilers(files)
        self.assertEqual(
            {compiler: (each.enforced, each.unread[-1:]) for (_, compiler), each in found.items() if compiler},
            {name: ("unknown", (_behind("-Werror", name),)) for name in ("clang", "gcc")},
        )

    def test_a_fortran_job_s_compilers_are_its_fortran_ones(self) -> None:
        cmake = "cmake_minimum_required(VERSION 3.20)\nproject(p LANGUAGES Fortran)\nadd_executable(app main.f90)\n"
        job = "  %s:\n    runs-on: ubuntu-latest\n    env:\n      FC: %s\n    steps:\n      - run: cmake -B b %s\n"
        workflow = (
            "on: push\njobs:\n"
            + job % ("gnu", "gfortran-13", "")
            + job % ("flang", "flang-new-18", "-DCMAKE_Fortran_FLAGS=-Werror")
        )
        found = _compilers({"CMakeLists.txt": cmake, "main.f90": "program p\nend program\n", GITHUB_WORKFLOW: workflow})
        self.assertEqual(
            {
                compiler: (each.enforced, each.unread)
                for (language, compiler), each in found.items()
                if language == "Fortran"
            },
            {"flang": ("yes", ()), "gcc": ("unknown", (_not_seen("-Werror", "gcc"),))},
        )

    def test_a_build_setting_ci_turns_off_in_this_compiler_s_job_leaves_it_not_known(self) -> None:
        cmake = f"{PLAIN_CMAKE}set(CMAKE_COMPILE_WARNING_AS_ERROR ON)\n"
        for off in ("-DCMAKE_COMPILE_WARNING_AS_ERROR=OFF", "--compile-no-warning-as-error"):
            workflow = _jobs(gcc="cmake -B b", clang=f"cmake -B b -DCMAKE_CXX_COMPILER=clang++ {off}")
            found = _compilers({"CMakeLists.txt": cmake, **SOURCES, GITHUB_WORKFLOW: workflow})
            self.assertEqual(
                {compiler: (each.enforced, each.unread) for (_, compiler), each in found.items() if compiler},
                {"gcc": ("yes", ()), "clang": ("unknown", (_turned_off(10),))},
                off,
            )

    def test_a_linter_s_flag_in_this_compiler_s_job_is_not_the_compiler_s(self) -> None:
        workflow = _jobs(
            gcc="clang-tidy --extra-arg=-Werror main.cpp && g++ main.cpp", clang="clang++ -Werror main.cpp"
        )
        found = _compilers({**SOURCES, GITHUB_WORKFLOW: workflow})
        self.assertEqual(
            {compiler: each.enforced for (_, compiler), each in found.items()}, {"gcc": "unknown", "clang": "yes"}
        )

    def test_a_setting_the_question_reads_in_each_compiler_s_job_holds_for_each(self) -> None:
        meson = "project('p', 'cpp')\nexecutable('app', 'main.cpp')\n"
        workflow = _jobs(gcc="meson setup b --werror", clang="CXX=clang++ meson setup b --werror")
        found = _compilers({"meson.build": meson, **SOURCES, GITHUB_WORKFLOW: workflow})
        self.assertEqual(
            {compiler: (each.enforced, each.unread) for (_, compiler), each in found.items() if compiler},
            {"gcc": ("yes", ()), "clang": ("yes", ())},
        )

    def test_msvc_s_flag_with_a_dash_is_msvc_s(self) -> None:
        windows = f"  win:\n    runs-on: windows-latest\n{STEPS}cl -WX main.cpp\n"
        workflow = _jobs(gcc="g++ -Werror main.cpp") + windows
        found = _compilers({**SOURCES, GITHUB_WORKFLOW: workflow})
        self.assertEqual(
            {compiler: (each.enforced, each.unread) for (_, compiler), each in found.items()},
            {"gcc": ("yes", ()), "msvc": ("yes", ())},
        )

    def test_a_flag_in_a_job_that_builds_with_several_compilers_is_not_known_for_any(self) -> None:
        steps = (
            "      - run: cmake -B a -DCMAKE_CXX_COMPILER=clang++\n        env:\n          CXXFLAGS: -Werror\n"
            "      - run: cmake -B b -DCMAKE_CXX_COMPILER=g++\n"
        )
        workflow = f"on: push\njobs:\n  both:\n    runs-on: ubuntu-latest\n    steps:\n{steps}"
        found = _compilers({"CMakeLists.txt": PLAIN_CMAKE, **SOURCES, GITHUB_WORKFLOW: workflow})
        self.assertEqual(
            {compiler: (each.enforced, each.unread) for (_, compiler), each in found.items()},
            {name: ("unknown", (_not_seen("-Werror", name),)) for name in ("clang", "gcc")},
        )

    def test_a_flag_found_in_ci_is_the_one_compiler_s_where_ci_builds_with_one(self) -> None:
        workflow = _jobs(gcc="make EXTRA=-Werror", other="make")
        found = _compilers({"Makefile": "all:\n\tcc main.c\n", "main.c": "\n", GITHUB_WORKFLOW: workflow})
        self.assertEqual(
            {key: (each.enforced, each.unread) for key, each in found.items()}, {("C", "gcc"): ("yes", ())}
        )

    def test_a_build_setting_ci_turns_off_leaves_it_not_known(self) -> None:
        meson = "project('p', 'cpp', default_options: ['werror=true'])\nexecutable('app', 'main.cpp')\n"
        workflow = _jobs(build="meson setup b -Dwerror=false")
        found = _compilers({"meson.build": meson, **SOURCES, GITHUB_WORKFLOW: workflow})
        gcc = found["C++", "gcc"]
        by = (("-Werror", ("meson.build",)),)
        self.assertEqual((gcc.by, gcc.enforced, gcc.unread), (by, "unknown", (_turned_off(6),)))

    def test_a_flag_the_build_files_set_too_holds_for_every_compiler(self) -> None:
        cmake = f"{PROJECT}add_compile_options(-Werror)\nadd_executable(app main.cpp)\n"
        found = _compilers({"CMakeLists.txt": cmake, **SOURCES, GITHUB_WORKFLOW: TWO_JOBS})
        self.assertEqual({each.enforced for each in found.values()}, {"yes"})
        self.assertEqual({each.unread for each in found.values()}, {()})

    def test_a_flag_that_undoes_it_leaves_it_not_known(self) -> None:
        workflow = f"{JOB}      - run: g++ -Werror -Wno-error main.cpp\n"
        [gcc] = _compiled({**SOURCES, GITHUB_WORKFLOW: workflow})
        note = f"-Wno-error is also set ({GITHUB_WORKFLOW}:6): which of them holds is not decided"
        self.assertEqual((gcc.enforced, gcc.unread), ("unknown", (note,)))
        self.assertEqual(gcc.by, (("-Werror", (f"CI ({GITHUB_WORKFLOW})",)),))

    def test_a_flag_that_undoes_nothing_found_is_not_said(self) -> None:
        workflow = f"{JOB}      - run: g++ -Wno-error main.cpp\n"
        [gcc] = _compiled({**SOURCES, GITHUB_WORKFLOW: workflow})
        self.assertEqual((gcc.enforced, gcc.unread), ("no", ()))

    def test_what_is_not_read_is_said_once_where_it_is_met_too(self) -> None:
        cmake = f"{PROJECT}add_compile_options(-Werror)\nadd_executable(app main.cpp)\nadd_subdirectory(sub)\n"
        files = {**PLAIN, "CMakeLists.txt": cmake, "sub/CMakeLists.txt": "add_library(x x.cpp\n", "sub/x.cpp": "\n"}
        [gcc] = _compiled(files)
        self.assertEqual(gcc.enforced, "yes")
        [note] = gcc.unread
        said = "the CMake file sub/CMakeLists.txt: the command's arguments are never closed (sub/CMakeLists.txt:1)"
        self.assertEqual(note, said)

    def test_the_jobs_with_a_flag_are_those_meeting_the_requirement_of_that_name(self) -> None:
        python = {"pyproject.toml": '[project]\nname = "p"\nversion = "1"\n', "p.py": "X = 1\n"}
        workflow = f"{JOB}      - run: python -W error -m pytest\n"
        facts = project_facts({**python, "test_p.py": "def test_p():\n    pass\n", GITHUB_WORKFLOW: workflow})
        answer = error_answers("Python", facts).units[0]
        found = {each.name: ci_jobs_meeting(each, facts) for each in answer.practice.requirements(facts, None)}
        job = frozenset({f"{GITHUB_WORKFLOW}:build"})
        self.assertEqual(found, {"all warnings as errors": job, "one category of warnings as errors": frozenset()})

    def test_unread_settings_that_may_undo_a_met_answer_are_said(self) -> None:
        cmake = f"{PROJECT}add_compile_options(-Werror)\nadd_executable(app main.cpp)\n"
        met = error_answers("C++", project_facts({**PLAIN, "CMakeLists.txt": cmake})).units[0]
        answer = replace(met, unknowns=("a",), unsettled=("b", "a"))
        found = _of(answer, answer.compiled[0], _Read(Facts(()), ()))
        self.assertEqual((found.enforced, found.unread), ("yes", ("a", "b")))


class ExemptTests(unittest.TestCase):
    def _exempt(self, cmake: str, **more: str) -> dict[tuple[str, str | None], tuple[str, ...]]:
        files = {"CMakeLists.txt": cmake, **SOURCES, **more}
        return {key: each.exempt for key, each in _compilers(files).items()}

    def test_a_setting_for_every_compiler_exempts_for_each_in_order_and_once(self) -> None:
        flags = " ".join(f"-Wno-error={name}" for name in ("d", "b", "a", "c", "b"))
        cmake = f"{PROJECT}add_compile_options({flags})\nadd_executable(app main.cpp)\n"
        self.assertEqual(self._exempt(cmake), {("C++", "gcc"): ("a", "b", "c", "d")})

    def test_a_setting_for_one_language_exempts_nothing_for_another(self) -> None:
        cmake = (
            'cmake_minimum_required(VERSION 3.20)\nproject(p C CXX)\nset(CMAKE_C_FLAGS "-Wno-error=x")\n'
            "add_executable(app main.cpp c.c)\n"
        )
        found = self._exempt(cmake, **{"c.c": "int c;\n"})
        self.assertEqual(found, {("C", "gcc"): ("x",), ("C++", "gcc"): ()})

    def test_a_language_with_no_compiler_to_tell_apart_has_no_exemptions(self) -> None:
        cmake = f"{PROJECT}add_compile_options(-Wno-error=x)\nadd_executable(app main.cpp)\n"
        files = {"CMakeLists.txt": cmake, **SOURCES, "p.py": "X = 1\n"}
        found = [(each.language, each.compiler, each.exempt) for each in _view(files).compilers]
        self.assertEqual(found, [("C++", "gcc", ("x",)), ("CMake", None, ()), ("Python", None, ())])


class ViewTests(unittest.TestCase):
    def test_a_build_file_format_the_question_is_asked_of_is_listed(self) -> None:
        workflow = f"{JOB}      - run: cmake -Werror=dev -B b\n"
        found = {(each.language, each.compiler): each for each in _view({**PLAIN, GITHUB_WORKFLOW: workflow}).compilers}
        self.assertEqual(sorted(language for language, _ in found), ["C++", "CMake"])
        self.assertEqual((found["CMake", None].enforced, found["C++", "gcc"].enforced), ("yes", "no"))

    def test_a_failed_extraction_has_no_answers(self) -> None:
        failed = ExtractionError("a CMake file", ValueError("unreadable"))
        patched = mock.patch("emptyproof.facts.structure.structure_facts", side_effect=failed)
        with temp_project(FILES) as root, patched:
            found = api.warnings_as_errors(api.analyse(root, scored=False))
        self.assertEqual((found.compilers, found.incomplete), ((), ()))

    def test_every_switch_a_flag_is_behind_is_named(self) -> None:
        cmake = (
            f'{PROJECT}option(A "a" OFF)\noption(B "b" OFF)\nif(A AND B)\n  add_compile_options(-Werror)\n'
            "endif()\nadd_executable(app main.cpp)\n"
        )
        [gcc] = _compiled({**PLAIN, "CMakeLists.txt": cmake})
        self.assertEqual(gcc.switched_off, ("-Werror in CMakeLists.txt, with -DA=ON -DB=ON",))

    def test_the_json_form_follows_its_schema(self) -> None:
        found = _view(FILES)
        document = found.as_dict()
        self.assertEqual(schema_errors(document, "warnings-as-errors"), [])
        self.assertEqual((found.version, document["format"], document["version"]), ("1", "warnings-as-errors", "1"))
        self.assertEqual(document["incomplete"], [])
        self.assertEqual(
            [each.as_dict() for each in found.compilers[:2]],
            [
                {
                    "language": "C++",
                    "unit": ".",
                    "compiler": compiler,
                    "enforced": "yes",
                    "by": [{"flag": "-Werror", "where": [f"CI ({GITHUB_WORKFLOW})"]}],
                    "missing": [],
                    "exempt": ["deprecated"],
                    "switched_off": [],
                    "unread": [],
                }
                for compiler in ("clang", "gcc")
            ],
        )
        self.assertEqual(document["warnings-as-errors"], [each.as_dict() for each in found.compilers])
        self.assertEqual([each.language for each in found.compilers], ["C++", "C++", "CMake"])

    def test_what_was_not_read_is_in_the_json_form(self) -> None:
        found = _view({**PLAIN, GITHUB_WORKFLOW: PLAIN[GITHUB_WORKFLOW] + "      - run: $BUILD\n"})
        document = found.as_dict()
        self.assertEqual(schema_errors(document, "warnings-as-errors"), [])
        self.assertEqual(len(found.incomplete), 1)
        self.assertEqual(document["incomplete"], [asdict(each) for each in found.incomplete])

    def test_where_ci_names_no_compiler_the_answer_is_gcc_s_as_the_check_judges(self) -> None:
        found = _view({"CMakeLists.txt": MSVC_ONLY, **SOURCES})
        self.assertEqual(schema_errors(found.as_dict(), "warnings-as-errors"), [])
        self.assertEqual(
            [(each.language, each.compiler, each.enforced) for each in found.compilers],
            [("C++", "gcc", "no"), ("CMake", None, "no")],
        )


if __name__ == "__main__":
    unittest.main()
