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

- Check existing handlers in `internal/http/` before introducing a new response shape.
- Keep diffs scoped to the requested change.

## Model-scoped workarounds

These exist because of one model's habits. Each has an entry in
`model-rules.yaml` with a review date and a deletion condition.

<!-- model-rule: neon-high-verify-handler-errors -->
- Check `internal/http/errors.go` when adding or editing a handler. Map domain
  sentinel errors to 4xx status codes instead of letting them fall through to 500.
<!-- /model-rule -->
