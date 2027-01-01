# The library API

`emptyproof.api` is emptyproof as a library, for the other Found Empty tools
([#975](https://github.com/found-empty/emptyproof/issues/975)). Everything outside this module is internal.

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
  builds with (and Fortran's), by family: versions are not given. `CiCompilers.as_dict()` is its JSON form (format
  `ci-compilers`, with a schema).
  - **`runner_default`** marks a job that names no compiler: it has its runner's, unless `unread` says one is set
    where it is not read.
  - **`unread`** says what of a job was not read, which may name other compilers: a command or a matrix, and a
    compiler set where it is not read (a file such as a CMake preset or toolchain file, a Meson machine file or a
    Conan profile; a variable, an image or a setup action's input with no value here).
  - **Not listed:** a job that is not seen to build or test the project, unless something of it was not read.
  - **`incomplete`** names what was not read that is no job's: jobs that could not be listed, and commands no
    listed job is known to run.
- **`render_silences(analysis, format) -> str`:** what `--silences --format text|markdown|json|html` prints.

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
