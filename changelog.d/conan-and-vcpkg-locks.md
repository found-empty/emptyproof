- **Conan's and vcpkg's locks count.** `conan.lock` locks a Conan recipe, and a `builtin-baseline` (or a baseline in
  `vcpkg-configuration.json`) locks a vcpkg manifest; without one, `dependency-management` says the dependencies are
  declared but not locked. A Conan reference without its recipe revision is a version on the pin scale, which the
  lockfile settles ([#986](https://github.com/found-empty/emptyproof/issues/986)).
