"""The warning settings view (upstream #991): each warning flag the build files and CI's command lines set."""

from __future__ import annotations

import unittest
from dataclasses import asdict

from emptyproof import api
from emptyproof.facts import Origin, Unknown
from emptyproof.facts.conditions import DIMENSIONS
from emptyproof.silences import Unread, line_of
from emptyproof.warning_settings import UNREACHED, UNRESOLVED, WarningSetting, _may_set_flags, is_warning_flag
from tests.support import GITHUB_WORKFLOW, github_job, temp_project
from tests.test_output_schemas import schema_errors

CMAKE = """\
cmake_minimum_required(VERSION 3.20)
project(p CXX)
option(STRICT "strict" OFF)
add_executable(app main.cpp)
add_library(lib lib.cpp)
if(MSVC)
  target_compile_options(app PRIVATE /W4 /WX)
else()
  target_compile_options(app PRIVATE -Wall -Wno-unused-parameter -O2)
endif()
if(STRICT)
  add_compile_options(-Werror)
endif()
if(CMAKE_CXX_COMPILER_ID STREQUAL "Clang" AND APPLE)
  target_compile_options(lib PRIVATE -Weverything ${EXTRA})
endif()
target_link_options(app PRIVATE -Wl,--as-needed -Wextra)
"""
SOURCES = {"main.cpp": "int main() { return 0; }\n", "lib.cpp": "int f() { return 0; }\n"}
BUILD = (
    "cmake -B b -DCMAKE_CXX_COMPILER=clang++ -DCMAKE_CXX_FLAGS='-Wall -Wshadow' -DSTRICT=ON",
    "g++ -Wall -Wall -Werror -Wno-error=deprecated -O2 main.cpp",
    "python3 -Werror -m pytest",
)
WORKFLOW = "on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n" + "".join(
    f"      - run: {line}\n" for line in BUILD
)
FILES = {"CMakeLists.txt": CMAKE, **SOURCES, GITHUB_WORKFLOW: WORKFLOW}
JOB = f"{GITHUB_WORKFLOW}:build"
# `if(NOT MSVC)`: every other compiler emptyproof tells apart, and `other` for the rest.
NOT_MSVC = tuple(sorted(set(DIMENSIONS["compilers"]) - {"msvc"}))


def _view(files: dict[str, str]) -> api.WarningSettings:
    with temp_project(files) as root:
        return api.warning_settings(api.analyse(root, scored=False))


def _build(setting: WarningSetting) -> tuple[object, ...]:
    return (setting.flag, setting.line, setting.target, setting.targets, setting.compilers, setting.requires)


class BuildFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.found = [each for each in _view(FILES).settings if each.source == "build-file"]

    def test_each_warning_flag_has_its_line_target_and_the_compilers_it_applies_to(self) -> None:
        self.assertIn("other", NOT_MSVC)
        self.assertEqual(
            [_build(each) for each in self.found if each.target == "app"],
            [
                ("/W4", 7, "app", ("app",), ("msvc",), ()),
                ("/WX", 7, "app", ("app",), ("msvc",), ()),
                ("-Wall", 9, "app", ("app",), NOT_MSVC, ()),
                ("-Wno-unused-parameter", 9, "app", ("app",), NOT_MSVC, ()),
            ],
        )

    def test_a_flag_behind_a_switch_names_it_and_one_for_every_target_has_no_target(self) -> None:
        [switched] = [each for each in self.found if each.requires]
        self.assertEqual(_build(switched), ("-Werror", 12, None, (), (), ("STRICT",)))

    def test_a_setting_is_whole(self) -> None:
        [everything] = [each for each in self.found if each.flag == "-Weverything"]
        self.assertEqual(
            everything,
            WarningSetting(
                flag="-Weverything",
                source="build-file",
                path="CMakeLists.txt",
                line=15,
                build_system="CMake",
                target="lib",
                targets=("lib",),
                job="",
                compilers=("clang", "emscripten"),
                platforms=("macos",),
                configurations=(),
                languages=(),
                requires=(),
                unread=(),
            ),
        )

    def test_an_option_that_is_not_resolved_is_listed_as_not_known(self) -> None:
        [unresolved] = [each for each in self.found if each.unread]
        self.assertEqual((unresolved.flag, unresolved.target, unresolved.unread), ("${EXTRA}", "lib", (UNRESOLVED,)))

    def test_other_options_and_the_linker_s_are_not_listed(self) -> None:
        self.assertEqual(
            sorted({each.flag for each in self.found}),
            ["${EXTRA}", "-Wall", "-Werror", "-Weverything", "-Wno-unused-parameter", "/W4", "/WX"],
        )

    def test_cmake_s_shell_form_holds_flags(self) -> None:
        cmake = "project(p CXX)\nadd_executable(app main.cpp)\n"
        cmake += 'target_compile_options(app PRIVATE -W "SHELL:-Wframe-larger-than=100 -O2 -Wextra")\n'
        found = _view({"CMakeLists.txt": cmake, **SOURCES}).settings
        self.assertEqual([each.flag for each in found], ["-W", "-Wframe-larger-than=100", "-Wextra"])

    def test_a_build_type_and_a_language_narrow_a_setting(self) -> None:
        cmake = (
            "cmake_minimum_required(VERSION 3.20)\nproject(p C CXX)\nadd_executable(app main.cpp)\n"
            'set(CMAKE_CXX_FLAGS_DEBUG "-Wshadow")\n'
        )
        found = _view({"CMakeLists.txt": cmake, **SOURCES}).settings
        self.assertEqual(
            [(each.flag, each.configurations, each.languages) for each in found], [("-Wshadow", ("debug",), ("C++",))]
        )

    def test_meson_s_warning_settings_are_listed_as_the_flags_they_pass(self) -> None:
        meson = "project('p', 'cpp', default_options: ['warning_level=3', 'werror=true', 'cpp_std=c++20'])\n"
        found = _view({"meson.build": meson + "executable('app', 'main.cpp')\n", **SOURCES}).settings
        self.assertEqual({each.build_system for each in found}, {"Meson"})
        self.assertEqual(
            [(each.flag, each.targets) for each in found if each.compilers == ("msvc",)],
            [("/W4", ("app",)), ("/WX", ("app",))],
        )
        self.assertEqual(
            [each.flag for each in found if "gcc" in each.compilers], ["-Wall", "-Wextra", "-Wpedantic", "-Werror"]
        )

    def test_where_the_targets_are_not_worked_out_it_says_so(self) -> None:
        autotools = {"configure.ac": "AC_INIT([p], [1])\n", "Makefile.am": "AM_CFLAGS = -Wall\nbin_PROGRAMS = p\n"}
        found = _view({**autotools, "p.c": "int main(void) { return 0; }\n"}).settings
        self.assertEqual(
            [(each.flag, each.languages, each.targets, each.unread) for each in found],
            [("-Wall", ("C",), (), (UNREACHED,))],
        )


class CiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.found = [each for each in _view(FILES).settings if each.source == "ci"]

    def test_each_flag_on_a_command_line_is_listed_once_with_its_job_s_os_and_compilers(self) -> None:
        self.assertEqual(
            [(each.flag, each.line, each.job, each.platforms, each.compilers) for each in self.found],
            [
                ("-Wall", 6, JOB, ("linux",), ("clang", "gcc")),
                ("-Wshadow", 6, JOB, ("linux",), ("clang", "gcc")),
                ("-Wall", 7, JOB, ("linux",), ("clang", "gcc")),
                ("-Werror", 7, JOB, ("linux",), ("clang", "gcc")),
                ("-Wno-error=deprecated", 7, JOB, ("linux",), ("clang", "gcc")),
            ],
        )

    def test_a_ci_setting_is_whole(self) -> None:
        self.assertEqual(
            self.found[0],
            WarningSetting(
                flag="-Wall",
                source="ci",
                path=GITHUB_WORKFLOW,
                line=6,
                build_system="",
                target=None,
                targets=(),
                job=JOB,
                compilers=("clang", "gcc"),
                platforms=("linux",),
                configurations=(),
                languages=("C++",),
                requires=(),
                unread=(),
            ),
        )

    def test_a_job_that_builds_no_compiled_code_sets_none(self) -> None:
        python = {"pyproject.toml": '[project]\nname = "p"\nversion = "1"\n', "p.py": "X = 1\n"}
        self.assertEqual(_view({**python, **github_job("ubuntu-latest", "ruff check -Wall .")}).settings, ())


def _ci(*lines: str, head: str = "") -> list[tuple[str, int]]:
    """The flags CI sets, each with its line, in a job whose steps are `lines` after a first step that builds."""
    steps = "".join(f"      - run: {line}\n" for line in ("g++ main.cpp", *lines))
    workflow = f"on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n{head}    steps:\n{steps}"
    found = _view({**SOURCES, GITHUB_WORKFLOW: workflow}).settings
    return [(each.flag, each.line) for each in found]


class CiWordTests(unittest.TestCase):
    """Only what reaches a compiler is a flag (review of #991): another program's own `-W…` and `-w` are not."""

    def test_another_program_s_own_options_are_not_flags(self) -> None:
        lines = (
            "cmake -Wno-dev -Werror=dev -S /Work/src -B build",
            "cmake --build build -- -w dupbuild=err",
            "make -w -C build",
            "grep -w main main.cpp",
            "ninja -C build -w dupbuild=err",
            "echo -Wall",
            "clang-tidy main.cpp -- -Wall",
        )
        self.assertEqual(_ci(*lines), [])

    def test_a_compiler_s_arguments_are_flags_whatever_its_path_or_version(self) -> None:
        for compiler in ("g++", "gcc", "cc", "c++", "clang", "clang++", "/usr/bin/g++-13", "clang++-19.1", "cl"):
            with self.subTest(compiler):
                self.assertEqual(_ci(f"{compiler} -Wall -O2 main.cpp"), [("-Wall", 7)])
        self.assertEqual(_ci("g++-13 -Wall main.cpp"), [("-Wall", 7)])
        self.assertEqual(_ci("cl /W4 /WX main.cpp"), [("/W4", 7), ("/WX", 7)])

    def test_a_flags_variable_given_to_a_build_tool_sets_its_flags(self) -> None:
        for line, flags in (
            ("make CFLAGS='-Wall -Wextra'", ["-Wall", "-Wextra"]),
            ("make CXXFLAGS=-Wshadow CPPFLAGS=-Wundef", ["-Wshadow", "-Wundef"]),
            ("cmake -B b -DCMAKE_C_FLAGS=-Wall", ["-Wall"]),
            ("cmake -B b -DCMAKE_CXX_FLAGS_DEBUG:STRING=-Wextra", ["-Wextra"]),
            ("cmake -B b -D CMAKE_CXX_FLAGS=-Wall", ["-Wall"]),
            ("meson setup b -Dcpp_args='-Wall -Wextra' -Dc_args=-Wshadow", ["-Wshadow", "-Wall", "-Wextra"]),
            ("""meson setup b "-Dcpp_args=['-Wshadow', '-Werror']" """, ["-Wshadow", "-Werror"]),
            ("meson setup b -D cpp_args=-Wundef", ["-Wundef"]),
            ("make CXXFLAGS+=-Werror", ["-Werror"]),
            ("./configure CFLAGS='-Wall -Werror'", ["-Wall", "-Werror"]),
            ("bazel build --copt=-Werror --cxxopt=-Wall --linkopt=-Wextra //...", ["-Werror", "-Wall"]),
            ("x86_64-linux-gnu-g++ -Wformat=2 main.cpp", ["-Wformat=2"]),
            ("cmake -B b -DCMAKE_EXE_LINKER_FLAGS=-Wall -DOTHER_FLAGS=-Wall", []),
            ("make LDFLAGS=-Wextra XCFLAGS=-Wall", []),
        ):
            with self.subTest(line):
                self.assertEqual(_ci(line), [(flag, 7) for flag in flags])
        self.assertEqual(_ci("make CFLAGS=-Wall"), [("-Wall", 7)])
        self.assertEqual(_ci("meson setup b '-Dc_args=-Wall -Wextra'"), [("-Wall", 7), ("-Wextra", 7)])
        self.assertEqual(_ci("make LDFLAGS=-Wextra"), [])

    def test_a_flags_word_given_to_a_program_that_builds_nothing_sets_none(self) -> None:
        lines = (
            "echo 'CFLAGS=-Wfloat-equal is what we use'",
            "export CMAKE_CXX_FLAGS=-Wredundant-decls",
            "echo -Dcpp_args=-Wall --copt=-Wall -DCMAKE_C_FLAGS=-Wall",
            "make -Dcpp_args=-Wall --copt=-Wall",
            "meson setup b --copt=-Wall CFLAGS=-Wall",
        )
        self.assertEqual(_ci(*lines), [])

    def test_a_setting_that_stands_for_a_flag_in_ci_is_listed_as_the_flag(self) -> None:
        for line, flag in (
            ("cmake -B b -DCMAKE_COMPILE_WARNING_AS_ERROR=ON", "-Werror"),
            ("cmake -B b -DCMAKE_COMPILE_WARNING_AS_ERROR:BOOL=true", "-Werror"),
            ("meson setup b -Dwerror=true", "-Werror"),
            ("meson setup b -D werror=true", "-Werror"),
            ("meson setup b --werror", "-Werror"),
            ("meson setup b -Dwarning_level=1", "-Wall"),
        ):
            with self.subTest(line):
                self.assertEqual(_ci(line), [(flag, 7)])
        for line in ("meson setup b -Dwarning_level=3", "meson setup b --warnlevel 3", "meson setup b --warnlevel=3"):
            self.assertEqual(_ci(line), [("-Wall", 7), ("-Wextra", 7), ("-Wpedantic", 7)], line)
        self.assertEqual(_ci("meson setup b -Dwarning_level=0 --werrors -Dwarning_level=11"), [])
        # A setting turned off passes no flag: it only stops the build adding its own.
        for line in (
            "meson setup b -Dwerror=false",
            "cmake -B b -DCMAKE_COMPILE_WARNING_AS_ERROR=OFF",
            "cmake -B b --compile-no-warning-as-error",
        ):
            self.assertEqual(_ci(line), [], line)
        self.assertEqual(_ci("cmake -B b -DCMAKE_COMPILE_WARNING_AS_ERROR=ON"), [("-Werror", 7)])
        self.assertEqual(_ci("echo -DCMAKE_COMPILE_WARNING_AS_ERROR=ON -Dwerror=true"), [])
        self.assertEqual(_ci("cmake -B b -DCMAKE_COMPILE_WARNING_AS_ERROR=MAYBE -DOTHER=ON"), [])
        self.assertEqual(_ci("meson setup b -Dwerror=falsey -Dwerror=true-ish"), [])

    def test_a_setting_that_stands_for_a_flag_is_each_compiler_s_own_in_a_job_with_several(self) -> None:
        workflow = (
            "on: push\njobs:\n  build:\n    runs-on: windows-latest\n    steps:\n"
            "      - run: cmake -B b -DCMAKE_CXX_COMPILER=g++ -DCMAKE_COMPILE_WARNING_AS_ERROR=ON\n"
            "      - run: cmake -B c -DCMAKE_CXX_COMPILER=cl\n"
        )
        found = _view({"CMakeLists.txt": CMAKE, **SOURCES, GITHUB_WORKFLOW: workflow}).settings
        ci = [(each.flag, each.line, each.compilers) for each in found if each.source == "ci"]
        self.assertEqual(ci, [("-Werror", 6, ("gcc",)), ("/WX", 6, ("msvc",))])

    def test_a_setting_that_stands_for_a_flag_is_msvc_s_flag_for_msvc(self) -> None:
        run = "      - run: cmake -B b -DCMAKE_COMPILE_WARNING_AS_ERROR="
        workflow = f"on: push\njobs:\n  build:\n    runs-on: windows-latest\n    steps:\n{run}ON\n{run}OFF\n"
        found = _view({"CMakeLists.txt": CMAKE, **SOURCES, GITHUB_WORKFLOW: workflow}).settings
        ci = [(each.flag, each.line, each.compilers) for each in found if each.source == "ci"]
        self.assertEqual(ci, [("/WX", 6, ("msvc",))])

    def test_a_flag_handed_to_one_language_s_builds_is_that_language_s(self) -> None:
        def languages(*lines: str, head: str = "") -> list[tuple[str, tuple[str, ...]]]:
            steps = "".join(f"      - run: {line}\n" for line in ("g++ main.cpp", *lines))
            workflow = f"on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n{head}    steps:\n{steps}"
            found = _view({**SOURCES, GITHUB_WORKFLOW: workflow}).settings
            return [(each.flag, each.languages) for each in found]

        c, cxx = ("C",), ("C++",)
        for line, expected in (
            ("make CFLAGS=-Wa CXXFLAGS=-Wb CPPFLAGS=-Wc", [("-Wa", c), ("-Wb", cxx), ("-Wc", ())]),
            ("cmake -B b -DCMAKE_C_FLAGS=-Wa -DCMAKE_CXX_FLAGS_DEBUG=-Wb", [("-Wa", c), ("-Wb", cxx)]),
            ("meson setup b -Dc_args=-Wa -Dcpp_args=-Wb", [("-Wa", c), ("-Wb", cxx)]),
            ("bazel build --copt=-Wa --conlyopt=-Wb --cxxopt=-Wc //...", [("-Wa", ()), ("-Wb", c), ("-Wc", cxx)]),
            ("gcc -Wa main.c", [("-Wa", ())]),
            ("cmake -B b -DCMAKE_COMPILE_WARNING_AS_ERROR=ON", [("-Werror", ())]),
        ):
            with self.subTest(line):
                self.assertEqual(languages(line), expected)
        self.assertEqual(languages("make CFLAGS=-Wa"), [("-Wa", c)])
        head = "    env:\n      CFLAGS: -Wa\n      CXXFLAGS: -Wb\n      CPPFLAGS: -Wc\n"
        self.assertEqual(languages(head=head), [("-Wa", c), ("-Wc", ()), ("-Wb", cxx)])
        step = "make\n        env:\n          CXXFLAGS: -Wb"
        self.assertEqual(languages(step), [("-Wb", cxx)])

    def test_flags_of_an_environment_are_listed_once_where_first_set(self) -> None:
        script = "#!/bin/sh\nset -e\ncmake -B b\ncmake --build b\nctest --test-dir b\n"
        steps = (
            "      - run: env CFLAGS=-Wformat make\n"
            "      - run: ./ci/build.sh\n        env:\n          CXXFLAGS: -Wcast-qual\n"
            "      - run: echo CPPFLAGS=-Wundef >> $GITHUB_ENV\n      - run: make\n"
        )
        workflow = f"on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n{steps}"
        files = {"CMakeLists.txt": CMAKE, **SOURCES, "ci/build.sh": script, GITHUB_WORKFLOW: workflow}
        found = [(each.flag, each.path, each.line) for each in _view(files).settings if each.source == "ci"]
        self.assertEqual(
            found,
            [("-Wformat", GITHUB_WORKFLOW, 6), ("-Wcast-qual", GITHUB_WORKFLOW, 7), ("-Wundef", GITHUB_WORKFLOW, 11)],
        )

    def test_a_flag_of_the_job_s_environment_is_for_the_job_s_compilers(self) -> None:
        head = "    env:\n      CXXFLAGS: -Wshadow\n"
        workflow = (
            f"on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n{head}    steps:\n      - run: clang++ main.cpp\n"
        )
        found = [(each.flag, each.compilers) for each in _view({**SOURCES, GITHUB_WORKFLOW: workflow}).settings]
        self.assertEqual(found, [("-Wshadow", ("clang",))])

    def test_an_option_written_as_one_word_with_a_space_is_not_split(self) -> None:
        head = "cmake_minimum_required(VERSION 3.20)\nproject(p CXX)\n"
        cmake = f'{head}add_compile_options("-Wall -Wextra" -Wshadow)\nadd_executable(app main.cpp)\n'
        found = [each.flag for each in _view({"CMakeLists.txt": cmake, **SOURCES}).settings]
        self.assertEqual(found, ["-Wshadow"])

    def test_a_step_s_environment_sets_flags_on_its_own_line(self) -> None:
        workflow = WORKFLOW + "      - run: make\n        env:\n          CFLAGS: -Wall -Wextra\n"
        found = [each for each in _view({**SOURCES, GITHUB_WORKFLOW: workflow}).settings if each.line > 8]
        self.assertEqual([(each.flag, each.line) for each in found], [("-Wall", 9), ("-Wextra", 9)])

    def test_a_job_s_environment_sets_flags_once_on_the_job_s_line(self) -> None:
        head = "    env:\n      CXXFLAGS: -Wall -Werror\n      LDFLAGS: -Wextra\n      CFLAGS: -Wshadow\n"
        found = _ci("sudo apt-get install -y ninja-build", "cmake -B b", "ctest", "python -m pytest", head=head)
        self.assertEqual(found, [("-Wshadow", 3), ("-Wall", 3), ("-Werror", 3)])

    def test_a_step_that_changes_the_job_s_flags_sets_its_own(self) -> None:
        workflow = (
            "on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    env:\n      CFLAGS: -Wall\n    steps:\n"
            "      - run: gcc main.c\n      - run: make\n        env:\n          CFLAGS: -Wextra\n"
        )
        found = _view({"main.c": "int main(void) { return 0; }\n", GITHUB_WORKFLOW: workflow}).settings
        self.assertEqual([(each.flag, each.line) for each in found], [("-Wall", 3), ("-Wextra", 9)])


class FlagTests(unittest.TestCase):
    def test_what_is_a_warning_flag(self) -> None:
        flags: tuple[str, ...] = ("-Wall", "-Wno-unused", "-Werror=format", "-w", "/w", "-pedantic", "/W4", "/WX")
        flags += ("-pedantic-errors", "/wd4996", "-W3", "/external:W0", "-external:W3", "-W", "/Wall", "/WX-")
        flags += ("/we4996", "/wo4996", "/w14242", "-wd4996", "/W0", "-Wformat=2", "-Wno-error", "--pedantic")
        flags += ("/clang:-Wall", "-Wno-c++98-compat", "-Wframe-larger-than=100")
        others: tuple[str, ...] = ("/W", "-O2", "-Wl,--as-needed", "-Wa,-mbig-obj", "-Wp,-MD", "-std=c++20", "-fPIC")
        others += ("", "/Work/src", "/W5", "/Wextra", "/wdx", "/w1", "/www", "-wall", "x-Wall", "-pedantics")
        others += ("/external:W", "/external:W9", "/WXY", "/w4996", "-Wl,-z,defs", "-Wall;", '-Wconversion"')
        others += ("/clang:-O2", "/clang:", "---pedantic")
        self.assertEqual([is_warning_flag(each) for each in flags], [True] * len(flags))
        self.assertEqual([is_warning_flag(each) for each in others], [False] * len(others))


class ViewTests(unittest.TestCase):
    def test_what_was_not_read_that_may_set_a_flag_is_incomplete(self) -> None:
        files = {"CMakeLists.txt": CMAKE, **SOURCES, GITHUB_WORKFLOW: WORKFLOW + "      - run: $BUILD\n"}
        self.assertEqual(
            _view(files).incomplete,
            (
                Unread(
                    path=GITHUB_WORKFLOW,
                    line=9,
                    subject="the command '$BUILD'",
                    reason="its program is the variable $BUILD, which nothing the job runs is seen to set",
                    hides="commands",
                ),
            ),
        )
        self.assertEqual(_view(FILES).incomplete, ())

    def test_a_file_ci_hands_the_build_that_may_set_flags_and_is_not_read_is_incomplete(self) -> None:
        def unread(line: str) -> list[tuple[int, str, str, str]]:
            workflow = WORKFLOW + f"      - run: {line}\n"
            found = _view({"CMakeLists.txt": CMAKE, **SOURCES, GITHUB_WORKFLOW: workflow}).incomplete
            return [(each.line, each.subject, each.reason, each.hides) for each in found]

        reason = "it is not read: it may set any flag"
        for line, file in (
            ("cmake -B b -DCMAKE_TOOLCHAIN_FILE=tc.cmake", "the toolchain file of `cmake`"),
            ("cmake -B b --toolchain tc.cmake", "the toolchain file of `cmake`"),
            ("cmake -C cache.cmake -B b", "the CMake cache script of `cmake`"),
            ("meson setup b --cross-file x.ini", "the Meson machine file of `meson`"),
            ("sudo cmake -B b --toolchain tc.cmake", "the toolchain file of `cmake`"),
        ):
            with self.subTest(line):
                self.assertEqual(unread(line), [(9, file, reason, "settings")])
        self.assertEqual(
            unread("cmake -B b --toolchain tc.cmake"), [(9, "the toolchain file of `cmake`", reason, "settings")]
        )
        # A preset's own flags are listed (as a build file's); a toolchain file it names is not read.
        toolchain = "its flags are listed; a toolchain file it names is not read"
        self.assertEqual(unread("cmake --preset ci"), [(9, "the CMake preset of `cmake`", toolchain, "settings")])
        self.assertEqual(unread("cmake --build b --preset ci"), [])

    def test_a_tool_s_settings_that_were_not_read_are_not_a_build_s(self) -> None:
        broken = {"pyproject.toml": "[project\n", "sub/CMakeLists.txt": "add_library(x x.cpp\n"}
        cmake = CMAKE + "add_subdirectory(sub)\n"
        found = _view({**FILES, "CMakeLists.txt": cmake, **broken, "p.py": "X = 1\n", "sub/x.cpp": "\n"}).incomplete
        self.assertEqual({(each.path, each.hides) for each in found}, {("sub/CMakeLists.txt", "settings")})

    def test_the_json_form_follows_its_schema(self) -> None:
        found = _view(FILES)
        document = found.as_dict()
        self.assertEqual(schema_errors(document, "warning-settings"), [])
        self.assertEqual((found.version, document["format"], document["version"]), ("1", "warning-settings", "1"))
        self.assertEqual(document["warning-settings"], [each.as_dict() for each in found.settings])
        first = found.settings[0].as_dict()
        self.assertEqual(
            first, {**asdict(found.settings[0]), "targets": ["app"], "compilers": ["msvc"]} | _lists(first)
        )
        self.assertEqual(document["incomplete"], [])

    def test_what_ci_runs_and_a_build_system_s_settings_may_set_a_flag_not_a_tool_s_own(self) -> None:
        def unknown(hides: str, *tools: str) -> Unknown:
            return Unknown(subject="a", reason="b", hides=hides, tools=tools, origin=Origin(path="x"))

        cases = [("settings",), ("settings", "ruff"), ("settings", "ruff", "CMake"), ("commands", "ruff"), ("jobs",)]
        self.assertEqual([_may_set_flags(unknown(*each)) for each in cases], [True, False, True, True, True])

    def test_what_was_not_read_is_in_the_json_form(self) -> None:
        found = _view({**FILES, GITHUB_WORKFLOW: WORKFLOW + "      - run: cmake -B b --toolchain t.cmake\n"})
        document = found.as_dict()
        self.assertEqual(schema_errors(document, "warning-settings"), [])
        self.assertEqual(len(found.incomplete), 1)
        self.assertEqual(document["incomplete"], [asdict(each) for each in found.incomplete])

    def test_a_fact_with_no_place_in_its_file_is_on_line_0(self) -> None:
        self.assertEqual(line_of(Unknown(subject="a", reason="b", hides="settings", origin=Origin(path="x"))), 0)


def _lists(setting: dict[str, object]) -> dict[str, object]:
    """The fields of a setting's JSON form that are lists."""
    names = ("targets", "compilers", "platforms", "configurations", "languages", "requires", "unread")
    return {name: setting[name] for name in names if isinstance(setting[name], list)}


if __name__ == "__main__":
    unittest.main()
