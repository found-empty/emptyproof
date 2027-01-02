# Usage

`emptyproof --help` lists every option; these are the ones most runs need. To act on a report: [Fixing
findings](fixing.md).

## Requirements

- Python 3.12+, [PyYAML](https://pyyaml.org/) 6.0+ and [pathspec](https://github.com/cpburnz/python-pathspec) 0.12+
  (`python3-yaml`, `python3-pathspec` on Ubuntu). A checkout then runs as `python3 -m emptyproof <path>`.
- Optional: [rich](https://github.com/Textualize/rich) 13.0+ for the console report (`emptyproof[pretty]`),
  [textual](https://github.com/Textualize/textual) for the TUI (`[tui]`; `[all]` for both).

## What you see

| View | How | Shows |
| --- | --- | --- |
| Console report | on a terminal, with rich | the score, what was detected, "About the project" (shown, never judged: the README's badges, ...), the results by category, where points are lost, the next steps, then the notes |
| Plain text | CI logs, or without rich | the detection, then one `[STATUS] check: message` line per check, then the notes |
| HTML report | `--html FILE` | one self-contained file: all of the above, a matrix of checks by language, a view per language, and a searchable browser of every fact read |
| TUI | `--tui`, with textual | the same as a tree |

Every report, JSON and Markdown included, ends with **Notes**: each observation that changes no status and no score,
with its check, place and file (#686). They are why a check does not apply, what CI read only heuristically, what a
combination could also run, and what the project could also use.

## Options

`emptyproof --help` describes each option. By task:

| To | Use |
| --- | --- |
| choose the output | `--format`, `--html`, `--tui`, `--score`, `--verbose`, `--color` |
| learn about the checks | `--explain CHECK`, `--list`, `--support-matrix` |
| choose what is judged | `--only`, `--skip`, `--exclude`, `--auxiliary`, `--primary`, `--local-checks`, `--max-file-size`, `--allow-official-tags` |
| gate CI | `--strict`, `--require`, `--require-tier`, `--min-completeness` ([gates](score.md#gates)); `--compare`, `--no-regression` ([since an earlier score](score.md#since-an-earlier-score)) |
| choose what is read | `--allow-unknown`, `--plugin-dir` ([plugins](plugins.md)) |
| see the validator's own view | `--map`, `--facts`, `--answers` ([the architecture](architecture.md)) |
| see what the project silences | `--silences` ([silences](#silences)) |

What `--help` leaves out:

- **Product and auxiliary code.** Every source outside vendored directories is the product's, however few its files,
  except a language written only in tests, labelled `(tests only)`. `--auxiliary` code is still judged, labelled
  `(auxiliary: tooling)`, and weighs half in the score; its FAIL is a FAIL. `--require-tier core` decides the exit by
  product code alone.
- **The repository file,** `.emptyproof.toml`, is where the project names its auxiliary code, test data and
  vendored code: exact files or directories, each with a reason (for vendored code, its upstream), no wildcards. Test
  data and vendored code are not judged; vendored code counts as committed third-party code. The report, the ledger and
  the score list every entry; `--auxiliary`, `--primary` and `--exclude` are for trying things, marked as given on the
  command line, and `--compare` refuses runs whose lists differ. Code elsewhere is product, even another project's:
  "About the project" names the sources whose header names only copyright holders the root license does not, to name
  vendored if they are (a bundled Catch2 amalgamation). A licence text's own notice (the GPL's Free Software
  Foundation) names no holder of the project's.

  ```toml
  [auxiliary]
  "tools/gen" = "code generator run by hand"
  [test-data]
  "doc/data/messages" = "rule examples, deliberately bad"
  [vendored]
  "lib/models/dav.js" = "copy of tsdav 2.0.3"
  ```

- **Without CI**, the local checks are read as the pipeline: the script `--local-checks` names, else each of `check.sh`,
  `check`, `check.ps1` or `check.py` (at the root or in `scripts/`, `tools/` or `bin/`), a `check` target of make or
  just, a `check` script of `package.json` or `composer.json`, and pre-commit's hooks. What they run runs only by
  hand, so each gate it would be fails on the by-hand rung, naming the run.
- **Unknown answers.** An answer that depends on something unread is `UNKNOWN`: a gap in the validator, not a finding
  about the project. `--allow-unknown` judges by what could be read. A manifest or task file that does not parse is
  unknown, never empty: its tasks, scripts and test command may be what CI runs.
- **Other repositories' workflows and actions** are not read: a job that calls another repository's reusable
  workflow, or only an action the validator does not know, is unknown.
- **Exit codes:** `0` everything passed, `1` a check failed or is unknown, `2` usage error, `3` a score floor
  (`--require`, `--min-completeness`) was missed, whether or not a check also failed.
- **Same output every run.** Two runs of one commit print the same bytes in every format: no timings, clock or
  absolute paths. Timings show only in the progress on stderr and in the TUI. The progress shows only on a
  terminal: each finished stage with rich, and one plain line without it or with `--color never`.

## Silences

`--silences` lists every way the project silences its own checks, with what each one reaches
([#974](https://github.com/found-empty/emptyproof/issues/974)). It runs no check and gives no score. It takes
`--format`, `--exclude`, `--auxiliary` and `--primary`; `--html FILE` also writes its page to a file.

- **Configuration first**, since one line there silences many files: rules a tool's settings turn off, and compiler
  warnings a build file or a CI command line turns off. Each lists the files it reaches with their line counts: a
  tool's every file, the files its paths match, or the files of the targets a build option applies to.
- **Inline markers**, by tool: how many, how many turn everything off or give no reason, how many in a thousand
  lines of their languages, and each reason with its places.
- **CI**: commands and steps whose failure can't fail their job, and test runs that select no test. A command that
  only runs late (after merge, by hand) is not one: its failure still fails its run.
- **Totals by role**, so silenced test code doesn't hide in the product's numbers. A file's lines count once. Code
  `--auxiliary` or `--primary` names is under `auxiliary`; silences that reach no file are under `no file`.

- **Not read**: each file or CI job the tool could not read. A silence written there is not listed, so a report
  with anything here does not show that there are no more.

What it does not work out:

- **A region or an item.** A marker that opens a region (`NOLINTBEGIN`, `#pragma ... push`) or sits on a function
  or item (`#[allow]`) counts as its own line. One that covers the rest of its file (`# fmt: off` never turned back
  on) counts from its line to the end.
- **Some reaches.** A compiler warning a CI command line turns off, a build option whose targets aren't known, and
  a setting that names code and no path (mutant_strain `arid`, cargo-mutants `exclude_re`) say their reach is not
  worked out.
- **Some lines.** A marker for the whole file (`# ruff: noqa`) has no line. A setting's line is the first line of
  code naming its rule under the setting's key; it has none where the rule is not written out.

Lines are a file's physical lines, not only its code.

## JSON outputs

Every JSON output (`--format json`, `--map`, `--facts`, `--answers`, and `--list`, `--support-matrix` or `--silences`
with `--format json`) is an envelope naming its format and version, `{"format": "results", "version": "11", "results":
[...]}`, with a JSON Schema in `emptyproof/schemas`. In `results`, each check, place and next step has a stable `id`,
and each detail the `file` and `line` it is about ([Ids and locations](architecture.md#ids-and-locations)); `about`
holds what is shown without being judged.
