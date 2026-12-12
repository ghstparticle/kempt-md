# acme-api

Go HTTP API for the Acme order service. Postgres 16, shipped as one container.

## Commands

- `make test` runs unit and integration tests. Start the database first: `docker compose up -d db`.
- `make lint` runs golangci-lint with the repo config.
- `make sqlc` regenerates `internal/db/gen/` from `queries/*.sql`.
- `make migrate-new name=<slug>` scaffolds a migration.

## Layout

- `cmd/api/` is the entrypoint. Wiring only.
- `internal/orders/` holds domain logic and its tests.
- `internal/http/` holds handlers.
- `internal/db/gen/` is generated. Edit the SQL, then run `make sqlc`.
- `migrations/` is append-only.

## Project rules

<!-- shared-invariants:start -->
- Run `make test` before saying a change is done. Paste the summary line.
- Never edit a file under `migrations/` that is already applied. Add a new one.
- Handlers in `internal/http/` parse and respond. Business rules live in `internal/orders/`.
- Secrets come from the environment. Never write a key, token or password to a file.
- Keep pull requests under 400 changed lines. Split larger work.
<!-- shared-invariants:end -->

## Working style

- Read the failing test before changing code it covers.
- Prefer one focused commit per logical change.
- When a request is ambiguous, ask one specific question, then proceed.

## Model-scoped workarounds

These exist because of one model's habits. Each has an entry in
`model-rules.yaml` with a review date and a deletion condition.

<!-- model-rule: opus-5-5-no-speculative-subagents -->
- Do lookups yourself when they take fewer than five tool calls. Spawn a
  subagent only for independent work that runs in parallel.
<!-- /model-rule -->

<!-- model-rule: opus-5-5-read-before-migrate -->
- Before writing a migration, read the latest file in `migrations/` and the
  matching table in `internal/db/schema.sql`. Do not infer columns from names.
<!-- /model-rule -->
