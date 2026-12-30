- **`dependency-management` judges how each fetched dependency is pinned,** on the scale `action-pinning` has: a
  full commit SHA, an archive with its content hash or a lockfile passes; a tag, an abbreviated commit or an archive
  without a hash warns; a branch, a "latest" archive or no pin fails; a pin through a variable nothing sets is
  unknown. It reaches CPM, FetchContent, Meson wraps, fpm, Bazel repository rules (and `bazel_dep` with
  `MODULE.bazel.lock`), git and URL dependencies in Cargo, npm, pip and Go, pre-commit `rev:` and dev container
  features. Each dependency is a line: the worst sets the status, the mean fills the slot. A project that pinned
  by tag and passed now warns ([#985](https://github.com/found-empty/emptyproof/issues/985)).
