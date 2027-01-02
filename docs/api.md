# The library API

`emptyproof.api` is emptyproof as a library, for the other Found Empty tools
([#975](https://github.com/found-empty/emptyproof/issues/975)). Everything outside this module is internal. The
package is typed (`py.typed`), so a type checker reads these signatures from an installed copy.

```python
from emptyproof import api

analysis = api.analyse("path/to/project", exclude=["build"])
for check in api.results(analysis).checks:
    print(check.check, check.status, check.message)
score = api.score(analysis)
print(api.render(analysis, "markdown", scored=True))
```

## Stability

- **Provisional before 1.0.** A minor release may change the API. When it changes a JSON form, it bumps that form's
  version (`Results.version`, `Score.version`), as the CLI's JSON output does. Semantic versioning starts at 1.0.
- **The score version is separate:** results can score differently in any release, and `Score.version` says so.
- **Not in the API:** `--facts`, `--map`, `--answers` and the TUI work on the internal models, and can change at any
  time.

## Functions

- **`analyse(path, **options) -> Analysis`:** the whole extraction and every check, once. It takes the CLI's options:
  `exclude`, `auxiliary`, `primary`, `only`, `skip`, `plugin_dirs`, `allow_unknown`, `allow_official_tags`,
  `max_file_size`, `local_checks`, `fetch`, `scored`, and `progress`, which is sent each stage and check as it starts
  and ends. It reads the project's `.emptyproof.toml` as the CLI does.
- **`progress(stream, plain=False)`:** a context manager giving what `analyse`'s `progress` takes: on a terminal it
  shows the stage or check under way as `emptyproof` does, as one plain line without rich or with `plain`; elsewhere it
  gives None. For a view of your own, **`under_way(event, plain=False) -> str | None`** is what a stage or check that
  starts is doing and **`finished(event) -> str | None`** a finished stage's line, both in rich's markup (`plain`:
  without).
- **`results(analysis) -> Results`:** each check's result and its places. `Results.as_dict()` is `--format json`
  without the score.
- **`score(analysis) -> Score | None`:** the percent, whether every check was judged, and the summary line.
  `Score.as_dict()` is the JSON score section. It's None when the analysis wasn't scored or extraction failed.
- **`render(analysis, format, *, scored=False) -> str`:** the report as `--format text|markdown|json|html` prints it,
  without colour; `scored=True` adds the score, as `--score` does.

- **`silences(analysis) -> Silences`:** every way the project silences its own checks, one `Silence` record each
  with the files it reaches, the `Total`s by role, and `incomplete`: what was not read, where a silence would not
  be listed. `Silences.as_dict()` is `--silences --format json`.
- **`silence_counts(silences) -> SilenceCounts`:** the silences counted by category and tool, each a
  `SilenceCount`, for a ratchet. `SilenceCounts.as_dict()` is its JSON form (format `silence-counts`, with a
  schema): a baseline file.
  - **`read_silence_counts(text)`** reads that JSON back. It refuses (`UsageError`) anything its schema does,
    another version, and a category and tool counted twice.
  - **`compare_silence_counts(baseline, now) -> SilenceChanges`** names each count that rose and each that fell,
    as a `Changed`. Each is compared alone, and one the baseline lacks counts from 0.
  - **`lower_silence_counts(baseline, now)`** is the baseline with what fell lowered and nothing raised.
  - **`incomplete`** is what was not read, whose silences are not counted. Where `now` has some, a fall is not
    known, so do not lower the baseline; where the baseline has some, a rise is not known.
- **`code_roles(analysis) -> CodeRoles`:** each source file as a `CodeRole`: its role (`product`, `test`, `example`,
  `docs`, `tooling`, `benchmark`, `ci`, `template`, `vendored`) and what tells it, whether the report counts it as
  auxiliary and what names it so, and for generated code whether an outside generator or the project's own wrote
  it. `CodeRoles.as_dict()` is its JSON form (format `code-roles`, with a schema).
  - **Generated code** is told by a header in the file's first lines, in the forms
    `policy/generated_headers.toml` lists. `generated` is empty where none is recognised, which is not proof the
    file is hand-written; vendored code is not looked at. A generator that is neither known nor a path of the
    project's code is `unknown`, with a note in the file's `unread`; so is one named by an import path.
  - **`incomplete`** names the code whose files are not listed: test data, excluded paths, what a build generates,
    and files no ecosystem reads.
- **`ci_compilers(analysis) -> CiCompilers`:** each CI job that builds the project, one for each combination of its
  matrix, as a `JobCompilers`: where it is written, its OS, its matrix values, and the C and C++ compilers it
  builds with (and Fortran's), by family. `CiCompilers.as_dict()` is its JSON form (format `ci-compilers`, with a
  schema).
  - **`versions`** gives each of those compilers the versions the job names for it: in a command or package
    (`g++-13`, `llvm@18`), a matrix value or entry (`{name: gcc, version: 12}`), a setup action's input, an
    image's tag (`gcc:13`), Visual Studio's year or toolset, Xcode's version for Apple Clang. None named means
    the version is not known: a runner's default changes over time, so none is taken for it. How a version is
    written is `policy/ci_compilers.toml`.
    - Every version the job names is listed (`g++-11` in its environment and `g++-12` installed give both):
      which of them a build uses is not decided.
    - `llvm-17` names LLVM's tools, not Clang, and a package that only has the name in it (`g++-13-multilib`)
      names none.
  - **`runner_default`** marks a job that names no compiler: it has its runner's, unless `unread` says one is set
    where it is not read.
  - **`unread`** says what of a job was not read, which may name other compilers: a command or a matrix, and a
    compiler set where it is not read (a file such as a CMake preset or toolchain file, a Meson machine file or a
    Conan profile; a variable, an image or a setup action's input with no value here), and a version given by a
    value that is not resolved (`gcc-$VERSION`).
  - **Not listed:** a job that is not seen to build or test the project, unless something of it was not read.
  - **`incomplete`** names what was not read that is no job's: jobs that could not be listed, and commands no
    listed job is known to run.
- **`warning_settings(analysis) -> WarningSettings`:** each warning flag the builds set, as a `WarningSetting`:
  the flag as written, where it is set, and the builds it applies to. `WarningSettings.as_dict()` is its JSON form
  (format `warning-settings`, with a schema).
  - **In a build file** (`source` `build-file`): its `target` (none: every target of the file and those below),
    the `targets` the build applies it to, and the `compilers`, `platforms`, `configurations` and `languages` it
    applies to, each empty for any. `requires` names the switches that must hold for it; whether they hold is
    not decided. Meson's `warning_level` and `werror` are listed as the flags they pass.
  - **In CI** (`source` `ci`): its `job`, with the job's OS and the compilers it builds with (GCC and the like
    where it names none: `ci_compilers` says which jobs those are). Only jobs that build compiled code are read,
    and only what reaches a compiler:
    - a compiler's own arguments (`g++ -Wall`);
    - the flags a build tool is handed (`make CFLAGS=-Wall`, `./configure CFLAGS=…`, CMake's
      `-DCMAKE_CXX_FLAGS=…`, Meson's `-Dcpp_args=…`, Bazel's `--copt=…`);
    - a build tool's setting that stands for flags, as the flags it passes each compiler:
      `-DCMAKE_COMPILE_WARNING_AS_ERROR=ON` and Meson's `--werror` are `-Werror` (`/WX` for MSVC), and Meson's
      `-Dwarning_level=3` is `-Wall -Wextra -Wpedantic`. One turned off (`-Dwerror=false`) passes no flag and
      is not listed;
    - `CFLAGS`, `CXXFLAGS` and `CPPFLAGS` in the job's environment, on the job's line, and in a step's, once, on
      the line of the first command that has them.

    Another program's `-W…` or `-w` is its own (`cmake -Wno-dev`, `ninja -w dupbuild=err`, `echo CFLAGS=-Wall`).
    `languages` is the language whose builds take the flag where the way it is handed says so (`CFLAGS`,
    `-DCMAKE_CXX_FLAGS=…`). `compilers` are the job's: a job that builds with several does not say which of them
    a flag is for.
  - **What counts as a warning flag**, and which programs build, is `policy/warning_settings.toml`: `-W…`, `-w`,
    `-pedantic`, and MSVC's `/W4`, `/Wall`, `/WX`, `/w`, `/wd4996` and the like. The linker's (`-Wl,`) are not.
  - **`unread`** says what of a setting is not known: an option that is not resolved (`${FLAGS}`), which may be
    any flag, and targets that are not worked out.
  - **`incomplete`** names what was not read that may set a flag: a build file's settings (not a tool's own,
    such as a linter's), what CI runs, and the files CI hands a build that are not read for flags (a CMake
    toolchain file or cache script, a Meson machine file, a Conan profile). A CMake preset's own flags are
    listed; a preset CI uses is named here because a toolchain file it names is not read.
  - **Not followed:** a flag is listed where it is set. One a later command takes out again
    (`string(REPLACE …)`, `list(REMOVE_ITEM …)`) is still listed, and a CMake `include()` of a path that is not
    resolved is not said.
- **`warnings_as_errors(analysis) -> WarningsAsErrors`:** the warnings-as-errors question's answers, one
  `CompilerErrors` for each compiler CI builds each unit's code of a language with, and one for a build-file
  format the question is asked of (CMake's own `-Werror=dev`). `WarningsAsErrors.as_dict()` is its JSON form
  (format `warnings-as-errors`, with a schema).
  - **`enforced`** is `yes` where a flag that makes warnings errors is found, with the flags and where each is set
    in `by`; else `no`, with the flags that would in `missing`, or `unknown` where something not read may hold
    one (`unread`).
  - **Narrower than the check**, which finds a flag anywhere in CI, or behind a switch some CI build turns on,
    for every compiler. `enforced` is `unknown`, with why in `unread`, where:
    - CI builds the language with several compilers and the flag is not seen to be this one's. It is this
      one's where a build file sets it behind no switch, or where a job that builds with this compiler alone
      has it, as the check reads CI, or turns on the CMake option it is behind (or leaves on an `option()` whose
      default is given once, for every build, and set by no preset). A flag of a preset, or of a job that builds with
      several compilers, is not seen to be;
    - a flag that makes every warning a warning again (`-Wno-error`, `/WX-`) is set for the compiler too;
    - a job that builds with the compiler turns the build's own setting off
      (`-DCMAKE_COMPILE_WARNING_AS_ERROR=OFF`, Meson's `-Dwerror=false`), whatever set the flag that was found.
  - **As the check:** where CI builds with one compiler its answer is given as it is, and a flag CI hands one
    language's builds (`CFLAGS=-Werror`) counts for the unit's other languages too.
  - **`compiler`** is none for a language with no compilers to tell apart (Python), and GCC where CI names no
    compiler, as the check judges.
  - **`exempt`** names the warnings a `-Wno-error=` keeps from failing a build of that compiler and language
    somewhere, from `warning_settings`, which says where. MSVC's `/wd` turns a warning off; it is not listed.
  - **`switched_off`** names the flags found behind a switch no CI build sets.
  - **`incomplete`** is `WarningSettings.incomplete`.
- **`render_silences(analysis, format) -> str`:** what `--silences --format text|markdown|json|html` prints.
- **`silence_lines(place) -> tuple[str, ...]`:** one `Silence` by itself, then the lines under it: a
  configuration or CI one as that report words it, an inline one in the same words for its one place (the report
  groups those by tool); for an `Unread`, what it is and what it may hide. It is for views that show them one at a
  time.

Nothing extracts again after `analyse`: the other functions read the same analysis.

## Errors

- **`UsageError`** (a `ValueError`): an option `analyse` can't use. An unknown check, a plugin that won't load, a
  refused `.emptyproof.toml`, a path that isn't a directory, or a missing dependency.
- **`ExtractionError`** is never raised: `Analysis.error` holds it, every check is UNKNOWN and there's no score, as in
  the CLI's report.

## Network and threads

- **The network** is used only with `fetch=True`, to fetch the workflows and actions CI names from other repositories.
- **Not thread-safe:** caches and the condition registry are shared across a process, so run one analysis at a time.

## Views

`silences`, `code_roles` and `ci_compilers` are the first views of what emptyproof read. The others (warning
settings, warnings as errors) are added one at a time:
[#991](https://github.com/found-empty/emptyproof/issues/991) and
[#992](https://github.com/found-empty/emptyproof/issues/992).
