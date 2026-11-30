# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Changed
- Plan 47.15: adopt the shared pipeline orchestration and connector conformance suite;
  Snowflake row fetching is bounded and closes its cursor, while platform `sfqid` values
  remain the only statement identifiers.
- The minimal connector now depends on `skifer-core[dialects]`; the governed semantic layer
  moves to the `semantic` extra and is imported only when requested.

### Fixed
- Refuse duplicate platform-returned column names in `fetch_rows` before reading rows,
  preventing silent value loss while preserving cursor closure.
- Plan 47.15: reject quoted relation-name payloads before any SQL emission and use the core
  parity normalizer. Refresh the generated capability table without promoting any capability.
  Skip row reads without a result set and preserve the exact-case integration sandbox.
- Plan 46.6 review: preserve caller SELECT identifier quotation; guard every publication
  against an open caller transaction before catalog preflight. Roll back on BEGIN,
  INSERT or COMMIT errors without masking the original exception; document uncertain
  commit outcomes. Keep missing query IDs as None, report actual table types and role
  visibility, and enforce cursor closure in protocol tests. Pin all 20 compiled SQL
  round trips and literal table-name escaping. No real-account execution.

### Added
- Plan 46.6 review: opt-in integration scenarios in a disposable schema for catalog,
  views, overwrite/append, caller transactions, rollback, query IDs and non-executing
  describe. Normalize both parity results in declared column order, including empty
  results; accept documented authenticator/private-key-file options. Link each README
  hypothesis to its prospective test and clarify the freeze check's untracked-file limit.
  Integration tests remain unexecuted against a real account.
- Plan 46.6: thin semantic runtime adapter with exact quoted SQL tests, 23 frozen SQL
  cases (20 compiled, 3 refused), AST quotation checks and an optional real-account
  parity test collected but skipped. README capability table derives from the core.
  No real Snowflake integration has been executed; no capability is Supported.
- Plan 46.6: injected Snowflake DB-API execution, catalog and publication contracts,
  quoted exact-case identifiers, name-checked append and explicit transactions.
  Fake-cursor protocol tests only; no execution against a Snowflake account.
  Append checks names only, not type equivalence. DDL auto-commits.

- Repository skeleton: MIT license, package layout, CI, CODEOWNERS.
