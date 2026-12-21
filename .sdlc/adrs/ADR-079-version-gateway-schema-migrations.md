# ADR-079: Version Gateway schema migrations

## Status

Implemented

## Date

2026-12-01

## Context

Gateway startup and test reset replay the same schema checks. A deployment has
no record of completed upgrades, and multiple Gateway processes can attempt
the same PostgreSQL DDL at startup. Existing PostgreSQL installations must
retain their project and scan data when they adopt migration tracking.

## Decision

Gateway records completed upgrades in the PostgreSQL `apme_schema_migrations`
table. Application startup bootstraps missing model tables, applies pending
upgrades in version order, and records each version in the same transaction as
its changes. A PostgreSQL transaction advisory lock serializes this work within
the selected schema. Version 1 runs the existing compatibility upgrades so
previously created PostgreSQL databases can adopt the ledger in place. A
Gateway refuses startup when the recorded migration history is incompatible
with the versions it supports.

## Alternatives Considered

### Repeat schema inspection at startup

This retains the current startup path and requires no ledger. Each release must
keep all inspection and backfill steps safe to run on every restart. It provides
no durable record of which upgrades were applied.

### Use Alembic with a deployment migration job

Alembic brings revision tooling and a separate upgrade command. The Gateway
currently initializes its own schema in every deployment mode. A separate job
would require changes to those deployment paths and the operator. The in-process
ledger fits the existing application lifecycle and transaction model.

## Consequences

- The Gateway can inspect applied versions, and concurrent startups serialize
  schema work.
- The first start after an upgrade can wait for PostgreSQL DDL and data changes.
- Test reset recreates both application tables and migration records.

## Implementation Notes

Append new versions to `apme_gateway.db.migrations` in increasing order. Keep
published versions stable. Migration callbacks must handle an existing schema
and a fresh schema already bootstrapped from current SQLAlchemy metadata. Test
upgrades against representative pre-change PostgreSQL rows.

A pre-ledger schema can lack columns added before the ledger was introduced.
Repair recorded histories by appending a version with conditional column
additions rather than editing version 1.

When a repository URL normalization change affects stored values, add a
migration to recompute them so indexed lookups use the new values immediately.
Project lookups repair stale rows introduced by writes outside the Gateway
API.

## Related Decisions

- [ADR-029](ADR-029-web-gateway-architecture.md) defines Gateway-owned PostgreSQL persistence.

## Revision History

| Date | Author | Change |
|------|--------|--------|
| 2026-12-01 | APME contributors | Record and implement versioned PostgreSQL upgrades. |
| 2026-12-19 | Agent | Append version 3 to add missing `projects` SCM columns (F6). |
