- **A whole file's `# ruff: noqa: RULE` is read.** `# ruff: noqa: F401` and `# flake8: noqa: F401` are suppressions of
  the rules they name for ruff; for flake8, which reads no codes there, the line skips the whole file
  ([#1024](https://github.com/found-empty/emptyproof/issues/1024)).
