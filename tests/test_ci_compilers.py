"""The CI compilers view (upstream #990): each CI job with the compilers it builds with."""

from __future__ import annotations

import unittest
from dataclasses import asdict

from emptyproof import api
from emptyproof.ci_compilers import JobCompilers, _named_after
from emptyproof.silences import Unread
from tests.support import temp_project
from tests.test_output_schemas import schema_errors

WORKFLOW = """\
name: ci
on: [push, pull_request]
jobs:
  build:
    runs-on: ${{ matrix.os }}
    strategy:
      matrix:
        os: [ubuntu-latest, macos-latest]
        compiler: [gcc, clang]
    steps:
      - run: cmake -B build -DCMAKE_C_COMPILER=${{ matrix.compiler }}
  plain:
    runs-on: windows-latest
    steps:
      - run: cmake -B build && cmake --build build
  computed:
    runs-on: ubuntu-latest
    strategy:
      matrix: ${{ fromJson(needs.plan.outputs.matrix) }}
    steps:
      - run: make CC=${{ matrix.cc }}
  scripted:
    runs-on: ubuntu-latest
    steps:
      - run: ./tools/build.sh
      - run: $BUILD_COMMAND
  many:
    runs-on: ubuntu-latest
    steps:
      - run: make CC=gcc && make CC=clang && emcc main.c && icx main.c && make CC=apple-clang
      - run: make FC=ifx && make FC=flang && make FC=gfortran
      - run: ./tools/run.sh
"""
CIRCLE = """\
version: 2.1
jobs:
  build:
    docker:
      - image: gcc:13
    steps:
      - checkout
      - run: make FC=gfortran
      - run: $DEPLOY
workflows:
  main:
    jobs: [build]
"""
NIGHTLY = """\
name: nightly
on:
  schedule:
    - cron: "0 3 * * *"
jobs:
  soak:
    runs-on: ubuntu-latest
    strategy:
      matrix:
        cc: [gcc, clang]
    steps:
      - run: $SOAK
  called:
    uses: ./.github/workflows/gone.yml
  notes:
    runs-on: ubuntu-latest
    steps:
      - run: git log --oneline
"""
FILES = {
    ".github/workflows/ci.yml": WORKFLOW,
    ".circleci/config.yml": CIRCLE,
    "CMakeLists.txt": "cmake_minimum_required(VERSION 3.20)\nproject(p C)\nadd_executable(p main.c)\n",
    "main.c": "int main(void) { return 0; }\n",
    "tools/run.sh": "#!/bin/sh\n$TOOL build\n",
}
GITHUB = ".github/workflows/ci.yml"


def _view(files: dict[str, str]) -> api.CiCompilers:
    with temp_project(files) as root:
        return api.ci_compilers(api.analyse(root, scored=False))


class JobTests(unittest.TestCase):
    def setUp(self) -> None:
        self.found = _view(FILES)
        self.jobs = {each.job: each for each in self.found.jobs}

    def test_each_job_of_a_matrix_has_its_own_compilers_and_the_values_that_chose_them(self) -> None:
        self.assertEqual(
            [(each.job, each.os, each.compilers, each.matrix) for each in self.found.jobs if ":build[" in each.job],
            [
                (f"{GITHUB}:build[0]", "linux", ("gcc",), (("compiler", "gcc"), ("os", "ubuntu-latest"))),
                (f"{GITHUB}:build[1]", "linux", ("clang",), (("compiler", "clang"), ("os", "ubuntu-latest"))),
                (f"{GITHUB}:build[2]", "macos", ("gcc",), (("compiler", "gcc"), ("os", "macos-latest"))),
                (f"{GITHUB}:build[3]", "macos", ("clang",), (("compiler", "clang"), ("os", "macos-latest"))),
            ],
        )

    def test_a_job_says_where_it_is_written_and_what_runs_it(self) -> None:
        self.assertEqual(
            self.jobs[f"{GITHUB}:plain"],
            JobCompilers(
                job=f"{GITHUB}:plain",
                name="plain",
                provider="GitHub Actions",
                path=GITHUB,
                line=12,
                os="windows",
                matrix=(),
                compilers=("msvc",),
                fortran=(),
                runner_default=True,
                versions=(("msvc", ()),),
                unread=(),
            ),
        )

    def test_a_job_that_names_its_compiler_does_not_take_the_runner_s(self) -> None:
        named = self.jobs[".circleci/config.yml:main:build"]
        self.assertEqual(
            (named.provider, named.line, named.compilers, named.fortran, named.runner_default),
            ("CircleCI", 3, ("gcc",), ("gcc",), False),
        )

    def test_a_job_s_compilers_are_in_one_order_and_what_a_script_it_runs_hides_is_said_on_it(self) -> None:
        many = self.jobs[f"{GITHUB}:many"]
        self.assertEqual(
            (many.compilers, many.fortran, many.runner_default),
            (("appleclang", "clang", "emscripten", "gcc", "intel"), ("flang", "gcc", "intel"), False),
        )
        self.assertEqual(
            many.unread,
            (
                "the command '$TOOL build': its program is the variable $TOOL, which nothing the job runs is seen "
                "to set",
            ),
        )

    def test_what_was_not_read_in_a_job_is_said_on_that_job(self) -> None:
        self.assertEqual(
            {
                each.job.rpartition(":")[2]: each.unread
                for each in self.found.jobs
                if each.unread and each.name != "many"
            },
            {
                "build": (
                    "the command '$DEPLOY': its program is the variable $DEPLOY, which nothing the job runs is seen "
                    "to set",
                ),
                "computed": (
                    "the compiler CC names: ${{ matrix.cc }} is not resolved",
                    "the matrix of job computed: it is computed by an expression",
                ),
                "scripted": (
                    "the script tools/build.sh: it is not in the repository: a step before writes or downloads it, "
                    "or it is missing",
                    "the command '$BUILD_COMMAND': its program is the variable $BUILD_COMMAND, which nothing the job "
                    "runs is seen to set",
                ),
            },
        )
        self.assertEqual(self.found.incomplete, ())

    def test_the_jobs_come_in_the_order_of_their_files_and_lines(self) -> None:
        self.assertEqual(
            [each.job.partition("/")[0] + ":" + each.job.rpartition(":")[2] for each in self.found.jobs],
            [
                *(".circleci:build", ".github:build[0]", ".github:build[1]", ".github:build[2]", ".github:build[3]"),
                *(".github:plain", ".github:computed", ".github:scripted", ".github:many"),
            ],
        )


class MayBuildTests(unittest.TestCase):
    """A job that is not seen to build the project is not listed, unless something of it was not read."""

    def setUp(self) -> None:
        self.found = _view({"main.c": FILES["main.c"], ".github/workflows/nightly.yml": NIGHTLY})

    def test_a_job_whose_commands_are_not_read_is_listed_with_no_compilers_and_says_so_once(self) -> None:
        unread = "the command '$SOAK': its program is the variable $SOAK, which nothing the job runs is seen to set"
        self.assertEqual(
            [
                (each.name, each.line, each.matrix, each.compilers, each.runner_default, each.unread)
                for each in self.found.jobs
            ],
            [
                ("soak (gcc)", 6, (("cc", "gcc"),), (), False, (unread,)),
                ("soak (clang)", 6, (("cc", "clang"),), (), False, (unread,)),
            ],
        )

    def test_what_is_not_read_where_nothing_gates_a_change_is_named_too(self) -> None:
        self.assertEqual(
            [(each.line, each.subject, each.hides) for each in self.found.incomplete], [(13, "job called", "steps")]
        )


HIDDEN = """\
name: ci
on: push
env:
  CXX: ${{ vars.CXX }}
jobs:
  preset:
    runs-on: ubuntu-latest
    steps:
      - run: cmake --preset release
  preset-equals:
    runs-on: ubuntu-latest
    steps:
      - run: cmake --preset=gcc-debug
  toolchain:
    runs-on: ubuntu-latest
    steps:
      - run: cmake -B build -DCMAKE_TOOLCHAIN_FILE=cmake/tc.cmake
      - run: cmake -B other --toolchain cmake/tc.cmake
  variable:
    runs-on: ubuntu-latest
    steps:
      - run: cmake -B build -DCMAKE_CXX_COMPILER=$MYCXX -DCMAKE_C_COMPILER:FILEPATH=${{ inputs.cc }}
      - run: CC=$OTHER make
  named:
    runs-on: ubuntu-latest
    env:
      CXX: clang++
      FC: $FORTRAN
      # No compiler's: a name that only starts like one, and a word that sets nothing.
      CCACHE_DIR: $HOME/.ccache
    steps:
      - run: cmake -B build -DCMAKE_BUILD_TYPE=$TYPE
      - run: cmake --build build --target CXX
  checkout-only:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
"""
PRESET = "the compiler its CMake preset sets: presets are not read for compilers"
TOOLCHAIN = "the compiler its toolchain file sets: toolchain files are not read for compilers"
WORKFLOW_CXX = "the compiler CXX names: ${{ vars.CXX }} is not resolved"


class HiddenCompilerTests(unittest.TestCase):
    """A compiler set where it is not read is said on the job: its runner's default may not be what it builds with."""

    def test_a_preset_a_toolchain_file_or_an_unresolved_value_is_said_on_the_job(self) -> None:
        found = _view({"main.c": FILES["main.c"], GITHUB: HIDDEN})
        self.assertEqual(
            {each.name: (each.compilers, each.runner_default, each.unread) for each in found.jobs},
            {
                "preset": (("gcc",), True, (WORKFLOW_CXX, PRESET)),
                "preset-equals": (("gcc",), False, (WORKFLOW_CXX, PRESET)),
                "toolchain": (("gcc",), True, (WORKFLOW_CXX, TOOLCHAIN)),
                "variable": (
                    ("gcc",),
                    True,
                    (
                        WORKFLOW_CXX,
                        "the compiler CMAKE_CXX_COMPILER names: $MYCXX is not resolved",
                        "the compiler CMAKE_C_COMPILER names: ${{ inputs.cc }} is not resolved",
                        "the compiler CC names: $OTHER is not resolved",
                        "the makefile: none is found where make runs",
                    ),
                ),
                "named": (("clang",), False, ("the compiler FC names: $FORTRAN is not resolved",)),
                # It builds nothing, and is listed for what its workflow's environment hides.
                "checkout-only": ((), False, (WORKFLOW_CXX,)),
            },
        )
        self.assertEqual(found.incomplete, ())
        self.assertEqual(schema_errors(found.as_dict(), "ci-compilers"), [])


ELSEWHERE = """on: push
jobs:
  container:
    runs-on: ubuntu-latest
    container: ${{ vars.IMG }}
    steps:
      - run: cmake -B build
  action:
    runs-on: ubuntu-latest
    steps:
      - uses: aminya/setup-cpp@v1
        with:
          compiler: ${{ vars.C }}
          vcpkg: ${{ vars.V }}
      - run: cmake -B build
  cache-script:
    runs-on: ubuntu-latest
    steps:
      - run: cmake -B build -C ci/cache.cmake
  meson:
    runs-on: ubuntu-latest
    steps:
      - run: meson setup build --cross-file ci/cross.ini
      - run: meson setup other --native-file=ci/native.ini
      - run: meson compile -C build
  conan:
    runs-on: ubuntu-latest
    steps:
      - run: conan install . --profile:host=ci/clang
      - run: conan install . -pr default
      - run: cmake -B build
  make:
    runs-on: ubuntu-latest
    steps:
      - run: make "CC=$TOOL --sysroot=/x"
  toolchain-variable:
    runs-on: ubuntu-latest
    steps:
      - run: cmake -B build -D CMAKE_TOOLCHAIN_FILE=tc.cmake
  shell:
    runs-on: ubuntu-latest
    steps:
      - run: |
          export CC=$MYCC
          declare -x CXX=${{ vars.CXX }}
          FC=`cat fc` cmake -B build
  cmd:
    runs-on: windows-latest
    steps:
      - run: set CC=%MYCC%
        shell: cmd
      - run: cmake -B build
  attached:
    runs-on: ubuntu-latest
    steps:
      - run: cmake -Cci/cache.cmake -B build
  workflow:
    runs-on: ubuntu-latest
    steps:
      - run: cmake --workflow release
"""
# Each of these is read in full: nothing in them hides a compiler.
READ = """on: push
jobs:
  read:
    runs-on: ubuntu-latest
    env:
      CC: $HOME/bin/gcc
      CXX: g++-${{ vars.VERSION }}
      FC: $HOME/bin/gfortran
    steps:
      - uses: actions/setup-python@v5
        with:
          python-version: ${{ vars.PYTHON }}
      - run: cmake -B build -DCMAKE_CUDA_COMPILER=$NVCC -DCMAKE_C_COMPILER=$(brew --prefix llvm)/bin/clang
      - run: cmake --build build --preset $PRESET
      - run: ctest --preset default
      - run: echo CC=$CC --toolchain
      - run: export PATH=$HOME/bin:$PATH CCACHE=$X
      - run: npx babel src --preset env
      - run: make -C sub
"""
CACHE_SCRIPT = "the compiler its CMake cache script sets: cache scripts are not read for compilers"
MACHINE_FILE = "the compiler its Meson machine file sets: machine files are not read for compilers"
PROFILE = "the compiler its Conan profile sets: profiles are not read for compilers"
SHARED = "the command '$SETUP': its program is the variable $SETUP, which nothing the job runs is seen to set"


class ElsewhereTests(unittest.TestCase):
    def _unread(self, files: dict[str, str]) -> dict[str, tuple[str, ...]]:
        found = _view({"main.c": FILES["main.c"], **files})
        self.assertEqual(found.incomplete, ())
        self.assertEqual(schema_errors(found.as_dict(), "ci-compilers"), [])
        return {each.name: each.unread for each in found.jobs}

    def test_an_image_an_action_input_and_a_file_that_may_set_the_compiler_are_said_on_the_job(self) -> None:
        self.assertEqual(
            self._unread({GITHUB: ELSEWHERE}),
            {
                "container": ("the compiler its image has: ${{ vars.IMG }} is not resolved",),
                "action": (
                    "the compiler the input compiler of aminya/setup-cpp@v1 names: ${{ vars.C }} is not resolved",
                ),
                "cache-script": (CACHE_SCRIPT,),
                "meson": (MACHINE_FILE,),
                "conan": (PROFILE,),
                "make": (
                    "the compiler CC names: $TOOL --sysroot=/x is not resolved",
                    "the makefile: none is found where make runs",
                ),
                "toolchain-variable": (TOOLCHAIN,),
                "shell": (
                    "the compiler CC names: $MYCC is not resolved",
                    "the compiler CXX names: ${{ vars.CXX }} is not resolved",
                    "the compiler FC names: `cat fc` is not resolved",
                ),
                "cmd": ("the compiler CC names: %MYCC% is not resolved",),
                "attached": (CACHE_SCRIPT,),
                "workflow": (PRESET,),
            },
        )

    def test_what_is_read_in_full_hides_no_compiler(self) -> None:
        makefile = {"sub/Makefile": "all:\n\tcc ../main.c\n"}
        # Its compilers are named; the version of one is not (#1032).
        version = "the version of gcc: g++-${{ vars.VERSION }} is not resolved"
        self.assertEqual(self._unread({GITHUB: READ, **makefile}), {"read": (version,)})

    def test_a_gitlab_image_that_is_not_resolved_is_said_on_its_job(self) -> None:
        gitlab = "a:\n  image: $CI_REGISTRY_IMAGE/builder\n  script:\n    - cmake -B build\n"
        expected = ("the compiler its image has: $CI_REGISTRY_IMAGE/builder is not resolved",)
        self.assertEqual(self._unread({".gitlab-ci.yml": gitlab}), {"a": expected})

    def test_a_command_written_outside_the_jobs_is_said_on_each_job_that_runs_it(self) -> None:
        gitlab = (
            "default:\n  before_script:\n    - $SETUP\na:\n  script:\n    - cmake -B b\nb:\n  script:\n    - make\n"
        )
        included = "jobs:\n  include:\n    - compiler: gcc\n    - compiler: clang\n"
        travis = f"language: c\ninstall:\n  - $SETUP\nscript:\n  - cmake -B b\n{included}"
        for files in ({".gitlab-ci.yml": gitlab, "Makefile": "all:\n\tcc main.c\n"}, {".travis.yml": travis}):
            unread = self._unread(files)
            self.assertEqual((len(unread), set(unread.values())), (2, {(SHARED,)}), files)


class WholeFileJobTests(unittest.TestCase):
    def test_what_is_not_read_in_a_job_that_is_its_whole_file_is_said_on_it(self) -> None:
        found = _view({"main.c": FILES["main.c"], ".travis.yml": "language: c\nscript:\n  - $CHECK\n"})
        unread = "the command '$CHECK': its program is the variable $CHECK, which nothing the job runs is seen to set"
        self.assertEqual([(each.job, each.line, each.unread) for each in found.jobs], [(".travis.yml", 0, (unread,))])
        self.assertEqual(found.incomplete, ())


class IncompleteTests(unittest.TestCase):
    def test_a_configuration_that_does_not_parse_is_one_job_of_unread_commands_and_is_named(self) -> None:
        found = _view({GITHUB: "name: ci\non: push\njobs: [\n", "main.c": "int main(void) { return 0; }\n"})
        self.assertEqual(
            [(each.job, each.line, each.compilers, each.unread) for each in found.jobs],
            [(GITHUB, 0, (), ("its commands: its configuration is not parsed",))],
        )
        self.assertEqual(
            [(each.path, each.subject, each.hides) for each in found.incomplete],
            [(GITHUB, "the jobs and commands", "jobs")],
        )

    def test_a_job_that_is_not_read_is_named_and_not_listed(self) -> None:
        found = _view({GITHUB: "name: ci\non: push\njobs:\n  a:\n    uses: ./.github/workflows/gone.yml\n"})
        self.assertEqual(found.jobs, ())
        self.assertEqual(
            [(each.path, each.line, each.subject, each.hides) for each in found.incomplete],
            [(GITHUB, 4, "job a", "jobs")],
        )

    def test_a_project_of_no_ci_has_no_jobs_and_nothing_unread(self) -> None:
        found = _view({"main.c": "int main(void) { return 0; }\n"})
        self.assertEqual((found.jobs, found.incomplete), ((), ()))

    def test_what_hides_no_job_or_command_is_not_this_view_s(self) -> None:
        files = {**FILES, "pyproject.toml": "[tool.ruff\n"}
        self.assertEqual(_view(files).incomplete, ())


class ApiTests(unittest.TestCase):
    def test_the_view_is_versioned_and_its_json_follows_its_schema(self) -> None:
        found = _view(FILES)
        shown = found.as_dict()
        self.assertEqual((found.version, shown["format"], shown["version"]), ("2", "ci-compilers", "2"))
        self.assertEqual(schema_errors(shown, "ci-compilers"), [])
        self.assertEqual(shown["ci-compilers"], [each.as_dict() for each in found.jobs])
        self.assertEqual(
            found.jobs[1].as_dict(),
            {
                "job": f"{GITHUB}:build[0]",
                "name": "build (ubuntu-latest, gcc)",
                "provider": "GitHub Actions",
                "path": GITHUB,
                "line": 4,
                "os": "linux",
                "matrix": {"compiler": "gcc", "os": "ubuntu-latest"},
                "compilers": ["gcc"],
                "fortran": [],
                "runner_default": False,
                "versions": {"gcc": []},
                "unread": [],
            },
        )

    def test_what_the_view_could_not_list_is_in_its_json(self) -> None:
        found = _view({GITHUB: "name: ci\non: push\njobs: [\n"})
        self.assertEqual(schema_errors(found.as_dict(), "ci-compilers"), [])
        self.assertEqual(found.as_dict()["incomplete"], [asdict(each) for each in found.incomplete])
        self.assertIsInstance(found.incomplete[0], Unread)

    def test_it_is_part_of_the_public_api(self) -> None:
        self.assertLessEqual({"ci_compilers", "CiCompilers", "JobCompilers"}, set(api.__all__))


def _job_of(*steps: str, head: str = "    runs-on: ubuntu-latest\n") -> JobCompilers:
    """The one job of a workflow whose job has `head` and `steps` (each a step as written, without its dash)."""
    written = "".join(f"      - {step}\n" for step in steps)
    files = {**BUILDS, GITHUB: f"on: push\njobs:\n  build:\n{head}    steps:\n{written}"}
    [job] = _view(files).jobs
    return job


BUILDS = {"CMakeLists.txt": FILES["CMakeLists.txt"], "main.c": FILES["main.c"]}


class VersionTests(unittest.TestCase):
    """Upstream #1032: the version of each compiler a job names, and none where it names none."""

    def test_each_job_of_a_matrix_has_the_version_its_value_names(self) -> None:
        matrix = "    runs-on: ubuntu-latest\n    strategy:\n      matrix:\n        cxx: [g++-13, g++-14, clang++-17]\n"
        files = {
            **BUILDS,
            GITHUB: f"on: push\njobs:\n  build:\n{matrix}    steps:\n      - run: make CXX=${{{{ matrix.cxx }}}}\n",
        }
        self.assertEqual(
            [each.versions for each in _view(files).jobs],
            [(("gcc", ("13",)),), (("gcc", ("14",)),), (("clang", ("17",)),)],
        )

    def test_a_version_is_read_where_the_job_names_it(self) -> None:
        cases = {
            "run: sudo apt-get install -y clang-15 && make CC=clang": ("clang", ("15",)),
            "run: make CC=gcc-12 CXX=g++-12": ("gcc", ("12",)),
            "run: brew install llvm@18 && make CC=clang": ("clang", ("18",)),
            "run: brew install gcc@14 && make CC=gcc": ("gcc", ("14",)),
            "run: make CC=clang-19.1": ("clang", ("19.1",)),
            'run: cmake -B b -G "Visual Studio 17 2022"': ("msvc", ("2022",)),
            "run: cmake -B b -G Ninja -T v143 -DCMAKE_C_COMPILER=cl": ("msvc", ("v143",)),
            "run: make FC=gfortran-13": ("gcc", ("13",)),
        }
        for step, versions in cases.items():
            with self.subTest(step=step):
                self.assertEqual(_job_of(step).versions, (versions,))

    def test_a_setup_action_s_input_names_it(self) -> None:
        cases = {
            ("aminya/setup-cpp@v1", "compiler: llvm-17.0.6"): ("clang", ("17.0.6",)),
            ("aminya/setup-cpp@v1", "compiler: gcc-13"): ("gcc", ("13",)),
            ("egor-tensin/setup-gcc@v1", "version: 12"): ("gcc", ("12",)),
            ("egor-tensin/setup-clang@v1", "version: '16'"): ("clang", ("16",)),
            ("KyleMayes/install-llvm-action@v2", 'version: "17.0"'): ("clang", ("17.0",)),
        }
        for (uses, given), versions in cases.items():
            with self.subTest(uses=uses):
                step = f"uses: {uses}\n        with:\n          {given}"
                build = "run: make CC=" + versions[0]
                self.assertEqual(_job_of(step, build).versions, (versions,))

    def test_an_image_s_tag_names_it(self) -> None:
        head = "    runs-on: ubuntu-latest\n    container: gcc:13.2\n"
        self.assertEqual(_job_of("run: make", head=head).versions, (("gcc", ("13.2",)),))
        [circle] = [each for each in _view(FILES).jobs if each.provider == "CircleCI"]
        self.assertEqual(circle.versions, (("gcc", ("13",)),))

    def test_a_version_that_is_not_named_is_not_known_and_no_default_is_taken(self) -> None:
        named = _job_of("run: make CC=gcc")
        self.assertEqual((named.compilers, named.runner_default, named.versions), (("gcc",), False, (("gcc", ()),)))
        default = _job_of("run: make")
        self.assertEqual(
            (default.compilers, default.runner_default, default.versions), (("gcc",), True, (("gcc", ()),))
        )

    def test_every_version_a_job_names_is_listed_in_order(self) -> None:
        job = _job_of("run: sudo apt-get install -y g++-9 g++-13", "run: make CXX=g++-13", "run: make CXX=g++-9")
        self.assertEqual(job.versions, (("gcc", ("9", "13")),))

    def test_another_tool_s_version_is_not_the_compiler_s(self) -> None:
        job = _job_of("run: sudo apt-get install -y clang-format-17 clang-tidy-18 python3-12", "run: make CC=clang")
        self.assertEqual(job.versions, (("clang", ()),))
        # LLVM's tools come without Clang (review of #1032): `llvm-17` beside `clang-tidy-17` names no compiler.
        tidy = _job_of("run: sudo apt-get install -y llvm-17 clang-tidy-17", "run: make CXX=clang++")
        self.assertEqual(tidy.versions, (("clang", ()),))

    def test_a_package_that_only_has_the_compiler_s_name_in_it_names_no_version(self) -> None:
        packages = "g++-13-multilib libstdc++-13-dev lib32gcc-13-dev gcc-multilib gcc-13-base"
        job = _job_of(f"run: sudo apt-get install -y {packages}", "run: make CXX=g++")
        self.assertEqual(job.versions, (("gcc", ()),))

    def test_a_cross_compiler_s_version_is_not_the_compiler_s(self) -> None:
        job = _job_of("run: sudo apt-get install -y arm-none-eabi-gcc-13 && make CC=gcc")
        self.assertEqual(job.versions, (("gcc", ()),))

    def test_the_job_s_and_a_step_s_environment_name_it(self) -> None:
        head = "    runs-on: ubuntu-latest\n    env:\n      CXX: g++-11\n"
        self.assertEqual(_job_of("run: make", head=head).versions, (("gcc", ("11",)),))
        step = "run: make\n        env:\n          CC: gcc-12"
        self.assertEqual(_job_of(step).versions, (("gcc", ("12",)),))

    def test_a_setup_action_given_no_version_names_none(self) -> None:
        job = _job_of("uses: egor-tensin/setup-gcc@v1", "run: make CXX=g++")
        self.assertEqual(job.versions, (("gcc", ()),))

    def test_the_xcode_an_action_selects_is_apple_clang_s_version(self) -> None:
        step = "uses: maxim-lobanov/setup-xcode@v1\n        with:\n          xcode-version: '15.4'"
        job = _job_of(step, "run: cmake -B b", head="    runs-on: macos-14\n")
        self.assertEqual(job.versions, (("appleclang", ("15.4",)),))

    def test_a_version_given_by_a_variable_the_job_sets_is_read(self) -> None:
        head = "    runs-on: ubuntu-latest\n    env:\n      GCC_VER: '12'\n"
        job = _job_of("run: make CXX=g++-$GCC_VER", head=head)
        self.assertEqual((job.versions, job.unread), ((("gcc", ("12",)),), ()))

    def test_a_matrix_value_names_it_without_a_command_that_does(self) -> None:
        head = "    runs-on: ubuntu-latest\n    strategy:\n      matrix:\n        cxx: [g++-13]\n"
        self.assertEqual(_job_of("run: make", head=head).versions, (("gcc", ("13",)),))

    def test_a_matrix_entry_with_a_name_and_a_version_names_it(self) -> None:
        entries = "          - {name: gcc, version: 12}\n          - {name: clang, version: '16.0'}\n"
        entries += "          - {version: 17, name: clang}\n          - {name: gcc, os: linux, version: 13}\n"
        entries += "          - {name: clang, version: 18, cxx: clang++}\n"
        head = f"    runs-on: ubuntu-latest\n    strategy:\n      matrix:\n        compiler:\n{entries}"
        files = {
            **BUILDS,
            GITHUB: f"on: push\njobs:\n  build:\n{head}    steps:\n"
            "      - run: make CC=${{ matrix.compiler.name }}\n",
        }
        self.assertEqual(
            [each.versions for each in _view(files).jobs],
            [
                (("gcc", ("12",)),),
                (("clang", ("16.0",)),),
                (("clang", ("17",)),),
                (("gcc", ("13",)),),
                (("clang", ("18",)),),
            ],
        )

    def test_msvc_s_toolset_and_xcode_s_version_are_read(self) -> None:
        windows = "    runs-on: windows-latest\n"
        action = "uses: ilammy/msvc-dev-cmd@v1\n        with:\n          toolset: 14.38"
        self.assertEqual(_job_of(action, "run: cmake -B b", head=windows).versions, (("msvc", ("14.38",)),))
        host = _job_of("run: cmake -B b -G Ninja -T host=x64", head=windows)
        self.assertEqual(host.versions, (("msvc", ()),))
        mac = _job_of("run: sudo xcode-select -s /Applications/Xcode_15.4.app && make", head="    runs-on: macos-14\n")
        self.assertEqual(mac.versions, (("appleclang", ("15.4",)),))

    def test_a_setup_action_s_version_is_its_own_compiler_s_and_only_a_number(self) -> None:
        gcc = "uses: egor-tensin/setup-gcc@v1\n        with:\n          version: 12"
        both = _job_of(gcc, "run: make CC=gcc && make CC=clang")
        self.assertEqual(both.versions, (("clang", ()), ("gcc", ("12",))))
        for given in ("latest", "17.0-rc", "v17"):
            llvm = f"uses: KyleMayes/install-llvm-action@v2\n        with:\n          version: {given}"
            self.assertEqual(_job_of(llvm, "run: make CC=clang").versions, (("clang", ()),), given)

    def test_fortran_s_compiler_has_its_version_beside_the_c_compiler_s(self) -> None:
        files = {**BUILDS, "f.f90": "program p\nend program p\n"}
        workflow = "on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n"
        files[GITHUB] = workflow + "      - run: make CC=clang FC=gfortran-13\n"
        [job] = _view(files).jobs
        self.assertEqual((job.compilers, job.fortran), (("clang",), ("gcc",)))
        self.assertEqual(job.versions, (("clang", ()), ("gcc", ("13",))))

    def test_a_version_that_is_not_resolved_is_a_note_on_the_job(self) -> None:
        job = _job_of("run: make CC=gcc-$GCC_VERSION")
        self.assertEqual(job.versions, (("gcc", ()),))
        self.assertEqual(job.unread, ("the version of gcc: gcc-$GCC_VERSION is not resolved",))
        resolved = _job_of("run: make CC=gcc-13")
        self.assertEqual(resolved.unread, ())

    def test_a_name_is_matched_whole_with_what_follows_it(self) -> None:
        # Called as the module loads, so it is tested here too.
        found = _named_after(["g++", "gcc"], r"(\d+)").findall("gcc-12 g++@13 gcc:14 agcc-1 a-gcc-2 gcc 3 gxx-4")
        self.assertEqual(found, ["12", "13", "14"])

    def test_the_json_form_gives_each_compiler_its_versions(self) -> None:
        job = _job_of("run: make CC=gcc-12 FC=gfortran-12 && make CC=clang")
        self.assertEqual(job.as_dict()["versions"], {"clang": [], "gcc": ["12"]})
        self.assertEqual(api.JSON_FORMATS["ci-compilers"], "2")


if __name__ == "__main__":
    unittest.main()
