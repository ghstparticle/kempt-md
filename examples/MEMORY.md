# Memory

Facts the agent learned while working in acme-api. One line each, newest
first. Durable facts stay until they stop being true. Anything tied to a
model or a temporary condition sits in a memory-rule block with an entry in
`model-rules.yaml`, so CI flags it when it expires.

## Durable

- 2026-12-09 Order totals are stored in integer cents. Never use floats for money.
- 2026-12-04 `make test` needs the `db` container healthy. `docker compose ps` shows it.
- 2026-11-30 Integration tests share one database. Tests that write must use `t.Cleanup` to truncate.
- 2026-11-22 The `orders.status` column is an enum. Adding a value needs a migration, not a code change.
- 2026-11-15 Release tags follow `vYYYY.MM.N`. CI builds the image from the tag.
- 2026-11-10 The team reviews pull requests in the morning, US Eastern. Open them before noon.

## Preferences

- Table-driven tests for anything with more than two cases.
- Error messages start lowercase and name the operation: `create order: ...`.
- Log fields are snake_case.

## Scoped and dated

<!-- memory-rule: staging-db-reset-window -->
- 2026-11-28 Staging resets its database nightly at 03:00 UTC. Do not run
  long migrations against staging between 02:30 and 03:30.
<!-- /memory-rule -->

<!-- memory-rule: opus-5-5-sqlc-regenerate -->
- 2026-12-08 After editing `queries/*.sql`, run `make sqlc` and commit the
  result. Do not patch files in `internal/db/gen/` by hand.
<!-- /memory-rule -->
