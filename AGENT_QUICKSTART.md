# Agent Quickstart

This guide is for an AI coding agent setting up `kempt-md` in a repository.

Do not copy the sample `model-rules.yaml` topology or workarounds from this repo
verbatim. Those entries belong to a sample Go API (`acme-api`) and another set
of model habits. Derive the target repo's registry from real session evidence
first, then wire `kempt.py`, `route.py`, instruction markers, and CI.

## Step 1: Run a 3-slice behavioral audit

Audit the user's real coding-agent session transcripts before writing any rules.

**Use an independent third model family as the judge.** Never ask a model to
grade its own transcripts or its own family's transcripts. If the user runs
Claude and Codex, judge with Gemini. If the user runs Claude and Gemini, judge
with Codex.

Ask the user where their local session logs live if they are not already known
(for example, Claude Code, Codex, or Gemini CLI transcript directories), then
sample three slices:

1. **Slice 1 — Hard interrupts, aborts, and sharp pushbacks.**
   Pull 10–15 sessions where the user interrupted a run, reverted changes, or
   corrected the agent sharply. This is the highest signal per token for
   autonomy boundaries, ignored instructions, and broken premises.
2. **Slice 2 — Long multi-compaction sessions.**
   Pull 10–15 extended sessions where context compacted one or more times. Look
   for goal drift, post-compaction amnesia, and repeated patching loops that
   fail to fix the root cause.
3. **Slice 3 — Random everyday sessions.**
   Pull 15–20 ordinary sessions sampled at random across recent weeks. Look for
   instruction bloat, skipped verification steps, tool misuse, and recurring
   style friction that never caused a blowup.

Group excerpts by model ID and pass them to the independent judge model with
this prompt:

```text
You are auditing coding-agent transcripts from three slices:
1. Hard interrupts and user pushbacks
2. Long multi-compaction sessions
3. Random everyday sessions

For each model ID present in the transcripts:
- List recurring failure modes observed at least twice, citing the exact
  session ID or date for each occurrence.
- Separate repository-wide facts that every model needs (shared invariants)
  from habits specific to one model ID (model-scoped workarounds).
- For each model-scoped workaround, propose a concrete, testable deletion
  condition (`delete_when`) that would prove the habit is gone after a model
  upgrade.
- Summarize which engineering roles each model handled cleanly versus where
  it repeatedly failed (coding, framing/synthesis, visual design, code review).
- Flag any instruction lines currently in CLAUDE.md, AGENTS.md, GEMINI.md, or
  MEMORY.md that never triggered or contradict observed behavior.

Output plain structured markdown. Do not invent failures not supported by the
transcripts.
```

## Step 2: Derive `model-rules.yaml` from audit evidence

Create `model-rules.yaml` at the target repo root (with `schema_version: 1`).
Every section must reflect the target repo and the Step 1 audit:

1. **`active_models`**: list only the model IDs the team actively runs today,
   grouped by family (for example `claude`, `codex`, `gemini`).
2. **`shared_invariants`**: durable project rules every harness must follow
   (test commands, migration rules, architecture boundaries, secrets hygiene,
   PR size limits). Keep this short. Never put a one-model workaround here.
3. **`model_rules`**: add an entry only when the Step 1 audit produced concrete
   evidence for a specific `model_id`. Fill every required field:
   - `id`: short kebab-case identifier
   - `file`: `CLAUDE.md`, `AGENTS.md`, or `GEMINI.md`
   - `model_id`: exact model ID from `active_models`
   - `added_at`: today's `YYYY-MM-DD`
   - `review_after`: `YYYY-MM-DD` at most 90 days out
   - `evidence`: exact PR, eval run, or session ID from the audit
   - `delete_when`: concrete check that proves the rule can be removed
4. **`memory_rules`**: point `file` at the repo's memory file (default
   `MEMORY.md`), set `max_lines` (default `200`), and register any temporary
   or model-scoped entries with `added_at`, `review_after`, and `delete_when`
   (plus `model_id` if tied to one model).
5. **`role_topology`**: assign engineering roles based on the audit findings,
   not guesswork:
   - Set `review_after` so routing choices expire on the next model cycle.
   - Define each role with `role`, `covers`, `models`, optional `fallback`
     (`when` and `models`), optional `never` guardrails, and
     `opposite_family: true` on review roles.
   - Ensure every `opposite_family: true` role spans at least two distinct
     active families in `active_models`.
6. **`review_tiers`**: tailor the sliding review gate to the target repo:
   - `tier0_max_lines`: maximum counted lines for doc/test-only changes that
     skip external review (for example `25`).
   - `tier2_min_lines`: minimum counted lines for deep adversarial review (for
     example `300`).
   - `high_risk_paths`: directories and critical files in this repo where even
     a 1-line diff requires Tier 2 review (for example database migrations, auth,
     CI workflows, infrastructure, security policies, `CLAUDE.md`, `AGENTS.md`,
     `GEMINI.md`, `model-rules.yaml`, `kempt.py`, `route.py`).
   - `uncounted_paths`: lockfiles and generated data fixtures that should not
     inflate line count (code files and code-to-fixture renames remain counted).
   - `doc_and_test_globs`: file globs eligible for Tier 0 when paired with zero
     high-risk paths (for example `"*.md"`, `"*_test.go"`, `"test_*.py"`,
     `"*.test.ts"`).

If the team prefers a separate topology file, put `role_topology` and
`review_tiers` in `model-topology.yaml` and pass `--topology model-topology.yaml`
to `kempt.py` and `route.py`.

## Step 3: Wire files, scripts, markers, and CI

1. Fetch `kempt.py` and `route.py` into the target repo root and mark them
   executable (Python 3.9+, zero runtime dependencies):
   ```console
   $ curl -fsSLO https://raw.githubusercontent.com/ghstparticle/kempt-md/main/kempt.py
   $ curl -fsSLO https://raw.githubusercontent.com/ghstparticle/kempt-md/main/route.py
   $ chmod +x kempt.py route.py
   ```
2. Update `CLAUDE.md`, `AGENTS.md`, and `GEMINI.md` (include `GEMINI.md` if the
   team runs a Gemini harness; `kempt.py` checks it when `model_rules`
   references it or when `active_models` declares `gemini` and `GEMINI.md`
   exists under `--root`):
   - Place the exact `shared_invariants` lines (each prefixed with `- `)
     between `<!-- shared-invariants:start -->` and
     `<!-- shared-invariants:end -->`.
   - Wrap each model-scoped workaround in
     `<!-- model-rule: <id> -->` ... `<!-- /model-rule -->`.
3. Update `MEMORY.md` (if used): keep durable facts as plain lines and wrap
   temporary or model-scoped entries in
   `<!-- memory-rule: <id> -->` ... `<!-- /memory-rule -->`.
4. Add a CI workflow step running `python3 kempt.py --strict` on push and pull
   request.
5. Wire `route.py` into your team's agent launch scripts, review hooks, or CI:
   - Resolve a role (with automatic fallback when a primary is excluded):
     `python3 route.py --config model-rules.yaml --role coding --json`
   - Enforce an opposite-family reviewer:
     `python3 route.py --config model-rules.yaml --role secondary_review --implementer <model-or-family> --json`
   - Classify a branch diff and select its reviewer in one call:
     `python3 route.py --config model-rules.yaml --classify-diff --base main --implementer <model-or-family> --json`
6. Verify everything before reporting done (on a clean committed branch, or
   pass `--numstat-file` / `--allow-dirty` for `--classify-diff`):
   ```console
   $ python3 kempt.py --config model-rules.yaml --root . --strict
   $ python3 route.py --config model-rules.yaml --role coding --json
   $ python3 route.py --config model-rules.yaml --role secondary_review --implementer <primary-model> --json
   $ python3 route.py --config model-rules.yaml --classify-diff --base main --implementer <primary-model> --json
   ```
   Every command must exit `0` and produce the expected models and tier.

## Step 4: Upgrade and retirement loop

Run this loop whenever a model is upgraded, retired, or hits `review_after`:

1. **Retire or replace the model in `active_models`** inside `model-rules.yaml`.
2. **Run `python3 kempt.py --strict`.** It prints every `model-rule`,
   `memory-rule`, and `role_topology` entry that still points at the retired
   model, and flags any `opposite_family: true` role left with fewer than two
   active families.
3. **Delete dead workarounds** from `CLAUDE.md`, `AGENTS.md`, `GEMINI.md`,
   `MEMORY.md`, and `model-rules.yaml`. Do not carry a retired model's
   workaround forward to its successor without fresh audit evidence.
4. **Update `role_topology`** to active models and refresh
   `role_topology.review_after`.
5. **Handle expired `review_after` dates**: check each entry's `delete_when`
   condition (or re-run a quick slice audit). Delete rules that no longer hold;
   push `review_after` out only when current evidence still supports the rule.
6. **Re-run `python3 kempt.py --strict`** until CI is green.
