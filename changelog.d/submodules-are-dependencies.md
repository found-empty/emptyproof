- **A git submodule is a dependency pinned by its commit,** not committed third-party code: it passes, fails where
  CI runs `git submodule update --remote`, and `dependency-updates` asks for an updater that covers it (Dependabot
  `gitsubmodule`, Renovate `git-submodules`). Another owner's submodule is third-party code, not product
  ([#985](https://github.com/found-empty/emptyproof/issues/985)).
