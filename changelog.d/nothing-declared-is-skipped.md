- **A project that declares no dependencies skips `dependency-management`:** it passed before, while
  `dependency-audit` and `dependency-updates` skipped. The three now share one answer, and a manifest that could not
  be read is unknown for `dependency-updates` too ([#984](https://github.com/found-empty/emptyproof/issues/984)).
