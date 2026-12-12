# kempt-md

Keep `CLAUDE.md`, `AGENTS.md`, and `MEMORY.md` kempt across model upgrades.

`kempt.py` is a registry-driven CI check that names every stale model
workaround in those files so you can delete it.

## The problem

Instruction files collect two kinds of lines. Project facts ("migrations are
append-only") stay true until the code changes. Model workarounds ("run the
full test suite, this model stops after unit tests") are true for one model
and wrong or wasteful for the next.

Nothing marks which is which. After an upgrade the old workarounds stay in
the prompt, cost tokens on every turn, and steer the new model against habits
it no longer has. Meanwhile the project facts drift apart between `CLAUDE.md`
and `AGENTS.md` because someone edits one file and forgets the other.

This repo gives each workaround an owner: a registry entry with the model it
targets, the evidence that justified it, a review date and a deletion
condition. When you retire a model, CI names every line to delete.

## Quickstart

Python 3.9 or newer. No dependencies. PyYAML is used if installed.

```console
$ python3 kempt.py --config model-rules.yaml --root examples --strict
ok    shared-invariants      CLAUDE.md == AGENTS.md == registry (5 invariants)
ok    retired-model-rules    6 markers, all on active models
ok    orphan-registry-rules  6 active registry entries, each with one marker
ok    stale-review-dates     next review 2027-02-01
ok    memory-cap             MEMORY.md 33/200 lines
ok    file-budgets           CLAUDE.md 49/200 lines, AGENTS.md 1718/32768 bytes

ok: 6 checks, 0 failed, 0 warned (strict)
```

Now upgrade Codex. Remove `gpt-6.1-sol` from `active_models` in
`model-rules.yaml` and run it again:

```console
$ python3 kempt.py --config model-rules.yaml --root examples
ok    shared-invariants      CLAUDE.md == AGENTS.md == registry (5 invariants)
FAIL  retired-model-rules    AGENTS.md:46 delete model-rule 'sol-no-silent-retry': gpt-6.1-sol is not an active model
ok    orphan-registry-rules  5 active registry entries, each with one marker
ok    stale-review-dates     next review 2027-02-01
ok    memory-cap             MEMORY.md 33/200 lines
ok    file-budgets           CLAUDE.md 49/200 lines, AGENTS.md 1718/32768 bytes

FAIL: 6 checks, 1 failed, 0 warned
```

Delete the marked block in `AGENTS.md` and its registry entry. CI goes green.

Review dates work the same way. Run with a future date to see what comes due:

```console
$ python3 kempt.py --root examples --today 2027-02-10
...
warn  stale-review-dates     'sol-no-silent-retry' (AGENTS.md) review was due 2027-02-01 (9d ago); delete when: Sol is retired or the flaky-test eval stops showing silent retries
...
ok: 6 checks, 0 failed, 1 warned
```

A past `review_after` warns and exits 0. Under `--strict` it fails. Either
re-test the workaround and push the date out, or delete it.

## How the markers work

`model-rules.yaml` is the source of truth. The instruction files carry
markers that point into it.

Shared invariants are project rules both harnesses must follow. They live in
the registry as a list and appear byte for byte in `CLAUDE.md` and
`AGENTS.md`:

```markdown
<!-- shared-invariants:start -->
- Run `make test` before saying a change is done. Paste the summary line.
- Never edit a file under `migrations/` that is already applied. Add a new one.
<!-- shared-invariants:end -->
```

Model rules wrap a workaround for one model. The ID must exist under
`model_rules` with `file` set to the file that holds it:

```markdown
<!-- model-rule: astra-full-test-run -->
- Run `make test`, not a single package.
<!-- /model-rule -->
```

```yaml
model_rules:
  - id: astra-full-test-run
    file: AGENTS.md
    model_id: gpt-6.3-astra
    added_at: 2026-12-05
    review_after: 2027-03-15
    evidence: "acme-api PR 418: declared done after unit tests, integration suite red"
    delete_when: "Astra runs the full suite unprompted on 10 of 10 eval tasks"
```

Memory rules do the same for `MEMORY.md`. Durable facts stay as plain lines.
Anything tied to a model or a temporary condition goes in a block, with
`model_id` optional:

```markdown
<!-- memory-rule: staging-db-reset-window -->
- 2026-11-28 Staging resets its database nightly at 03:00 UTC.
<!-- /memory-rule -->
```

## Checks

| Check | Fails when | Level |
|---|---|---|
| `shared-invariants` | the blocks in `CLAUDE.md` and `AGENTS.md` differ from each other or from the registry | fail |
| `retired-model-rules` | a marker or registry entry targets a model not in `active_models`, a marker ID is unknown, or a marker is malformed | fail |
| `orphan-registry-rules` | an active registry entry has no marker, sits in the wrong file, or appears twice | fail |
| `stale-review-dates` | today is past `review_after` | warn, fail with `--strict` |
| `memory-cap` | `MEMORY.md` exceeds `max_lines` (default 200) | fail |
| `file-budgets` | `CLAUDE.md` exceeds 200 lines, or `AGENTS.md` exceeds 32 KiB | warn / fail |

The `CLAUDE.md` budget is a size target, not a hard limit, so it warns. The
`MEMORY.md` cap matches the 200 lines Claude Code loads from auto memory at
session start. The 32 KiB figure is Codex's default `project_doc_max_bytes`;
text past it is never read, so that one always fails.

Exit codes: `0` pass, `1` a check failed, `2` the registry is malformed or
unreadable.

## Use it in your repo

Copy `kempt.py` and `model-rules.yaml` to the repo root:

```console
$ curl -fsSLO https://raw.githubusercontent.com/ghstparticle/kempt-md/main/kempt.py
$ curl -fsSLO https://raw.githubusercontent.com/ghstparticle/kempt-md/main/model-rules.yaml
$ chmod +x kempt.py
```

Replace the example entries with your own, wrap your workarounds in markers,
and add:

```yaml
# .github/workflows/kempt.yml
name: kempt
on: [push, pull_request]
permissions:
  contents: read
jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - run: python3 kempt.py --strict
```

`--root` defaults to `.` and `--config` to `model-rules.yaml`, so a repo with
the three files at its root needs no flags.

## Writing good entries

- `evidence` names a specific failure: a PR, an eval run, a transcript. "Model
  is sloppy" is not evidence.
- `delete_when` is a test you can run, not a feeling.
- `review_after` is close. Three months is plenty; models ship faster than that.
- If a rule applies to every model, it is a shared invariant. Move it.

## Files

```
model-rules.yaml              registry
kempt.py                      the check, stdlib only
test_kempt.py                 unittest suite
examples/                     golden CLAUDE.md, AGENTS.md, MEMORY.md for a sample Go API
.github/workflows/            CI for this repo
```

## License

MIT
