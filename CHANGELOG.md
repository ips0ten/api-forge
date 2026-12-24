# Changelog

## [Unreleased]

- Presentation/CLI: API Forge is presented as a real, working tool, not a
  demo. The documented database command is now `init` (starter sample data);
  `sample`/`demo` remain hidden backward-compatible aliases.

- Credit ledger: append-only hash-chained entries where `earn` requires a
  real verifiable event (official reward/referral/marketplace, verified
  savings, or official balance) with evidence, rule, and idempotency key;
  balances, low-budget alerts, routing advice, CLI and HTTP endpoints.
  No synthetic credit or limit bypass.
- Hardening: request-body size limit, generic internal errors, base64 BLOB
  JSON values, boolean round-tripping, stricter PUT replacement semantics,
  and friendly invalid environment-variable errors.

- SQLite: close database connections after each operation or starter setup,
  including error paths, while retaining transaction commit/rollback behavior.

- Live schema refresh without server restart, with configurable cache TTL and
  regression test for a new table and column appearing in API/OpenAPI.
- Connector guide, contributor tracks, prepared contributor issue drafts,
  GitHub issue/PR templates, and Python CI workflow.
- Claude Code-first direction: Claude Code integration and evidenced Claude Code/provider
  credits are the priority contributor tracks. No official Claude Code/Anthropic
  connector or real Claude Code credits are claimed yet.
- Secondary generic cloud deployment path: Dockerfile, Compose example,
  environment-variable configuration, healthcheck, and OpenAPI consumption
  guide.

## [0.1.0] - 2026-12-09

- Initial local MVP.
- Connector registry and connector interface.
- Real SQLite schema scanner for tables, columns, types, primary keys, and foreign keys.
- OpenAPI 3.1 generation from the scanned schema.
- Real stdlib HTTP server with CRUD, health, and OpenAPI endpoints.
- CLI commands: `init`, `scan`, `openapi`, and `serve`.
- Automated tests for scanning, OpenAPI generation, service validation, and real HTTP CRUD.
