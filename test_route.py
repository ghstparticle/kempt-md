"""Tests for route.py. Run: python3 -m unittest test_route.py -v"""
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import kempt
import route

HERE = Path(__file__).resolve().parent
GOLDEN_CONFIG = HERE / "model-rules.yaml"


def run_cli(*args):
    out = io.StringIO()
    err = io.StringIO()
    code = route.main(list(args), stream=out, err_stream=err)
    return code, out.getvalue(), err.getvalue()


class RoleRoutingTests(unittest.TestCase):
    def test_primary_model_selected(self):
        code, out, err = run_cli("--config", str(GOLDEN_CONFIG), "--role", "coding", "--json")
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(data["role"], "coding")
        self.assertEqual(data["model"], "claude-opus-5-5")
        self.assertEqual(data["family"], "claude")
        self.assertEqual(data["source"], "primary")
        self.assertFalse(data["fallback_used"])

    def test_fallback_model_when_primary_excluded(self):
        code, out, err = run_cli(
            "--config", str(GOLDEN_CONFIG),
            "--role", "coding",
            "--exclude", "claude-opus-5-5",
            "--json",
        )
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(data["model"], "gemini-4-neon-high")
        self.assertEqual(data["family"], "gemini")
        self.assertEqual(data["source"], "fallback")
        self.assertTrue(data["fallback_used"])
        self.assertIn("unavailable", data["fallback_when"])

    def test_exclude_by_family_name(self):
        code, out, err = run_cli(
            "--config", str(GOLDEN_CONFIG),
            "--role", "coding",
            "--exclude", "claude",
            "--json",
        )
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(data["model"], "gemini-4-neon-high")

    def test_all_models_excluded_halts_nonzero(self):
        code, out, err = run_cli(
            "--config", str(GOLDEN_CONFIG),
            "--role", "coding",
            "--exclude", "claude-opus-5-5,gemini-4-neon-high",
            "--json",
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("no eligible active model for role 'coding'", err)

    def test_repeated_exclude_flags(self):
        code, _, err = run_cli(
            "--config", str(GOLDEN_CONFIG),
            "--role", "coding",
            "--exclude", "claude-opus-5-5",
            "--exclude", "gemini-4-neon-high",
        )
        self.assertEqual(code, 1)
        self.assertIn("no eligible active model", err)

    def test_unknown_role_exits_2(self):
        code, _, err = run_cli("--config", str(GOLDEN_CONFIG), "--role", "nonexistent")
        self.assertEqual(code, 2)
        self.assertIn("unknown role 'nonexistent'", err)

    def test_unknown_exclude_token_exits_2(self):
        code, _, err = run_cli(
            "--config", str(GOLDEN_CONFIG),
            "--role", "coding",
            "--exclude", "claude-opus-typo",
        )
        self.assertEqual(code, 2)
        self.assertIn("unknown --exclude 'claude-opus-typo'", err)

    def test_human_readable_output(self):
        code, out, err = run_cli("--config", str(GOLDEN_CONFIG), "--role", "visual_design")
        self.assertEqual(code, 0, err)
        self.assertIn("role: visual_design", out)
        self.assertIn("model: gpt-6.3-astra (codex, primary)", out)
        self.assertIn("never: default routine coding or PR review", out)

    def test_separate_topology_file(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            full = GOLDEN_CONFIG.read_text()
            split_at = full.index("# Role-to-model routing.")
            base = tmp / "model-rules.yaml"
            topo = tmp / "model-topology.yaml"
            base.write_text(full[:split_at])
            topo.write_text(full[split_at:])

            code, out, err = run_cli(
                "--config", str(base),
                "--topology", str(topo),
                "--role", "coding",
                "--exclude", "claude-opus-5-5",
                "--json",
            )
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["model"], "gemini-4-neon-high")
        finally:
            shutil.rmtree(tmp)


class OppositeFamilyTests(unittest.TestCase):
    def test_opposite_of_claude_model_selects_gemini(self):
        code, out, err = run_cli(
            "--config", str(GOLDEN_CONFIG),
            "--role", "secondary_review",
            "--implementer", "claude-opus-5-5",
            "--json",
        )
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(data["model"], "gemini-4-neon-high")
        self.assertEqual(data["family"], "gemini")
        self.assertEqual(data["implementer_family"], "claude")
        self.assertTrue(data["opposite_family"])

    def test_opposite_of_gemini_family_selects_claude(self):
        code, out, err = run_cli(
            "--config", str(GOLDEN_CONFIG),
            "--role", "secondary_review",
            "--implementer", "gemini",
            "--json",
        )
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(data["model"], "claude-opus-5-5")
        self.assertEqual(data["family"], "claude")
        self.assertEqual(data["implementer_family"], "gemini")

    def test_requires_implementer(self):
        code, _, err = run_cli("--config", str(GOLDEN_CONFIG), "--role", "secondary_review")
        self.assertEqual(code, 2)
        self.assertIn("requires --implementer", err)

    def test_refuses_self_review_when_opposite_excluded(self):
        code, out, err = run_cli(
            "--config", str(GOLDEN_CONFIG),
            "--role", "secondary_review",
            "--implementer", "claude-opus-5-5",
            "--exclude", "gemini-4-neon-high",
            "--json",
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("must differ from implementer family 'claude'", err)

    def test_unknown_implementer_exits_2(self):
        code, _, err = run_cli(
            "--config", str(GOLDEN_CONFIG),
            "--role", "secondary_review",
            "--implementer", "not-a-real-model",
        )
        self.assertEqual(code, 2)
        self.assertIn("unknown implementer 'not-a-real-model'", err)


class DiffClassificationTests(unittest.TestCase):
    def setUp(self):
        self.cfg = kempt.load_config(GOLDEN_CONFIG)

    def test_tier0_small_doc_and_test_diff(self):
        numstat = (
            "6\t2\tREADME.md\n"
            "10\t0\tinternal/orders/order_test.go\n"
            "4\t1\ttests/test_route.py\n"
            "2\t0\tweb/App.test.ts\n"
        )
        res = route.classify_diff(self.cfg, numstat, implementer="claude-opus-5-5")
        self.assertEqual(res["tier"], 0)
        self.assertEqual(res["review"], "skip")
        self.assertEqual(res["max_rounds"], 0)
        self.assertEqual(res["counted_lines"], 25)
        self.assertIsNone(res["reviewer"])

    def test_tier0_empty_diff(self):
        res = route.classify_diff(self.cfg, "", implementer="claude-opus-5-5")
        self.assertEqual(res["tier"], 0)
        self.assertEqual(res["counted_lines"], 0)
        self.assertIsNone(res["reviewer"])

    def test_tier0_boundary_26_lines_promotes_to_tier1(self):
        res = route.classify_diff(self.cfg, "26\t0\tREADME.md\n", implementer="claude-opus-5-5")
        self.assertEqual(res["tier"], 1)
        self.assertEqual(res["review"], "focused")
        self.assertEqual(res["max_rounds"], 2)
        self.assertEqual(res["reviewer"]["model"], "gemini-4-neon-high")

    def test_tier1_small_code_change_includes_reviewer(self):
        res = route.classify_diff(
            self.cfg,
            "4\t1\tinternal/orders/pricing.go\n",
            implementer="gemini-4-neon-high",
        )
        self.assertEqual(res["tier"], 1)
        self.assertEqual(res["counted_lines"], 5)
        self.assertEqual(res["reviewer"]["model"], "claude-opus-5-5")
        self.assertEqual(res["reviewer"]["family"], "claude")

    def test_uncounted_lockfile_does_not_inflate_to_tier2_or_skip_to_tier0(self):
        numstat = "500\t120\tgo.sum\n5\t2\tREADME.md\n"
        res = route.classify_diff(self.cfg, numstat)
        self.assertEqual(res["tier"], 1)
        self.assertEqual(res["counted_lines"], 7)
        self.assertEqual(res["total_lines"], 627)
        self.assertEqual(res["uncounted_files"], ["go.sum"])

    def test_tier2_large_diff_boundary_299_vs_300(self):
        res299 = route.classify_diff(self.cfg, "200\t99\tinternal/orders/pricing.go\n")
        self.assertEqual(res299["tier"], 1)
        res300 = route.classify_diff(self.cfg, "200\t100\tinternal/orders/pricing.go\n", implementer="claude-opus-5-5")
        self.assertEqual(res300["tier"], 2)
        self.assertEqual(res300["review"], "deep_adversarial")
        self.assertEqual(res300["max_rounds"], 3)
        self.assertEqual(res300["reviewer"]["model"], "gemini-4-neon-high")

    def test_tier2_high_risk_path_overrides_1_line_diff(self):
        for path in (
            "migrations/004_add_index.sql",
            "internal/auth/jwt.go",
            ".github/workflows/kempt.yml",
            "infra/main.tf",
            "security/policy.yaml",
            "CLAUDE.md",
            "AGENTS.md",
            "GEMINI.md",
            "model-rules.yaml",
            "kempt.py",
            "route.py",
        ):
            res = route.classify_diff(self.cfg, f"1\t0\t{path}\n")
            self.assertEqual(res["tier"], 2, f"expected Tier 2 for {path}")
            self.assertEqual(res["high_risk_files"], [path])

    def test_quoted_octal_rename_hits_high_risk_text_and_nul(self):
        text_numstat = '0\t0\t"notes/\\303\\251.sql" => "migrations/\\303\\251.sql"\n'
        res_text = route.classify_diff(self.cfg, text_numstat, implementer="claude-opus-5-5")
        self.assertEqual(res_text["tier"], 2)
        self.assertEqual(res_text["high_risk_files"], ["notes/é.sql => migrations/é.sql"])
        self.assertEqual(res_text["reviewer"]["model"], "gemini-4-neon-high")

        nul_numstat = "0\t0\t\0notes/é.sql\0migrations/é.sql\0"
        res_nul = route.classify_diff(self.cfg, nul_numstat, implementer="claude-opus-5-5")
        self.assertEqual(res_nul["tier"], 2)
        self.assertEqual(res_nul["high_risk_files"], ["notes/é.sql => migrations/é.sql"])
        self.assertEqual(res_nul["reviewer"]["model"], "gemini-4-neon-high")

    def test_expanded_code_extensions_stay_counted(self):
        cfg = dict(self.cfg)
        rt = dict(cfg["review_tiers"])
        rt["uncounted_paths"] = list(rt["uncounted_paths"]) + ["testdata/"]
        cfg["review_tiers"] = rt
        for ext in (".vue", ".svelte", ".dart", ".m", ".mm", ".ps1", ".zig", ".nim"):
            res = route.classify_diff(cfg, f"310\t0\ttestdata/sample{ext}\n")
            self.assertEqual(res["tier"], 2, f"expected {ext} to stay counted")
            self.assertEqual(res["counted_lines"], 310)
            self.assertEqual(res["uncounted_files"], [])

    def test_review_role_must_have_opposite_family(self):
        with mock.patch("sys.stdin", new=io.StringIO("5\t0\tinternal/orders/a.go\n")):
            code, _, err = run_cli(
                "--config", str(GOLDEN_CONFIG),
                "--classify-diff",
                "--numstat-file", "-",
                "--review-role", "coding",
                "--implementer", "claude-opus-5-5",
            )
        self.assertEqual(code, 2)
        self.assertIn("must have opposite_family: true", err)

        with self.assertRaises(kempt.ConfigError) as ctx:
            route.classify_diff(self.cfg, "5\t0\tinternal/orders/a.go\n", review_role="coding")
        self.assertIn("must have opposite_family: true", str(ctx.exception))

        formatted = route._format_diff({
            "tier": 1,
            "review": "focused",
            "max_rounds": 2,
            "reason": "test",
            "counted_lines": 5,
            "total_lines": 5,
            "files_changed": 1,
            "high_risk_files": [],
            "uncounted_files": [],
            "reviewer": {"model": "claude-opus-5-5", "family": "claude", "opposite_family": False, "implementer_family": "claude"},
        })
        self.assertIn("reviewer: claude-opus-5-5 (claude)", formatted)
        self.assertNotIn("opposite of", formatted)

    def test_classify_diff_rejects_unknown_exclude(self):
        with self.assertRaises(kempt.ConfigError) as ctx:
            route.classify_diff(self.cfg, "2\t0\tREADME.md\n", exclude=["not-a-model"])
        self.assertIn("unknown --exclude 'not-a-model'", str(ctx.exception))

    def test_rename_path_parsing(self):
        self.assertEqual(route.parse_numstat_path("foo/{a => b}"), ("foo/a", "foo/b"))
        self.assertEqual(route.parse_numstat_path("a/{b/c => d}/e.go"), ("a/b/c/e.go", "a/d/e.go"))
        self.assertEqual(route.parse_numstat_path("{ => sub}/file.go"), ("file.go", "sub/file.go"))
        self.assertEqual(route.parse_numstat_path("sub/{old => }/file.go"), ("sub/old/file.go", "sub/file.go"))
        self.assertEqual(route.parse_numstat_path("src/old.go => dst/new.go"), ("src/old.go", "dst/new.go"))

    def test_code_to_fixture_rename_stays_counted(self):
        numstat = "350\t0\tinternal/orders/calc.go => testdata/calc.json\n"
        res = route.classify_diff(self.cfg, numstat)
        self.assertEqual(res["tier"], 2)
        self.assertEqual(res["counted_lines"], 350)
        self.assertEqual(res["uncounted_files"], [])

    def test_code_file_under_uncounted_dir_stays_counted(self):
        cfg = dict(self.cfg)
        rt = dict(cfg["review_tiers"])
        rt["uncounted_paths"] = list(rt["uncounted_paths"]) + ["testdata/"]
        cfg["review_tiers"] = rt

        # Code file inside testdata/ is still counted; JSON fixture inside testdata/ is uncounted.
        res_code = route.classify_diff(cfg, "320\t0\ttestdata/helper.go\n")
        self.assertEqual(res_code["tier"], 2)
        self.assertEqual(res_code["counted_lines"], 320)
        self.assertEqual(res_code["uncounted_files"], [])

        res_data = route.classify_diff(cfg, "320\t0\ttestdata/sample.json\n")
        self.assertEqual(res_data["tier"], 1)
        self.assertEqual(res_data["counted_lines"], 0)
        self.assertEqual(res_data["uncounted_files"], ["testdata/sample.json"])

    def test_high_risk_rename_triggers_tier2(self):
        numstat = "1\t0\tinternal/{auth => orders}/token.go\n"
        res = route.classify_diff(self.cfg, numstat)
        self.assertEqual(res["tier"], 2)
        self.assertEqual(res["high_risk_files"], ["internal/auth/token.go => internal/orders/token.go"])

    def test_binary_rows_handled_cleanly(self):
        res = route.classify_diff(self.cfg, "-\t-\tassets/logo.png\n")
        self.assertEqual(res["tier"], 1)
        self.assertEqual(res["counted_lines"], 0)
        self.assertEqual(res["files_changed"], 1)

        res_hr = route.classify_diff(self.cfg, "-\t-\tinfra/cert.der\n")
        self.assertEqual(res_hr["tier"], 2)
        self.assertEqual(res_hr["high_risk_files"], ["infra/cert.der"])

    def test_classify_diff_halts_when_no_opposite_reviewer_exists(self):
        with self.assertRaises(route.RouteError):
            route.classify_diff(
                self.cfg,
                "10\t0\tinternal/orders/pricing.go\n",
                implementer="claude-opus-5-5",
                exclude=["gemini-4-neon-high"],
            )

    def test_numstat_file_cli_and_stdin(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            nf = tmp / "diff.numstat"
            nf.write_text("12\t4\tinternal/orders/pricing.go\n")
            code, out, err = run_cli(
                "--config", str(GOLDEN_CONFIG),
                "--classify-diff",
                "--numstat-file", str(nf),
                "--implementer", "claude-opus-5-5",
                "--json",
            )
            self.assertEqual(code, 0, err)
            data = json.loads(out)
            self.assertEqual(data["tier"], 1)
            self.assertEqual(data["reviewer"]["model"], "gemini-4-neon-high")
        finally:
            shutil.rmtree(tmp)

    def test_classify_diff_against_real_git_repo(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            env = {
                "GIT_AUTHOR_NAME": "ghstparticle",
                "GIT_AUTHOR_EMAIL": "dev@ghstparticle.com",
                "GIT_COMMITTER_NAME": "ghstparticle",
                "GIT_COMMITTER_EMAIL": "dev@ghstparticle.com",
                "PATH": subprocess.os.environ.get("PATH", ""),
            }
            subprocess.run(["git", "init", "-b", "main"], cwd=tmp, env=env, check=True, capture_output=True)
            (tmp / "README.md").write_text("# acme-api\n")
            subprocess.run(["git", "add", "README.md"], cwd=tmp, env=env, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=tmp, env=env, check=True, capture_output=True)
            subprocess.run(["git", "checkout", "-b", "feat/docs"], cwd=tmp, env=env, check=True, capture_output=True)
            (tmp / "README.md").write_text("# acme-api\n\nUpdated docs.\n")
            subprocess.run(["git", "add", "README.md"], cwd=tmp, env=env, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "docs"], cwd=tmp, env=env, check=True, capture_output=True)

            proc = subprocess.run(
                [sys.executable, str(HERE / "route.py"),
                 "--config", str(GOLDEN_CONFIG),
                 "--classify-diff", "--base", "main",
                 "--implementer", "claude-opus-5-5", "--json"],
                cwd=tmp, capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["tier"], 0)
            self.assertEqual(data["counted_lines"], 2)
            self.assertIsNone(data["reviewer"])

            # Empty live git diff (--base HEAD) must exit 2 instead of skipping review as Tier 0.
            empty_proc = subprocess.run(
                [sys.executable, str(HERE / "route.py"),
                 "--config", str(GOLDEN_CONFIG),
                 "--classify-diff", "--base", "HEAD", "--json"],
                cwd=tmp, capture_output=True, text=True,
            )
            self.assertEqual(empty_proc.returncode, 2)
            self.assertIn("empty", empty_proc.stderr)

            # Option injection in --base must exit 2.
            inj_proc = subprocess.run(
                [sys.executable, str(HERE / "route.py"),
                 "--config", str(GOLDEN_CONFIG),
                 "--classify-diff", "--base=--no-index", "--json"],
                cwd=tmp, capture_output=True, text=True,
            )
            self.assertEqual(inj_proc.returncode, 2)
            self.assertIn("must not start with '-'", inj_proc.stderr)

            # Dirty working tree must fail unless --allow-dirty is explicitly passed.
            (tmp / "uncommitted.go").write_text("package main\n" * 400)
            dirty_proc = subprocess.run(
                [sys.executable, str(HERE / "route.py"),
                 "--config", str(GOLDEN_CONFIG),
                 "--classify-diff", "--base", "main", "--json"],
                cwd=tmp, capture_output=True, text=True,
            )
            self.assertEqual(dirty_proc.returncode, 2)
            self.assertIn("uncommitted changes", dirty_proc.stderr)

            allow_dirty_proc = subprocess.run(
                [sys.executable, str(HERE / "route.py"),
                 "--config", str(GOLDEN_CONFIG),
                 "--classify-diff", "--base", "main", "--allow-dirty", "--json"],
                cwd=tmp, capture_output=True, text=True,
            )
            self.assertEqual(allow_dirty_proc.returncode, 0, allow_dirty_proc.stderr)
            (tmp / "uncommitted.go").unlink()

            # Non-ASCII rename into migrations/ must hit high_risk_paths via -z NUL output.
            (tmp / "notes").mkdir()
            (tmp / "notes" / "é.sql").write_text("select 1;\n")
            subprocess.run(["git", "add", "."], cwd=tmp, env=env, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "add note"], cwd=tmp, env=env, check=True, capture_output=True)
            base_before_mv = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=tmp, capture_output=True, text=True, check=True,
            ).stdout.strip()
            (tmp / "migrations").mkdir()
            (tmp / "notes" / "é.sql").rename(tmp / "migrations" / "é.sql")
            subprocess.run(["git", "add", "-A"], cwd=tmp, env=env, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "move to migrations"], cwd=tmp, env=env, check=True, capture_output=True)

            mv_proc = subprocess.run(
                [sys.executable, str(HERE / "route.py"),
                 "--config", str(GOLDEN_CONFIG),
                 "--classify-diff", "--base", base_before_mv,
                 "--implementer", "claude-opus-5-5", "--json"],
                cwd=tmp, capture_output=True, text=True,
            )
            self.assertEqual(mv_proc.returncode, 0, mv_proc.stdout + mv_proc.stderr)
            mv_data = json.loads(mv_proc.stdout)
            self.assertEqual(mv_data["tier"], 2)
            self.assertEqual(mv_data["high_risk_files"], ["notes/é.sql => migrations/é.sql"])
            self.assertEqual(mv_data["reviewer"]["model"], "gemini-4-neon-high")
        finally:
            shutil.rmtree(tmp)

    def test_no_head_tilde_1_fallback_without_main_branch(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            env = {
                "GIT_AUTHOR_NAME": "ghstparticle",
                "GIT_AUTHOR_EMAIL": "dev@ghstparticle.com",
                "GIT_COMMITTER_NAME": "ghstparticle",
                "GIT_COMMITTER_EMAIL": "dev@ghstparticle.com",
                "PATH": subprocess.os.environ.get("PATH", ""),
            }
            subprocess.run(["git", "init", "-b", "trunk"], cwd=tmp, env=env, check=True, capture_output=True)
            (tmp / "README.md").write_text("v1\n")
            subprocess.run(["git", "add", "README.md"], cwd=tmp, env=env, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "c1"], cwd=tmp, env=env, check=True, capture_output=True)
            (tmp / "README.md").write_text("v2\n")
            subprocess.run(["git", "add", "README.md"], cwd=tmp, env=env, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "c2"], cwd=tmp, env=env, check=True, capture_output=True)

            proc = subprocess.run(
                [sys.executable, str(HERE / "route.py"),
                 "--config", str(GOLDEN_CONFIG),
                 "--classify-diff", "--json"],
                cwd=tmp, capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("could not resolve default git base ref", proc.stderr)
        finally:
            shutil.rmtree(tmp)


class StdlibAndCliHygieneTests(unittest.TestCase):
    def test_route_works_without_pyyaml(self):
        with mock.patch.dict(sys.modules, {"yaml": None}):
            code, out, err = run_cli(
                "--config", str(GOLDEN_CONFIG),
                "--role", "secondary_review",
                "--implementer", "claude-opus-5-5",
                "--json",
            )
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["model"], "gemini-4-neon-high")

            cfg = kempt.load_config(GOLDEN_CONFIG)
            res = route.classify_diff(cfg, "1\t0\tinternal/auth/jwt.go\n", implementer="claude-opus-5-5")
            self.assertEqual(res["tier"], 2)
            self.assertEqual(res["reviewer"]["model"], "gemini-4-neon-high")

    def test_prog_name_hides_local_paths(self):
        proc = subprocess.run([sys.executable, str(HERE / "route.py"), "--unknown-flag"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage: route.py", proc.stderr)
        self.assertNotIn(str(HERE), proc.stderr)


if __name__ == "__main__":
    unittest.main()
