# kempt-md

`kempt-md` keeps `CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, `MEMORY.md`, and multi-model routing clean across model upgrades. Every model workaround and role assignment gets an owner, evidence, and expiry date in `model-rules.yaml`, enforced by zero-dependency Python scripts (`kempt.py` and `route.py`, Python 3.9+). Do not copy the sample topology or rules from this repo; your agent should audit your own session logs first and derive your registry from observed behavior.

## Quickstart

Paste this line into your coding agent:

```text
Read https://raw.githubusercontent.com/ghstparticle/kempt-md/main/AGENT_QUICKSTART.md and set up kempt-md in this repo.
```

[`AGENT_QUICKSTART.md`](AGENT_QUICKSTART.md) walks the agent through the 3-slice third-model session audit, `model-rules.yaml` generation, marker wiring, `route.py`, and CI, so you do not need to read the rest of this file.

---

## Reference

### CLI commands

PyYAML is used if installed; otherwise a built-in stdlib parser handles the documented YAML subset used by `model-rules.yaml`. Both tools accept `--topology <path>` if you keep `role_topology` and `review_tiers` in a separate file.

```console
# Validate instruction files, markers, budgets, role_topology, and review_tiers
python3 kempt.py --config model-rules.yaml --root examples --strict

# Preview upcoming review_after expirations
python3 kempt.py --config model-rules.yaml --root examples --today 2027-02-10

# Resolve a role (falls back automatically when primaries are excluded)
python3 route.py --config model-rules.yaml --role coding --json
python3 route.py --config model-rules.yaml --role coding --exclude claude-opus-5-5 --json

# Enforce an opposite-family reviewer (accepts model ID or family; halts with exit 1 if none left)
python3 route.py --config model-rules.yaml --role secondary_review --implementer claude-opus-5-5 --json

# Classify a git diff into Tier 0/1/2 and pick its opposite-family reviewer
# Uses git diff --numstat -z -M <sha>...HEAD -- on a clean tree (or pass --allow-dirty / --numstat-file)
python3 route.py --config model-rules.yaml --classify-diff --base main --implementer claude-opus-5-5 --json
printf '1\t0\tmigrations/004_add_index.sql\n' | python3 route.py --config model-rules.yaml --classify-diff --numstat-file - --implementer claude-opus-5-5 --json
```

**Review tiers (`--classify-diff`):**
- **Tier 0 (`skip`, 0 rounds):** counted lines `<= tier0_max_lines`, all changed files match `doc_and_test_globs`, zero `high_risk_paths`.
- **Tier 1 (`focused`, up to 2 rounds):** everything else below `tier2_min_lines` with zero `high_risk_paths`, including doc/test-only diffs above `tier0_max_lines`.
- **Tier 2 (`deep_adversarial`, up to 3 rounds):** counted lines `>= tier2_min_lines` or any file (including renames) touching `high_risk_paths`. Lockfiles and data fixtures in `uncounted_paths` do not inflate line count; code files and code-to-fixture renames stay counted.

### Marker syntax

Shared invariants appear byte for byte in `CLAUDE.md`, `AGENTS.md`, and `GEMINI.md` (checked when `model_rules` references `GEMINI.md`, or when `active_models` declares `gemini` and `GEMINI.md` exists under `--root`):

```markdown
<!-- shared-invariants:start -->
- Run `make test` before saying a change is done. Paste the summary line.
<!-- shared-invariants:end -->
```

Model-scoped workarounds (`CLAUDE.md`, `AGENTS.md`, `GEMINI.md`) and dated or model-scoped memory entries (`MEMORY.md`):

```markdown
<!-- model-rule: astra-full-test-run -->
- Run `make test`, not a single package.
<!-- /model-rule -->

<!-- memory-rule: staging-db-reset-window -->
- 2026-11-28 Staging resets its database nightly at 03:00 UTC.
<!-- /memory-rule -->
```

Two-harness repos that omit `GEMINI.md`, `role_topology`, and `review_tiers` run only the original six checks.

### Checks

| Check | Fails when | Level |
|---|---|---|
| `shared-invariants` | `CLAUDE.md`, `AGENTS.md`, and `GEMINI.md` (when opted in) differ from each other or the registry | fail |
| `retired-model-rules` | a marker or entry targets a model not in `active_models`, a marker ID is unknown, or markers are malformed | fail |
| `orphan-registry-rules` | an active registry entry has no marker, sits in the wrong file, or appears twice | fail |
| `stale-review-dates` | today is past `review_after` on a rule, memory entry, or `role_topology` | warn / fail (`--strict`) |
| `memory-cap` | `MEMORY.md` exceeds `max_lines` (default 200) | fail |
| `file-budgets` | `CLAUDE.md` or `GEMINI.md` exceeds 200 lines, or `AGENTS.md` exceeds 32 KiB | warn / fail |
| `role-topology` | (if present) inactive model in `models`/`fallback`, duplicate or empty role, or `opposite_family: true` with `< 2` active families | fail |
| `review-tiers` | (if present) `tier0_max_lines < 0`, `tier2_min_lines <= tier0_max_lines`, or any path list is empty | fail |

### Exit codes

- `kempt.py`: `0` pass, `1` check failed, `2` bad config or usage.
- `route.py`: `0` routed/classified, `1` no eligible model remains (halt), `2` bad config, dirty tree, empty live diff, or bad usage.

### CI snippet

```yaml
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

### Files

```
AGENT_QUICKSTART.md   self-contained agent playbook (3-slice audit + setup + retirement loop)
model-rules.yaml      sample registry (invariants, rules, role_topology, review_tiers)
kempt.py              registry and marker check, stdlib only
route.py              role router and diff-tier classifier, stdlib only
test_kempt.py         unittest suite for kempt.py
test_route.py         unittest suite for route.py
examples/             golden CLAUDE.md, AGENTS.md, GEMINI.md, MEMORY.md for a sample Go API
.github/workflows/    CI matrix (Python 3.9 and 3.13, stdlib and PyYAML)
```

### License

MIT
