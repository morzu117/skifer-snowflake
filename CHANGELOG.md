# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added
- Plan 46.6: thin semantic runtime adapter with exact quoted SQL tests, 23 frozen SQL
  cases (20 compiled, 3 refused), AST quotation checks and an optional real-account
  parity test collected but skipped. README capability table derives from the core.
  No real Snowflake integration has been executed; no capability is Supported.
- Plan 46.6: injected Snowflake DB-API execution, catalog and publication contracts,
  quoted exact-case identifiers, name-checked append and explicit transactions.
  Fake-cursor protocol tests only; no execution against a Snowflake account.
  Append checks names only, not type equivalence. DDL auto-commits.

### Added
- Repository skeleton: MIT license, package layout, CI, CODEOWNERS.
