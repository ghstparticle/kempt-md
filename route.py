#!/usr/bin/env python3
"""Role router and sliding review-tier classifier backed by model-rules.yaml.

Reads active_models, role_topology, and review_tiers from model-rules.yaml (or
a separate --topology file). Resolves the primary or fallback model for a role,
enforces opposite-family secondary review, and classifies git diffs into
Tier 0 / Tier 1 / Tier 2 review effort.

Zero dependencies. Exit 0 = ok, 1 = no eligible model (halt), 2 = bad config or usage.
"""
import argparse
import fnmatch
import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

import kempt
from kempt import ConfigError

BRACE_RENAME_RE = re.compile(r"^(.*)\{([^{}]*) => ([^{}]*)\}(.*)$")
COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")

CODE_EXTENSIONS = frozenset({
    ".bash", ".c", ".cc", ".cjs", ".cpp", ".cs", ".dart", ".ex", ".exs", ".go",
    ".h", ".hcl", ".hpp", ".java", ".js", ".jsx", ".kt", ".lua", ".m", ".mjs",
    ".mm", ".nim", ".php", ".pl", ".ps1", ".py", ".r", ".rb", ".rs", ".scala",
    ".sh", ".sql", ".svelte", ".swift", ".tf", ".ts", ".tsx", ".vue", ".zig",
    ".zsh",
})

_GIT_SIMPLE_ESCAPES = {
    "a": b"\a",
    "b": b"\b",
    "f": b"\f",
    "n": b"\n",
    "r": b"\r",
    "t": b"\t",
    "v": b"\v",
    "\\": b"\\",
    '"': b'"',
}


class RouteError(Exception):
    """No eligible model remains after applying routing and exclusion rules."""


def _parse_excludes(raw_excludes, cfg):
    """Expand comma-separated active model IDs or family names into a set of model IDs."""
    excluded_models = set()
    requested = []
    for item in raw_excludes or []:
        for part in item.split(","):
            token = part.strip()
            if not token:
                continue
            requested.append(token)
            if token in cfg["active_by_family"]:
                excluded_models.update(cfg["active_by_family"][token])
            elif token in cfg["active"]:
                excluded_models.add(token)
            else:
                known_models = ", ".join(sorted(cfg["active"])) or "none"
                known_families = ", ".join(sorted(cfg["active_by_family"])) or "none"
                raise ConfigError(
                    f"unknown --exclude '{token}'; expected an active model ID ({known_models}) "
                    f"or family ({known_families})"
                )
    return excluded_models, requested


def resolve_implementer_family(implementer, cfg):
    """Resolve a model ID or family name to an active family name."""
    if implementer in cfg["model_family"]:
        return cfg["model_family"][implementer]
    if implementer in cfg["active_by_family"] and cfg["active_by_family"][implementer]:
        return implementer
    families = ", ".join(sorted(cfg["active_by_family"])) or "none"
    raise ConfigError(
        f"unknown implementer '{implementer}'; expected an active model ID or family ({families})"
    )


def _find_role(cfg, role_name):
    rt = cfg.get("role_topology")
    if rt is None:
        raise ConfigError("config has no 'role_topology' section")
    matches = [r for r in rt["roles"] if r["role"] == role_name]
    if not matches:
        known = ", ".join(r["role"] for r in rt["roles"]) or "none"
        raise ConfigError(f"unknown role '{role_name}' (known roles: {known})")
    if len(matches) > 1:
        raise ConfigError(f"duplicate role '{role_name}' in role_topology")
    return matches[0]


def select_model(cfg, role_name, exclude=None, implementer=None):
    """Select the highest-priority eligible active model for role_name."""
    role = _find_role(cfg, role_name)
    excluded_models, requested_excludes = _parse_excludes(exclude, cfg)

    impl_family = None
    if role["opposite_family"]:
        if not implementer:
            raise ConfigError(f"role '{role_name}' has opposite_family: true and requires --implementer")
        impl_family = resolve_implementer_family(implementer, cfg)
    elif implementer:
        impl_family = resolve_implementer_family(implementer, cfg)

    candidates = []
    seen = set()
    for m in role["models"]:
        if m not in seen:
            candidates.append((m, "primary"))
            seen.add(m)
    fb = role.get("fallback")
    if fb:
        for m in fb["models"]:
            if m not in seen:
                candidates.append((m, "fallback"))
                seen.add(m)

    if not candidates:
        raise RouteError(f"role '{role_name}' has no configured models")

    eligible = []
    for model, source in candidates:
        if model not in cfg["active"]:
            continue
        family = cfg["model_family"][model]
        if role["opposite_family"] and family == impl_family:
            continue
        if model in excluded_models:
            continue
        eligible.append((model, family, source))

    if not eligible:
        reasons = []
        if role["opposite_family"]:
            reasons.append(f"must differ from implementer family '{impl_family}'")
        if requested_excludes:
            reasons.append(f"excluded: {', '.join(requested_excludes)}")
        detail = f" ({'; '.join(reasons)})" if reasons else ""
        raise RouteError(
            f"no eligible active model for role '{role_name}'{detail}; "
            f"halt instead of self-approving or falling back outside policy"
        )

    chosen_model, chosen_family, source = eligible[0]
    fallback_used = source == "fallback"
    return {
        "role": role_name,
        "model": chosen_model,
        "family": chosen_family,
        "source": source,
        "covers": role.get("covers"),
        "excluded": requested_excludes,
        "fallback_used": fallback_used,
        "fallback_when": fb.get("when") if (fallback_used and fb) else None,
        "opposite_family": role["opposite_family"],
        "implementer": implementer,
        "implementer_family": impl_family,
        "never": role.get("never"),
    }


# --- diff classification ---------------------------------------------------

def _is_single_quoted_git_path(text):
    """Return True if text is one double-quoted git C-string with no unescaped interior quotes."""
    if len(text) < 2 or text[0] != '"' or text[-1] != '"':
        return False
    i = 1
    while i < len(text) - 1:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == '"':
            return False
        i += 1
    return i == len(text) - 1


def _unquote_git_path(text):
    """Decode a git C-quoted path, including octal UTF-8 byte escapes like \\303\\251."""
    text = text.strip()
    if not _is_single_quoted_git_path(text):
        return text
    inner = text[1:-1]
    buf = bytearray()
    i = 0
    while i < len(inner):
        ch = inner[i]
        if ch == "\\" and i + 1 < len(inner):
            nxt = inner[i + 1]
            if nxt in _GIT_SIMPLE_ESCAPES:
                buf.extend(_GIT_SIMPLE_ESCAPES[nxt])
                i += 2
                continue
            if i + 3 < len(inner) and all(c in "01234567" for c in inner[i + 1:i + 4]):
                buf.append(int(inner[i + 1:i + 4], 8))
                i += 4
                continue
        buf.extend(ch.encode("utf-8"))
        i += 1
    return buf.decode("utf-8", errors="replace")


def _split_unquoted_arrow(text):
    """Split on ' => ' outside double-quoted segments; return (old, new) or None."""
    in_quote = False
    i = 0
    while i < len(text):
        ch = text[i]
        if in_quote:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_quote = False
            i += 1
            continue
        if ch == '"':
            in_quote = True
            i += 1
            continue
        if text[i:i + 4] == " => ":
            return text[:i], text[i + 4:]
        i += 1
    return None


def _normalize_rel_path(path):
    path = re.sub(r"/+", "/", path.strip())
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/")


def parse_numstat_path(raw_path):
    """Return (old_path, new_path) for a text git diff --numstat -M path field."""
    text = raw_path.strip()
    if _is_single_quoted_git_path(text):
        norm = _normalize_rel_path(_unquote_git_path(text))
        return norm, norm
    m = BRACE_RENAME_RE.match(text)
    if m:
        prefix, old_mid, new_mid, suffix = m.groups()
        old_path = _normalize_rel_path(f"{prefix}{old_mid}{suffix}")
        new_path = _normalize_rel_path(f"{prefix}{new_mid}{suffix}")
        return old_path, new_path
    split = _split_unquoted_arrow(text)
    if split is not None:
        old_raw, new_raw = split
        return (
            _normalize_rel_path(_unquote_git_path(old_raw)),
            _normalize_rel_path(_unquote_git_path(new_raw)),
        )
    norm = _normalize_rel_path(text)
    return norm, norm


def _parse_counts(add_s, del_s, where):
    if add_s == "-" and del_s == "-":
        return 0, 0, True
    try:
        added = int(add_s)
        deleted = int(del_s)
        if added < 0 or deleted < 0:
            raise ValueError
    except ValueError:
        raise ConfigError(f"{where}: invalid line counts '{add_s}', '{del_s}'")
    return added, deleted, False


def parse_numstat_z(text):
    """Parse NUL-delimited git diff --numstat -z -M output into structured row dicts."""
    if not text:
        return []
    tokens = text.split("\0")
    if tokens and tokens[-1] == "":
        tokens.pop()
    rows = []
    i = 0
    entry_no = 0
    while i < len(tokens):
        entry_no += 1
        where = f"numstat -z record {entry_no}"
        parts = tokens[i].split("\t", 2)
        if len(parts) != 3:
            raise ConfigError(f"{where}: expected '<added>\\t<deleted>\\t<path>'")
        add_s, del_s, path_s = parts
        added, deleted, binary = _parse_counts(add_s, del_s, where)
        if path_s == "":
            if i + 2 >= len(tokens):
                raise ConfigError(f"{where}: truncated rename record")
            old_path = _normalize_rel_path(tokens[i + 1])
            new_path = _normalize_rel_path(tokens[i + 2])
            i += 3
        else:
            norm = _normalize_rel_path(path_s)
            old_path, new_path = norm, norm
            i += 1
        if not new_path:
            raise ConfigError(f"{where}: empty file path")
        rows.append({
            "old_path": old_path,
            "path": new_path,
            "renamed": old_path != new_path,
            "added": added,
            "deleted": deleted,
            "lines": added + deleted,
            "binary": binary,
        })
    return rows


def parse_numstat(text):
    """Parse git diff --numstat -M output (text or -z NUL-delimited) into row dicts."""
    if "\0" in text:
        return parse_numstat_z(text)
    rows = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            continue
        where = f"numstat line {lineno}"
        parts = raw.split("\t", 2)
        if len(parts) != 3:
            raise ConfigError(f"{where}: expected '<added>\\t<deleted>\\t<path>'")
        add_s, del_s, path_s = parts
        added, deleted, binary = _parse_counts(add_s, del_s, where)
        old_path, new_path = parse_numstat_path(path_s)
        if not new_path:
            raise ConfigError(f"{where}: empty file path")
        rows.append({
            "old_path": old_path,
            "path": new_path,
            "renamed": old_path != new_path,
            "added": added,
            "deleted": deleted,
            "lines": added + deleted,
            "binary": binary,
        })
    return rows


def matches_pattern(path, pattern):
    """Match a repo-relative POSIX path against a directory prefix, path glob, or basename glob."""
    norm_path = _normalize_rel_path(path)
    norm_pat = pattern.strip()
    while norm_pat.startswith("./"):
        norm_pat = norm_pat[2:]
    if norm_pat.endswith("/"):
        return norm_path.startswith(norm_pat)
    if "/" in norm_pat:
        return fnmatch.fnmatchcase(norm_path, norm_pat)
    return fnmatch.fnmatchcase(PurePosixPath(norm_path).name, norm_pat)


def _matches_any(path, patterns):
    return any(matches_pattern(path, pat) for pat in patterns)


def is_code_file(path):
    return PurePosixPath(path).suffix.lower() in CODE_EXTENSIONS


def _resolve_commit_sha(ref):
    if not isinstance(ref, str) or not ref.strip():
        raise ConfigError("--base ref must be non-empty")
    if ref.startswith("-"):
        raise ConfigError(f"invalid --base ref '{ref}': ref must not start with '-'")
    proc = subprocess.run(
        ["git", "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip().splitlines()
        detail = msg[0] if msg else f"git rev-parse exited {proc.returncode}"
        raise ConfigError(f"cannot resolve --base ref '{ref}': {detail}")
    sha = proc.stdout.strip()
    if not COMMIT_SHA_RE.fullmatch(sha):
        raise ConfigError(f"unexpected commit SHA '{sha}' for --base ref '{ref}'")
    return sha


def read_git_numstat(base_ref=None, allow_dirty=False):
    """Run git diff --numstat -z -M <sha>...HEAD -- and return raw stdout."""
    if not allow_dirty:
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True, text=True,
        )
        if status.returncode != 0:
            msg = (status.stderr or status.stdout).strip().splitlines()
            detail = msg[0] if msg else f"git status exited {status.returncode}"
            raise ConfigError(f"git status failed: {detail}")
        if status.stdout.strip():
            raise ConfigError(
                "working tree has uncommitted changes; commit or stash changes before classifying, "
                "or pass --allow-dirty"
            )

    if base_ref is not None:
        resolved_label = base_ref
        sha = _resolve_commit_sha(base_ref)
    else:
        sha = None
        resolved_label = None
        for candidate in ("origin/main", "main"):
            probe = subprocess.run(
                ["git", "rev-parse", "--verify", "--quiet", "--end-of-options", f"{candidate}^{{commit}}"],
                capture_output=True, text=True,
            )
            if probe.returncode == 0 and COMMIT_SHA_RE.fullmatch(probe.stdout.strip()):
                sha = probe.stdout.strip()
                resolved_label = candidate
                break
        if sha is None:
            raise ConfigError(
                "could not resolve default git base ref (tried origin/main, main); "
                "pass --base <ref> or --numstat-file"
            )

    proc = subprocess.run(
        ["git", "diff", "--numstat", "-z", "-M", f"{sha}...HEAD", "--"],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip().splitlines()
        detail = msg[0] if msg else f"git exited {proc.returncode}"
        raise ConfigError(f"git diff --numstat -z -M {resolved_label}...HEAD failed: {detail}")
    if not proc.stdout:
        raise ConfigError(
            f"git diff between '{resolved_label}' ({sha[:12]}) and HEAD is empty (0 changed files); "
            f"verify --base points to the merge base"
        )
    return proc.stdout


def classify_diff(cfg, numstat_text, implementer=None, exclude=None, review_role="secondary_review"):
    """Classify a numstat diff into Tier 0, Tier 1, or Tier 2 using review_tiers."""
    rt = cfg.get("review_tiers")
    if rt is None:
        raise ConfigError("config has no 'review_tiers' section")
    errors = kempt.review_tier_errors(rt)
    if errors:
        raise ConfigError("; ".join(errors))

    if exclude:
        _parse_excludes(exclude, cfg)

    if implementer or review_role != "secondary_review":
        rev_role_def = _find_role(cfg, review_role)
        if not rev_role_def["opposite_family"]:
            raise ConfigError(
                f"review role '{review_role}' must have opposite_family: true"
            )
    if implementer:
        resolve_implementer_family(implementer, cfg)

    tier0_max = rt["tier0_max_lines"]
    tier2_min = rt["tier2_min_lines"]
    high_risk_pats = rt["high_risk_paths"]
    uncounted_pats = rt["uncounted_paths"]
    doc_test_globs = rt["doc_and_test_globs"]

    rows = parse_numstat(numstat_text)
    total_lines = 0
    counted_lines = 0
    high_risk_files = []
    uncounted_files = []
    non_doc_or_test_files = []

    for row in rows:
        paths = (row["old_path"], row["path"]) if row["renamed"] else (row["path"],)
        label = f"{row['old_path']} => {row['path']}" if row["renamed"] else row["path"]
        total_lines += row["lines"]

        is_high_risk = any(_matches_any(p, high_risk_pats) for p in paths)
        if is_high_risk:
            high_risk_files.append(label)

        is_uncounted = (
            not is_high_risk
            and all(_matches_any(p, uncounted_pats) and not is_code_file(p) for p in paths)
        )
        if is_uncounted:
            uncounted_files.append(label)
        else:
            counted_lines += row["lines"]

        is_doc_or_test = (
            not row["binary"]
            and all(_matches_any(p, doc_test_globs) for p in paths)
        )
        if not is_doc_or_test:
            non_doc_or_test_files.append(label)

    if high_risk_files:
        tier = 2
        review = "deep_adversarial"
        max_rounds = 3
        reason = f"touches high-risk paths ({', '.join(high_risk_files)})"
        if counted_lines >= tier2_min:
            reason += f" and {counted_lines} counted lines >= {tier2_min}"
    elif counted_lines >= tier2_min:
        tier = 2
        review = "deep_adversarial"
        max_rounds = 3
        reason = f"{counted_lines} counted lines >= tier2_min_lines ({tier2_min})"
    elif counted_lines <= tier0_max and not non_doc_or_test_files:
        tier = 0
        review = "skip"
        max_rounds = 0
        if not rows:
            reason = "empty diff; no external review needed"
        else:
            reason = f"{counted_lines} counted lines <= tier0_max_lines ({tier0_max}), doc/test only, zero high-risk paths"
    else:
        tier = 1
        review = "focused"
        max_rounds = 2
        if non_doc_or_test_files:
            reason = f"{counted_lines} counted lines with non-doc/test changes"
        else:
            reason = f"{counted_lines} counted lines > tier0_max_lines ({tier0_max})"

    reviewer = None
    if implementer and tier > 0:
        selected = select_model(cfg, review_role, exclude=exclude, implementer=implementer)
        reviewer = {
            "role": selected["role"],
            "model": selected["model"],
            "family": selected["family"],
            "source": selected["source"],
            "opposite_family": selected["opposite_family"],
            "implementer": selected["implementer"],
            "implementer_family": selected["implementer_family"],
        }

    return {
        "tier": tier,
        "review": review,
        "max_rounds": max_rounds,
        "reason": reason,
        "counted_lines": counted_lines,
        "total_lines": total_lines,
        "tier0_max_lines": tier0_max,
        "tier2_min_lines": tier2_min,
        "files_changed": len(rows),
        "high_risk_files": high_risk_files,
        "uncounted_files": uncounted_files,
        "reviewer": reviewer,
    }


# --- output & CLI ----------------------------------------------------------

def _format_role(result):
    tags = [result["family"], result["source"]]
    if result["opposite_family"] and result["implementer_family"]:
        tags.append(f"opposite of {result['implementer_family']}")
    lines = [
        f"role: {result['role']}",
        f"model: {result['model']} ({', '.join(tags)})",
    ]
    if result["fallback_used"] and result["fallback_when"]:
        lines.append(f"fallback: {result['fallback_when']}")
    if result["never"]:
        lines.append(f"never: {result['never']}")
    return "\n".join(lines)


def _format_diff(result):
    file_word = "file" if result["files_changed"] == 1 else "files"
    lines = [
        f"tier: {result['tier']} ({result['review']}, max_rounds={result['max_rounds']})",
        f"reason: {result['reason']}",
        f"lines: {result['counted_lines']} counted / {result['total_lines']} total ({result['files_changed']} {file_word})",
    ]
    if result["high_risk_files"]:
        lines.append(f"high_risk: {', '.join(result['high_risk_files'])}")
    if result["uncounted_files"]:
        lines.append(f"uncounted: {', '.join(result['uncounted_files'])}")
    if result["reviewer"] is not None:
        r = result["reviewer"]
        if r.get("opposite_family") and r.get("implementer_family"):
            detail = f"{r['family']}, opposite of {r['implementer_family']}"
        else:
            detail = r["family"]
        lines.append(f"reviewer: {r['model']} ({detail})")
    elif result["tier"] == 0:
        lines.append("reviewer: skipped (tier 0)")
    return "\n".join(lines)


def main(argv=None, stream=None, err_stream=None):
    out = sys.stdout if stream is None else stream
    err = sys.stderr if err_stream is None else err_stream

    p = argparse.ArgumentParser(prog="route.py", description=__doc__.splitlines()[0])
    p.add_argument("--config", default="model-rules.yaml", help="registry file (default: model-rules.yaml)")
    p.add_argument("--topology", help="optional separate YAML file providing role_topology and/or review_tiers")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--role", help="select the highest-priority active model for this role")
    mode.add_argument("--classify-diff", action="store_true", help="classify a git diff into review Tier 0/1/2")
    p.add_argument("--implementer", help="implementing model ID or family (for opposite_family roles or --classify-diff)")
    p.add_argument("--exclude", action="append", default=[], help="comma-separated active model IDs or families to exclude")
    p.add_argument("--base", help="base git ref for --classify-diff (default: origin/main or main)")
    p.add_argument("--allow-dirty", action="store_true", help="allow --classify-diff on a dirty git working tree")
    p.add_argument("--numstat-file", help="read git diff --numstat -M (or -z) output from file, or '-' for stdin")
    p.add_argument("--review-role", default="secondary_review", help="opposite_family role for --classify-diff --implementer (default: secondary_review)")
    p.add_argument("--json", action="store_true", dest="as_json", help="emit JSON output")
    args = p.parse_args(argv)

    try:
        cfg = kempt.load_config(args.config, topology_path=args.topology)
        if args.role:
            result = select_model(cfg, args.role, exclude=args.exclude, implementer=args.implementer)
            if args.as_json:
                print(json.dumps(result, indent=2), file=out)
            else:
                print(_format_role(result), file=out)
            return 0

        if args.numstat_file is not None:
            if args.numstat_file == "-":
                numstat_text = sys.stdin.read()
            else:
                try:
                    numstat_text = Path(args.numstat_file).read_text(encoding="utf-8")
                except OSError as exc:
                    raise ConfigError(f"cannot read {args.numstat_file}: {exc.strerror}")
        else:
            numstat_text = read_git_numstat(args.base, allow_dirty=args.allow_dirty)

        result = classify_diff(
            cfg,
            numstat_text,
            implementer=args.implementer,
            exclude=args.exclude,
            review_role=args.review_role,
        )
        if args.as_json:
            print(json.dumps(result, indent=2), file=out)
        else:
            print(_format_diff(result), file=out)
        return 0
    except RouteError as exc:
        print(f"error: {exc}", file=err)
        return 1
    except ConfigError as exc:
        print(f"error {args.config}: {exc}", file=err)
        return 2


if __name__ == "__main__":
    sys.exit(main())
