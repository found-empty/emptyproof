- **`dependency-updates` asks for an updater wherever one exists.** Bazel's `bazel_dep` and WORKSPACE rules and dev
  container features now want a Dependabot entry or a Renovate manager, as vcpkg, Conan and git submodules do. CPM,
  FetchContent, Meson wraps and a MODULE.bazel's overrides stay skipped, as no updater supports them, and are named
  beside what one does update ([#988](https://github.com/found-empty/emptyproof/issues/988)).
