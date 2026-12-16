"""Tests for kempt.py. Run: python3 -m unittest test_kempt.py -v"""
import datetime as dt
import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import kempt

HERE = Path(__file__).resolve().parent
TODAY = dt.date(2026, 12, 16)


class Repo:
    """A throwaway copy of the golden registry and examples."""

    def __init__(self):
        self.dir = Path(tempfile.mkdtemp())
        shutil.copy(HERE / "model-rules.yaml", self.dir / "model-rules.yaml")
        shutil.copytree(HERE / "examples", self.dir / "examples")

    def path(self, name):
        return self.dir / ("model-rules.yaml" if name == "registry" else f"examples/{name}")

    def edit(self, name, old, new):
        p = self.path(name)
        text = p.read_text()
        assert old in text, f"{old!r} not in {name}"
        p.write_text(text.replace(old, new, 1))

    def append(self, name, text):
        with self.path(name).open("a") as f:
            f.write(text)

    def run(self, today=TODAY, strict=False, topology=None):
        out = io.StringIO()
        code = kempt.run(self.path("registry"), self.dir / "examples", today, strict, out, topology=topology)
        return code, out.getvalue()

    def cleanup(self):
        shutil.rmtree(self.dir)


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()

    def tearDown(self):
        self.repo.cleanup()

    def assertFails(self, check, needle, **kw):
        code, out = self.repo.run(**kw)
        self.assertEqual(code, 1, out)
        lines = [l for l in out.splitlines() if l.startswith("FAIL ") and check in l]
        self.assertTrue(any(needle in l for l in lines), f"no FAIL {check} line with {needle!r}:\n{out}")
        return out

    def test_golden_examples_pass_strict(self):
        code, out = self.repo.run(strict=True)
        self.assertEqual(code, 0, out)
        self.assertIn("CLAUDE.md == AGENTS.md == GEMINI.md == registry (5 invariants)", out)
        self.assertIn("ok: 8 checks, 0 failed, 0 warned (strict)", out)
        self.assertFalse([l for l in out.splitlines() if l.startswith(("warn", "FAIL"))], out)

    def test_cli_golden_exit_zero(self):
        proc = subprocess.run([sys.executable, str(HERE / "kempt.py"),
                               "--config", str(HERE / "model-rules.yaml"),
                               "--root", str(HERE / "examples"), "--today", "2026-12-16", "--strict"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_backward_compatible_without_topology_tiers_gemini(self):
        # Legacy model-rules.yaml without GEMINI.md, role_topology, or review_tiers runs 6 checks.
        (self.repo.dir / "examples" / "GEMINI.md").unlink()
        reg = self.repo.path("registry")
        text = reg.read_text()
        text = text.replace("  gemini: [gemini-4-neon-high]\n", "")
        text = text[:text.index("  - id: neon-high-verify-handler-errors")] + text[text.index("memory_rules:"):]
        text = text[:text.index("# Role-to-model routing.")]
        reg.write_text(text)

        code, out = self.repo.run(strict=True)
        self.assertEqual(code, 0, out)
        self.assertIn("CLAUDE.md == AGENTS.md == registry (5 invariants)", out)
        self.assertIn("ok: 6 checks, 0 failed, 0 warned (strict)", out)
        self.assertNotIn("role-topology", out)
        self.assertNotIn("review-tiers", out)

    def test_shared_invariant_drift_fails(self):
        self.repo.edit("AGENTS.md", "under 400 changed lines", "under 600 changed lines")
        out = self.assertFails("shared-invariants", "differ at block line 5")
        self.assertIn("AGENTS.md shared block does not match", out)

    def test_gemini_shared_invariant_drift_fails(self):
        self.repo.edit("GEMINI.md", "under 400 changed lines", "under 600 changed lines")
        out = self.assertFails("shared-invariants", "CLAUDE.md and GEMINI.md shared blocks differ at block line 5")
        self.assertIn("GEMINI.md shared block does not match", out)

    def test_shared_block_missing_fails(self):
        self.repo.edit("CLAUDE.md", kempt.SHARED_END, "")
        self.assertFails("shared-invariants", "CLAUDE.md needs exactly one")

    def test_registry_invariant_change_fails_all_files(self):
        self.repo.edit("registry", "Split larger work.", "Split bigger work.")
        out = self.assertFails("shared-invariants", "CLAUDE.md shared block does not match")
        self.assertIn("AGENTS.md shared block does not match", out)
        self.assertIn("GEMINI.md shared block does not match", out)

    def test_gemini_referenced_but_missing_fails(self):
        (self.repo.dir / "examples" / "GEMINI.md").unlink()
        out = self.assertFails("shared-invariants", "GEMINI.md not found")
        self.assertIn("'neon-high-verify-handler-errors' is in the registry", out)

    def test_retired_model_names_rule_to_delete(self):
        # Upgrade: gpt-6.1-sol leaves the active list.
        self.repo.edit("registry", "codex: [gpt-6.1-sol, gpt-6.3-astra]", "codex: [gpt-6.3-astra]")
        out = self.assertFails("retired-model-rules", "delete model-rule 'sol-no-silent-retry'")
        self.assertIn("AGENTS.md:", out)
        self.assertIn("gpt-6.1-sol is not an active model", out)
        self.assertNotIn("orphan-registry-rules  'sol-no-silent-retry'", out)

    def test_gemini_retired_model_flags_rule_and_topology(self):
        self.repo.edit("registry", "gemini: [gemini-4-neon-high]", "gemini: [gemini-5-neon]")
        out = self.assertFails("retired-model-rules", "delete model-rule 'neon-high-verify-handler-errors'")
        self.assertIn("GEMINI.md:", out)
        self.assertIn("FAIL  role-topology", out)
        self.assertIn("role 'coding' fallback references inactive model 'gemini-4-neon-high'", out)
        self.assertIn("role 'secondary_review' references inactive model 'gemini-4-neon-high'", out)

    def test_legacy_model_rule_fails(self):
        reg = self.repo.path("registry")
        text = reg.read_text().replace("memory_rules:", (
            "  - id: sonnet-4-0-short-answers\n"
            "    file: CLAUDE.md\n"
            "    model_id: claude-sonnet-4-0\n"
            "    added_at: 2025-06-01\n"
            "    review_after: 2027-06-01\n"
            "    evidence: \"old eval\"\n"
            "    delete_when: \"model retired\"\n\n"
            "memory_rules:"), 1)
        reg.write_text(text)
        self.repo.append("CLAUDE.md", "\n<!-- model-rule: sonnet-4-0-short-answers -->\n"
                                      "- Keep answers short.\n<!-- /model-rule -->\n")
        self.assertFails("retired-model-rules", "delete model-rule 'sonnet-4-0-short-answers'")

    def test_retired_rule_without_marker_flags_registry(self):
        self.repo.edit("registry", "codex: [gpt-6.1-sol, gpt-6.3-astra]", "codex: [gpt-6.3-astra]")
        p = self.repo.path("AGENTS.md")
        text = p.read_text()
        p.write_text(text[:text.index("\n<!-- model-rule: sol-no-silent-retry -->")] + "\n")
        self.assertFails("retired-model-rules", "model-rules.yaml: delete entry 'sol-no-silent-retry'")

    def test_memory_rule_on_retired_model_fails(self):
        self.repo.edit("registry", "claude: [claude-opus-5-5]", "claude: [claude-opus-6]")
        out = self.assertFails("retired-model-rules", "MEMORY.md:")
        self.assertIn("delete memory-rule 'opus-5-5-sqlc-regenerate'", out)
        self.assertIn("delete model-rule 'opus-5-5-no-speculative-subagents'", out)

    def test_unknown_marker_fails(self):
        self.repo.append("AGENTS.md", "\n<!-- model-rule: gpt-5-2-terse -->\n- x\n<!-- /model-rule -->\n")
        self.assertFails("retired-model-rules", "'gpt-5-2-terse' is not in the registry")

    def test_unclosed_marker_fails(self):
        self.repo.append("CLAUDE.md", "\n<!-- model-rule: opus-5-5-extra -->\n- x\n")
        self.assertFails("retired-model-rules", "is never closed")

    def test_memory_marker_in_claude_md_fails(self):
        self.repo.append("CLAUDE.md", "\n<!-- memory-rule: staging-db-reset-window -->\n- x\n"
                                      "<!-- /memory-rule -->\n")
        out = self.assertFails("retired-model-rules", "does not belong in CLAUDE.md")
        self.assertIn("is declared for MEMORY.md", out)

    def test_orphan_registry_rule_fails(self):
        self.repo.edit("CLAUDE.md", "<!-- model-rule: opus-5-5-read-before-migrate -->", "")
        out = self.assertFails("orphan-registry-rules", "'opus-5-5-read-before-migrate' is in the registry")
        self.assertIn("closing marker with no open rule", out)

    def test_rule_in_wrong_file_fails(self):
        self.repo.edit("registry", "id: astra-full-test-run\n    file: AGENTS.md",
                       "id: astra-full-test-run\n    file: CLAUDE.md")
        self.assertFails("orphan-registry-rules", "AGENTS.md:")

    def test_duplicate_marker_fails(self):
        self.repo.append("AGENTS.md", "\n<!-- model-rule: astra-full-test-run -->\n- x\n<!-- /model-rule -->\n")
        self.assertFails("orphan-registry-rules", "has 2 markers")

    def test_stale_review_warns_by_default(self):
        code, out = self.repo.run(today=dt.date(2027, 2, 10))
        self.assertEqual(code, 0, out)
        self.assertIn("warn  stale-review-dates     'sol-no-silent-retry' (AGENTS.md) review was due 2027-02-01", out)
        self.assertIn("1 warned", out)

    def test_stale_review_fails_strict(self):
        out = self.assertFails("stale-review-dates", "'sol-no-silent-retry'",
                               today=dt.date(2027, 2, 10), strict=True)
        self.assertNotIn("staging-db-reset-window", out)

    def test_expired_memory_entry_fails_strict(self):
        out = self.assertFails("stale-review-dates", "'staging-db-reset-window' (MEMORY.md)",
                               today=dt.date(2027, 2, 20), strict=True)
        self.assertIn("delete when: Staging moves to per-branch databases", out)

    def test_stale_role_topology_review_after_warns_and_fails_strict(self):
        code, out = self.repo.run(today=dt.date(2027, 3, 18))
        self.assertEqual(code, 0, out)
        self.assertIn("warn  stale-review-dates     'role_topology' (model-rules.yaml) review was due 2027-03-15", out)
        self.assertFails("stale-review-dates", "'role_topology' (model-rules.yaml) review was due 2027-03-15",
                         today=dt.date(2027, 3, 18), strict=True)

    def test_memory_over_cap_fails(self):
        self.repo.append("MEMORY.md", "".join(f"- 2026-12-12 filler fact {i}\n" for i in range(200)))
        self.assertFails("memory-cap", "MEMORY.md is 233 lines (max 200)")

    def test_memory_cap_is_configurable(self):
        self.repo.edit("registry", "max_lines: 200", "max_lines: 20")
        self.assertFails("memory-cap", "(max 20)")

    def test_claude_md_over_200_lines_warns_then_fails_strict(self):
        self.repo.append("CLAUDE.md", "".join(f"- filler {i}\n" for i in range(160)))
        code, out = self.repo.run()
        self.assertEqual(code, 0, out)
        self.assertIn("warn  file-budgets", out)
        self.assertFails("file-budgets", "CLAUDE.md is 209 lines", strict=True)

    def test_gemini_md_over_200_lines_warns_then_fails_strict(self):
        self.repo.append("GEMINI.md", "".join(f"- filler {i}\n" for i in range(170)))
        code, out = self.repo.run()
        self.assertEqual(code, 0, out)
        self.assertIn("warn  file-budgets", out)
        self.assertFails("file-budgets", "GEMINI.md is 213 lines", strict=True)

    def test_agents_md_over_32k_fails(self):
        self.repo.append("AGENTS.md", "x" * 33000 + "\n")
        self.assertFails("file-budgets", "Codex ignores text past 32768")

    def test_role_topology_retired_primary_model_fails(self):
        self.repo.edit("registry", "models: [gpt-6.3-astra]", "models: [gpt-5.0-retired]")
        self.assertFails("role-topology", "role 'visual_design' references inactive model 'gpt-5.0-retired'")

    def test_role_topology_retired_fallback_model_fails(self):
        self.repo.edit(
            "registry",
            "      models: [gemini-4-neon-high]",
            "      models: [gemini-3-retired]",
        )
        self.assertFails("role-topology", "role 'coding' fallback references inactive model 'gemini-3-retired'")

    def test_role_topology_duplicate_role_fails(self):
        self.repo.edit(
            "registry",
            "    - role: visual_design",
            "    - role: coding",
        )
        self.assertFails("role-topology", "duplicate role 'coding'")

    def test_role_topology_empty_models_fails(self):
        self.repo.edit("registry", "models: [gpt-6.3-astra]", "models: []")
        self.assertFails("role-topology", "role 'visual_design' has an empty models list")

    def test_role_topology_opposite_family_needs_two_families(self):
        self.repo.edit(
            "registry",
            "models: [claude-opus-5-5, gemini-4-neon-high]",
            "models: [claude-opus-5-5]",
        )
        self.assertFails("role-topology", "opposite_family: true but only 1 active family (claude); need at least 2")

    def test_review_tiers_invalid_thresholds_fail(self):
        self.repo.edit("registry", "tier0_max_lines: 25", "tier0_max_lines: -1")
        self.assertFails("review-tiers", "tier0_max_lines must be an integer >= 0")

    def test_review_tiers_tier2_must_exceed_tier0(self):
        self.repo.edit("registry", "tier2_min_lines: 300", "tier2_min_lines: 25")
        self.assertFails("review-tiers", "tier2_min_lines (25) must be greater than tier0_max_lines (25)")

    def test_backward_compatible_with_unmanaged_plain_gemini_md(self):
        # Old b4d4eef-shape config (claude + codex only) must ignore an unrelated plain GEMINI.md.
        reg = self.repo.path("registry")
        text = reg.read_text()
        text = text.replace("  gemini: [gemini-4-neon-high]\n", "")
        text = text[:text.index("  - id: neon-high-verify-handler-errors")] + text[text.index("memory_rules:"):]
        text = text[:text.index("# Role-to-model routing.")]
        reg.write_text(text)
        (self.repo.dir / "examples" / "GEMINI.md").write_text("# Unmanaged personal notes\n\nNo markers here.\n")

        code, out = self.repo.run(strict=True)
        self.assertEqual(code, 0, out)
        self.assertIn("CLAUDE.md == AGENTS.md == registry (5 invariants)", out)
        self.assertIn("ok: 6 checks, 0 failed, 0 warned (strict)", out)

    def test_review_tiers_empty_path_list_fails(self):
        self.repo.edit(
            "registry",
            "  high_risk_paths:\n    - migrations/\n    - internal/auth/\n    - .github/workflows/\n"
            "    - infra/\n    - security/\n    - CLAUDE.md\n    - AGENTS.md\n    - GEMINI.md\n"
            "    - model-rules.yaml\n    - kempt.py\n    - route.py\n",
            "  high_risk_paths: []\n",
        )
        self.assertFails("review-tiers", "review_tiers.high_risk_paths must be a non-empty list")

    def test_separate_topology_file_supported(self):
        reg = self.repo.path("registry")
        full = reg.read_text()
        split_at = full.index("# Role-to-model routing.")
        reg.write_text(full[:split_at])
        topo = self.repo.dir / "model-topology.yaml"
        topo.write_text(full[split_at:])

        code, out = self.repo.run(strict=True, topology=topo)
        self.assertEqual(code, 0, out)
        self.assertIn("ok: 8 checks, 0 failed, 0 warned (strict)", out)

        # Retiring a model in active_models catches stale model in separate topology file too.
        topo.write_text(topo.read_text().replace("gpt-6.3-astra", "gpt-5.0-retired"))
        self.assertFails("role-topology", "role 'visual_design' references inactive model 'gpt-5.0-retired'", topology=topo)

    def test_mismatched_close_marker_fails(self):
        self.repo.append("CLAUDE.md", "\n<!-- model-rule: opus-5-5-extra -->\n- x\n<!-- /memory-rule -->\n")
        self.assertFails("retired-model-rules", "closed by /memory-rule")

    def assertConfigError(self, needle):
        with self.assertRaises(kempt.ConfigError) as ctx:
            self.repo.run()
        self.assertIn(needle, str(ctx.exception))

    def test_non_dict_model_rule_is_config_error(self):
        self.repo.edit("registry", "model_rules:\n", "model_rules:\n  - just-a-string\n")
        self.assertConfigError("model_rules[0] must be a mapping")

    def test_non_dict_memory_entry_is_config_error(self):
        self.repo.edit("registry", "  entries:\n", "  entries:\n    - just-a-string\n")
        self.assertConfigError("memory_rules.entries[0] must be a mapping")

    def test_non_dict_memory_rules_is_config_error(self):
        reg = self.repo.path("registry")
        text = reg.read_text()
        reg.write_text(text[:text.index("memory_rules:")] + "memory_rules: [MEMORY.md]\n")
        self.assertConfigError("memory_rules must be a mapping")

    def test_memory_file_parent_escape_rejected(self):
        self.repo.edit("registry", "file: MEMORY.md", "file: ../MEMORY.md")
        self.assertConfigError("relative path inside --root")

    def test_memory_file_absolute_rejected(self):
        self.repo.edit("registry", "file: MEMORY.md", "file: /tmp/MEMORY.md")
        self.assertConfigError("relative path inside --root")

    def test_memory_file_symlink_escape_rejected(self):
        outside = self.repo.dir / "outside"
        outside.mkdir()
        (self.repo.dir / "examples" / "notes").symlink_to(outside)
        self.repo.edit("registry", "file: MEMORY.md", "file: notes/MEMORY.md")
        self.assertConfigError("resolves outside --root")

    def test_bad_config_exits_2(self):
        self.repo.edit("registry", "schema_version: 1", "schema_version: 2")
        with mock.patch("sys.stderr", new=io.StringIO()) as err:
            code = kempt.main(["--config", str(self.repo.path("registry")), "--root", str(self.repo.dir / "examples")])
        self.assertEqual(code, 2)
        self.assertIn("schema_version must be 1", err.getvalue())

    def test_prog_name_hides_local_paths(self):
        proc = subprocess.run([sys.executable, str(HERE / "kempt.py"), "--unknown-flag"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage: kempt.py", proc.stderr)
        self.assertNotIn(str(HERE), proc.stderr)


class YamlSubsetTests(unittest.TestCase):
    def test_golden_registry_without_pyyaml(self):
        with mock.patch.dict(sys.modules, {"yaml": None}):
            cfg = kempt.load_config(HERE / "model-rules.yaml")
        self.assertEqual(cfg["active"], {"claude-opus-5-5", "gpt-6.1-sol", "gpt-6.3-astra", "gemini-4-neon-high"})
        self.assertEqual(cfg["model_family"]["gemini-4-neon-high"], "gemini")
        self.assertEqual(len(cfg["rules"]), 5)
        self.assertEqual(cfg["memory"]["max_lines"], 200)
        self.assertEqual(cfg["rules"]["astra-full-test-run"]["review_after"], dt.date(2027, 3, 15))
        self.assertEqual(cfg["role_topology"]["review_after"], dt.date(2027, 3, 15))
        self.assertEqual(len(cfg["role_topology"]["roles"]), 4)
        self.assertEqual(cfg["role_topology"]["roles"][0]["fallback"]["models"], ["gemini-4-neon-high"])
        self.assertTrue(cfg["role_topology"]["roles"][3]["opposite_family"])
        self.assertEqual(cfg["review_tiers"]["tier0_max_lines"], 25)
        self.assertEqual(cfg["review_tiers"]["tier2_min_lines"], 300)
        self.assertIn("*.md", cfg["review_tiers"]["doc_and_test_globs"])

    def test_golden_run_without_pyyaml(self):
        repo = Repo()
        try:
            with mock.patch.dict(sys.modules, {"yaml": None}):
                code, out = repo.run(strict=True)
            self.assertEqual(code, 0, out)
            self.assertIn("ok: 8 checks, 0 failed, 0 warned (strict)", out)
        finally:
            repo.cleanup()

    def test_subset_matches_pyyaml(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        text = (HERE / "model-rules.yaml").read_text()
        self.assertEqual(kempt.parse_yaml_subset(text), kempt._normalize(yaml.safe_load(text)))

    def test_scalars_and_comments(self):
        data = kempt.parse_yaml_subset(
            "a: 1  # trailing\n"
            "b: \"has # hash: and colon\"\n"
            "c: 'it''s'\n"
            "d: [x, y]\n"
            "e:\n"
            "  - k: v\n"
            "    n: 2\n"
            "  - plain\n"
            "f:\n"
            "- same-indent\n"
            "g: true\n"
            "h: false\n"
            "i: {}\n"
            "j: []\n")
        self.assertEqual(data, {"a": 1, "b": "has # hash: and colon", "c": "it's", "d": ["x", "y"],
                                "e": [{"k": "v", "n": 2}, "plain"], "f": ["same-indent"], "g": True,
                                "h": False, "i": {}, "j": []})

    EDGE_CASES = (
        'a: "keep \\"#tag\\" intact"  # comment\n'
        "b: 'it''s #1'  # comment\n"
        'c: ["a, b", "c"]\n'
        "d: ['x, y', z]\n"
        "role_topology:\n"
        "  review_after: 2027-03-15\n"
        "  roles:\n"
        "    - role: coding\n"
        "      opposite_family: false\n"
        "      models:\n"
        "        - claude-opus-5-5\n"
        "      fallback:\n"
        '        when: "quota exhausted"\n'
        "        models:\n"
        "          - gemini-4-neon-high\n")

    def test_escaped_quotes_keep_hash(self):
        data = kempt.parse_yaml_subset(self.EDGE_CASES)
        self.assertEqual(data["a"], 'keep "#tag" intact')
        self.assertEqual(data["b"], "it's #1")

    def test_flow_list_respects_quoted_commas(self):
        data = kempt.parse_yaml_subset(self.EDGE_CASES)
        self.assertEqual(data["c"], ["a, b", "c"])
        self.assertEqual(data["d"], ["x, y", "z"])

    def test_edge_cases_match_pyyaml(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        self.assertEqual(kempt.parse_yaml_subset(self.EDGE_CASES), kempt._normalize(yaml.safe_load(self.EDGE_CASES)))

    def test_subset_rejects_bad_indent(self):
        with self.assertRaises(kempt.ConfigError):
            kempt.parse_yaml_subset("a: 1\n   b: 2\n")
        with self.assertRaises(kempt.ConfigError):
            kempt.parse_yaml_subset("a: 1\na: 2\n")

    def test_duplicate_keys_rejected_in_both_parsers(self):
        dup_yaml = (
            "role_topology:\n"
            "  roles:\n"
            "    - role: secondary_review\n"
            "      opposite_family: true\n"
            "      opposite_family: false\n"
        )
        with self.assertRaises(kempt.ConfigError) as ctx_sub:
            kempt.parse_yaml_subset(dup_yaml)
        self.assertIn("duplicate key 'opposite_family'", str(ctx_sub.exception))
        with self.assertRaises(kempt.ConfigError) as ctx_load:
            kempt.load_yaml(dup_yaml)
        self.assertIn("duplicate key 'opposite_family'", str(ctx_load.exception))

    def test_subset_trailing_comma_and_empty_flow_item(self):
        data = kempt.parse_yaml_subset("a: [x, y,]\nb: ['a, b', c,]\n")
        self.assertEqual(data, {"a": ["x", "y"], "b": ["a, b", "c"]})
        with self.assertRaises(kempt.ConfigError):
            kempt.parse_yaml_subset("a: [x, , y]\n")
        with self.assertRaises(kempt.ConfigError):
            kempt.parse_yaml_subset("a: [,]\n")

    def test_subset_leading_zero_numbers_and_bom_doc_marker(self):
        sample = "\ufeff---\nzero: 0\nneg_zero: -0\nleading: 08\npos: 42\nneg: -7\n"
        data = kempt.parse_yaml_subset(sample)
        self.assertEqual(data, {"zero": 0, "neg_zero": 0, "leading": "08", "pos": 42, "neg": -7})
        self.assertEqual(kempt.parse_yaml_subset("---\n"), {})
        try:
            import yaml
        except ImportError:
            return
        self.assertEqual(data, kempt.load_yaml(sample))
        self.assertEqual(kempt.load_yaml("---\n"), {})

    def test_subset_rejects_unquoted_alias_star(self):
        with self.assertRaises(kempt.ConfigError):
            kempt.parse_yaml_subset("glob: *.md\n")
        with self.assertRaises(kempt.ConfigError):
            kempt.parse_yaml_subset("globs:\n  - *.md\n")


if __name__ == "__main__":
    unittest.main()
