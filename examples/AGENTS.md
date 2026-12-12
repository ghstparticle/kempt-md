# acme-api

Go HTTP API for the Acme order service. Postgres 16, shipped as one container.

## Setup and checks

- Install tools: `make tools`.
- Start the database: `docker compose up -d db`.
- Full check before any handoff: `make lint && make test`.
- Regenerate query code after editing `queries/*.sql`: `make sqlc`.

## Layout

- `cmd/api/` is the entrypoint. Wiring only.
- `internal/orders/` holds domain logic and its tests.
- `internal/http/` holds handlers.
- `internal/db/gen/` is generated. Never edit it by hand.
- `migrations/` is append-only.

## Project rules

<!-- shared-invariants:start -->
- Run `make test` before saying a change is done. Paste the summary line.
- Never edit a file under `migrations/` that is already applied. Add a new one.
- Handlers in `internal/http/` parse and respond. Business rules live in `internal/orders/`.
- Secrets come from the environment. Never write a key, token or password to a file.
- Keep pull requests under 400 changed lines. Split larger work.
<!-- shared-invariants:end -->

## Pull requests

- Title format: `orders: <what changed>`.
- Body: what changed, why, and the `make test` summary line.
- Link the issue the change closes.

## Model-scoped workarounds

These exist because of one model's habits. Each has an entry in
`model-rules.yaml` with a review date and a deletion condition.

<!-- model-rule: astra-full-test-run -->
- Run `make test`, not a single package. A green unit run is not done while
  the integration suite has not run.
<!-- /model-rule -->

<!-- model-rule: sol-no-silent-retry -->
- When a test or call is flaky, report it with the failing output. Do not add
  retries, sleeps or longer timeouts to make it pass.
<!-- /model-rule -->
