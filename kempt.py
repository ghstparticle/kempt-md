#!/usr/bin/env python3
"""Fail CI when CLAUDE.md, AGENTS.md or MEMORY.md carry rules for retired models.

Reads model-rules.yaml, scans the instruction files for rule markers, and runs
six checks. Exit 0 = pass, 1 = a check failed, 2 = bad config or usage.

Zero dependencies. Uses PyYAML when installed, otherwise a small parser for the
YAML subset model-rules.yaml uses (maps, lists, flow lists, quoted scalars).
"""
import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

CLAUDE_MAX_LINES = 200          # size target for CLAUDE.md; warns, not a hard limit
AGENTS_MAX_BYTES = 32 * 1024    # Codex stops reading AGENTS.md past 32 KiB
INSTRUCTION_FILES = ("CLAUDE.md", "AGENTS.md")

SHARED_START = "<!-- shared-invariants:start -->"
SHARED_END = "<!-- shared-invariants:end -->"
MARKER_OPEN = re.compile(r"^\s*<!--\s*(model-rule|memory-rule):\s*([A-Za-z0-9_.-]+)\s*-->\s*$")
MARKER_CLOSE = re.compile(r"^\s*<!--\s*/(model-rule|memory-rule)\s*-->\s*$")


class ConfigError(Exception):
    pass


# --- YAML subset parser ----------------------------------------------------

KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.-]*):(?:\s+(.*))?$")


def _unquoted(text):
    """Yield (index, char) for each character outside a quoted string.

    Handles \\" escapes in double quotes and '' escapes in single quotes. A
    quote only opens a string at the start of a token, so plain scalars like
    `it's` stay plain, as in YAML.
    """
    quote, i = None, 0
    while i < len(text):
        ch = text[i]
        if quote == '"' and ch == "\\":
            i += 2
            continue
        if quote:
            if ch == quote:
                if quote == "'" and text[i + 1:i + 2] == "'":
                    i += 2
                    continue
                quote = None
        elif ch in "\"'" and (i == 0 or text[i - 1] in " \t[,:"):
            quote = ch
        else:
            yield i, ch
        i += 1


def _strip_comment(line):
    for i, ch in _unquoted(line):
        if ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def _split_flow(inner):
    cuts = [i for i, ch in _unquoted(inner) if ch == ","]
    starts = [0] + [c + 1 for c in cuts]
    ends = cuts + [len(inner)]
    return [inner[s:e] for s, e in zip(starts, ends)]


def _scalar(text, lineno):
    text = text.strip()
    if text.startswith('"'):
        try:
            return json.loads(text)
        except ValueError:
            raise ConfigError(f"line {lineno}: bad double-quoted string")
    if text.startswith("'"):
        if not text.endswith("'") or len(text) < 2:
            raise ConfigError(f"line {lineno}: unterminated single-quoted string")
        return text[1:-1].replace("''", "'")
    if text.startswith("["):
        if not text.endswith("]"):
            raise ConfigError(f"line {lineno}: unterminated flow list")
        inner = text[1:-1].strip()
        return [_scalar(part, lineno) for part in _split_flow(inner)] if inner else []
    if text in ("null", "~", ""):
        return None
    if text in ("true", "false"):
        return text == "true"
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    return text


def parse_yaml_subset(text):
    lines = []
    for n, raw in enumerate(text.splitlines(), 1):
        body = _strip_comment(raw).rstrip()
        if not body.strip():
            continue
        if "\t" in body[: len(body) - len(body.lstrip())]:
            raise ConfigError(f"line {n}: tabs are not allowed for indentation")
        lines.append([len(body) - len(body.lstrip(" ")), body.strip(), n])
    if not lines:
        return {}
    value, pos = _block(lines, 0, lines[0][0])
    if pos != len(lines):
        raise ConfigError(f"line {lines[pos][2]}: unexpected indentation")
    return value


def _is_item(text):
    return text == "-" or text.startswith("- ")


def _block(lines, i, indent):
    if _is_item(lines[i][1]):
        return _list(lines, i, indent)
    return _map(lines, i, indent)


def _list(lines, i, indent):
    out = []
    while i < len(lines) and lines[i][0] == indent and _is_item(lines[i][1]):
        ind, text, n = lines[i]
        item = text[1:].strip()
        if not item:
            if i + 1 >= len(lines) or lines[i + 1][0] <= indent:
                out.append(None)
                i += 1
                continue
            value, i = _block(lines, i + 1, lines[i + 1][0])
        elif KEY_RE.match(item) and not item.startswith(("'", '"')):
            lines[i] = [ind + len(text) - len(item), item, n]
            value, i = _map(lines, i, lines[i][0])
        else:
            value, i = _scalar(item, n), i + 1
        out.append(value)
    return out, i


def _map(lines, i, indent):
    out = {}
    while i < len(lines) and lines[i][0] == indent:
        _, text, n = lines[i]
        m = KEY_RE.match(text)
        if not m or _is_item(text):
            raise ConfigError(f"line {n}: expected 'key: value'")
        key, rest = m.group(1), m.group(2)
        if key in out:
            raise ConfigError(f"line {n}: duplicate key '{key}'")
        i += 1
        if rest is not None and rest.strip():
            out[key] = _scalar(rest, n)
        elif i < len(lines) and (lines[i][0] > indent or
                                 (lines[i][0] == indent and _is_item(lines[i][1]))):
            out[key], i = _block(lines, i, lines[i][0])
        else:
            out[key] = None
    if i < len(lines) and lines[i][0] > indent:
        raise ConfigError(f"line {lines[i][2]}: unexpected indentation")
    return out, i


def _normalize(value):
    """Make PyYAML output match the subset parser: dates become ISO strings."""
    if isinstance(value, dict):
        return {str(k): _normalize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize(v) for v in value]
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()[:10]
    return value


def load_yaml(text):
    try:
        import yaml
    except ImportError:
        return parse_yaml_subset(text)
    try:
        return _normalize(yaml.safe_load(text))
    except yaml.YAMLError as exc:
        raise ConfigError(str(exc).splitlines()[0])


# --- config ----------------------------------------------------------------

def _date(value, where):
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        raise ConfigError(f"{where}: '{value}' is not a YYYY-MM-DD date")


def _memory_file(value):
    """memory_rules.file must be a relative path that stays inside --root."""
    path = Path(str(value)) if value else None
    if (path is None or not isinstance(value, str) or path.is_absolute()
            or ".." in path.parts or "\\" in value):
        raise ConfigError(f"memory_rules.file must be a relative path inside --root, got '{value}'")
    if value in INSTRUCTION_FILES:
        raise ConfigError(f"memory_rules.file cannot be {value}")
    return path.as_posix()


def load_config(path):
    try:
        data = load_yaml(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc.strerror}")
    if not isinstance(data, dict):
        raise ConfigError("top level must be a mapping")
    if data.get("schema_version") != 1:
        raise ConfigError("schema_version must be 1")

    models = data.get("active_models") or {}
    if not isinstance(models, dict):
        raise ConfigError("active_models must map harness -> list of model IDs")
    active = set()
    for harness, ids in models.items():
        active.update([ids] if isinstance(ids, str) else (ids or []))

    rules = {}
    for idx, rule in enumerate(data.get("model_rules") or []):
        where = f"model_rules[{idx}]"
        if not isinstance(rule, dict):
            raise ConfigError(f"{where} must be a mapping")
        for key in ("id", "file", "model_id", "added_at", "review_after", "evidence", "delete_when"):
            if not rule.get(key):
                raise ConfigError(f"{where}: missing '{key}'")
        if rule["file"] not in INSTRUCTION_FILES:
            raise ConfigError(f"{where}: file must be CLAUDE.md or AGENTS.md")
        if rule["id"] in rules:
            raise ConfigError(f"{where}: duplicate id '{rule['id']}'")
        rule["review_after"] = _date(rule["review_after"], where)
        _date(rule["added_at"], where)
        rules[rule["id"]] = rule

    mem = data.get("memory_rules") or {}
    if not isinstance(mem, dict):
        raise ConfigError("memory_rules must be a mapping")
    max_lines = mem.get("max_lines", 200)
    if not isinstance(max_lines, int) or isinstance(max_lines, bool) or max_lines < 1:
        raise ConfigError("memory_rules.max_lines must be a positive integer")
    memory = {"file": _memory_file(mem.get("file", "MEMORY.md")),
              "max_lines": max_lines, "entries": {}}
    for idx, entry in enumerate(mem.get("entries") or []):
        where = f"memory_rules.entries[{idx}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{where} must be a mapping")
        for key in ("id", "added_at", "review_after", "delete_when"):
            if not entry.get(key):
                raise ConfigError(f"{where}: missing '{key}'")
        if entry["id"] in memory["entries"] or entry["id"] in rules:
            raise ConfigError(f"{where}: duplicate id '{entry['id']}'")
        entry["review_after"] = _date(entry["review_after"], where)
        _date(entry["added_at"], where)
        entry["file"] = memory["file"]
        memory["entries"][entry["id"]] = entry

    shared = data.get("shared_invariants") or []
    if not all(isinstance(s, str) for s in shared):
        raise ConfigError("shared_invariants must be a list of strings")
    return {"active": active, "rules": rules, "memory": memory, "shared": shared}


# --- file scanning ---------------------------------------------------------

def line_count(text):
    return text.count("\n") + (1 if text and not text.endswith("\n") else 0)


def scan_markers(text, fname, expected_kind):
    """Return ([(kind, id, line)], [error]) for rule markers in one file."""
    found, errors, open_marker = [], [], None
    for n, line in enumerate(text.splitlines(), 1):
        m = MARKER_OPEN.match(line)
        if m:
            if open_marker:
                errors.append(f"{fname}:{n} opens '{m.group(2)}' before "
                              f"'{open_marker[1]}' (line {open_marker[2]}) is closed")
            open_marker = (m.group(1), m.group(2), n)
            if m.group(1) != expected_kind:
                errors.append(f"{fname}:{n} {m.group(1)} marker '{m.group(2)}' "
                              f"does not belong in {fname} (use {expected_kind})")
            found.append(open_marker)
        else:
            cm = MARKER_CLOSE.match(line)
            if not cm:
                continue
            if not open_marker:
                errors.append(f"{fname}:{n} closing marker with no open rule")
            elif cm.group(1) != open_marker[0]:
                errors.append(f"{fname}:{n} {open_marker[0]} '{open_marker[1]}' "
                              f"(line {open_marker[2]}) closed by /{cm.group(1)}")
            open_marker = None
    if open_marker:
        errors.append(f"{fname}:{open_marker[2]} rule '{open_marker[1]}' is never closed")
    return found, errors


def shared_block(text):
    if text.count(SHARED_START) != 1 or text.count(SHARED_END) != 1:
        return None
    start = text.index(SHARED_START) + len(SHARED_START)
    end = text.index(SHARED_END)
    return text[start:end].strip("\n") if end > start else None


# --- checks ----------------------------------------------------------------

def check_shared(cfg, files):
    out, blocks = [], {}
    for name in INSTRUCTION_FILES:
        if name not in files:
            out.append(("FAIL", f"{name} not found"))
            continue
        block = shared_block(files[name])
        if block is None:
            out.append(("FAIL", f"{name} needs exactly one {SHARED_START} ... {SHARED_END} block"))
        else:
            blocks[name] = block
    if len(blocks) == 2 and blocks["CLAUDE.md"] != blocks["AGENTS.md"]:
        a, b = blocks["CLAUDE.md"].splitlines(), blocks["AGENTS.md"].splitlines()
        n = next((i for i in range(max(len(a), len(b)))
                  if i >= len(a) or i >= len(b) or a[i] != b[i]), 0)
        out.append(("FAIL", f"CLAUDE.md and AGENTS.md shared blocks differ at block line {n + 1}"))
    expected = "\n".join(f"- {s}" for s in cfg["shared"])
    for name, block in blocks.items():
        if block != expected:
            out.append(("FAIL", f"{name} shared block does not match shared_invariants in the registry"))
    if not out:
        out.append(("ok", f"CLAUDE.md == AGENTS.md == registry ({len(cfg['shared'])} invariants)"))
    return out


def check_retired(cfg, markers, marker_errors):
    out = [("FAIL", e) for e in marker_errors]
    registry = {**cfg["rules"], **cfg["memory"]["entries"]}
    for fname, kind, rule_id, n in markers:
        rule = registry.get(rule_id)
        if rule is None:
            out.append(("FAIL", f"{fname}:{n} {kind} '{rule_id}' is not in the registry: "
                                f"add it to model-rules.yaml or delete the block"))
        elif rule.get("model_id") and rule["model_id"] not in cfg["active"]:
            out.append(("FAIL", f"{fname}:{n} delete {kind} '{rule_id}': "
                                f"{rule['model_id']} is not an active model"))
    seen = {m[2] for m in markers}
    for rule_id, rule in registry.items():
        if rule_id not in seen and rule.get("model_id") and rule["model_id"] not in cfg["active"]:
            out.append(("FAIL", f"model-rules.yaml: delete entry '{rule_id}': "
                                f"{rule['model_id']} is not an active model"))
    if not out:
        out.append(("ok", f"{len(markers)} markers, all on active models"))
    return out


def check_orphans(cfg, markers):
    out, where = [], {}
    for fname, _, rule_id, n in markers:
        where.setdefault(rule_id, []).append((fname, n))
    registry = {**cfg["rules"], **cfg["memory"]["entries"]}
    active_count = 0
    for rule_id, rule in registry.items():
        if rule.get("model_id") and rule["model_id"] not in cfg["active"]:
            continue  # reported by retired-model-rules
        active_count += 1
        hits = where.get(rule_id, [])
        if not hits:
            out.append(("FAIL", f"'{rule_id}' is in the registry but has no marker in {rule['file']}"))
        for fname, n in hits:
            if fname != rule["file"]:
                out.append(("FAIL", f"{fname}:{n} '{rule_id}' is declared for {rule['file']}"))
        if len(hits) > 1:
            out.append(("FAIL", f"'{rule_id}' has {len(hits)} markers; keep one"))
    if not out:
        out.append(("ok", f"{active_count} active registry entries, each with one marker"))
    return out


def check_stale(cfg, today, strict):
    level = "FAIL" if strict else "warn"
    out = []
    registry = {**cfg["rules"], **cfg["memory"]["entries"]}
    for rule_id, rule in sorted(registry.items(), key=lambda kv: kv[1]["review_after"]):
        if rule["review_after"] < today:
            days = (today - rule["review_after"]).days
            out.append((level, f"'{rule_id}' ({rule['file']}) review was due {rule['review_after']} "
                               f"({days}d ago); delete when: {rule['delete_when']}"))
    if not out:
        nxt = min((r["review_after"] for r in registry.values()), default=None)
        out.append(("ok", f"next review {nxt}" if nxt else "no dated rules"))
    return out


def check_memory_cap(cfg, files):
    name, cap = cfg["memory"]["file"], cfg["memory"]["max_lines"]
    if name not in files:
        if cfg["memory"]["entries"]:
            return [("FAIL", f"{name} not found but memory_rules has entries")]
        return [("ok", f"no {name}")]
    lines = line_count(files[name])
    if lines > cap:
        return [("FAIL", f"{name} is {lines} lines (max {cap}); prune before adding more")]
    return [("ok", f"{name} {lines}/{cap} lines")]


def check_budgets(files, strict):
    out, parts = [], []
    if "CLAUDE.md" in files:
        lines = line_count(files["CLAUDE.md"])
        parts.append(f"CLAUDE.md {lines}/{CLAUDE_MAX_LINES} lines")
        if lines > CLAUDE_MAX_LINES:
            out.append(("FAIL" if strict else "warn",
                        f"CLAUDE.md is {lines} lines (guidance: {CLAUDE_MAX_LINES})"))
    if "AGENTS.md" in files:
        size = len(files["AGENTS.md"].encode("utf-8"))
        parts.append(f"AGENTS.md {size}/{AGENTS_MAX_BYTES} bytes")
        if size > AGENTS_MAX_BYTES:
            out.append(("FAIL", f"AGENTS.md is {size} bytes; Codex ignores text past {AGENTS_MAX_BYTES}"))
    return out or [("ok", ", ".join(parts) or "no instruction files")]


# --- main ------------------------------------------------------------------

def run(config, root, today, strict, stream=sys.stdout):
    cfg = load_config(config)
    root = Path(root)
    mem_path = (root / cfg["memory"]["file"]).resolve()
    if not mem_path.is_relative_to(root.resolve()):
        raise ConfigError(f"memory_rules.file '{cfg['memory']['file']}' resolves outside --root")
    files = {}
    for name in INSTRUCTION_FILES + (cfg["memory"]["file"],):
        path = root / name
        if path.is_file():
            files[name] = path.read_text(encoding="utf-8")

    markers, marker_errors = [], []
    for name, text in files.items():
        kind = "memory-rule" if name == cfg["memory"]["file"] else "model-rule"
        found, errors = scan_markers(text, name, kind)
        markers += [(name, k, rule_id, n) for k, rule_id, n in found]
        marker_errors += errors

    results = [
        ("shared-invariants", check_shared(cfg, files)),
        ("retired-model-rules", check_retired(cfg, markers, marker_errors)),
        ("orphan-registry-rules", check_orphans(cfg, markers)),
        ("stale-review-dates", check_stale(cfg, today, strict)),
        ("memory-cap", check_memory_cap(cfg, files)),
        ("file-budgets", check_budgets(files, strict)),
    ]
    failed = warned = 0
    for check, findings in results:
        levels = {lvl for lvl, _ in findings}
        failed += "FAIL" in levels
        warned += "warn" in levels and "FAIL" not in levels
        for lvl, msg in findings:
            print(f"{lvl:<5} {check:<22} {msg}", file=stream)
    verdict = "FAIL" if failed else "ok"
    print(f"\n{verdict}: {len(results)} checks, {failed} failed, {warned} warned"
          f"{' (strict)' if strict else ''}", file=stream)
    return 1 if failed else 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--config", default="model-rules.yaml", help="registry file (default: model-rules.yaml)")
    p.add_argument("--root", default=".", help="directory holding CLAUDE.md, AGENTS.md, MEMORY.md (default: .)")
    p.add_argument("--today", help="pretend today is YYYY-MM-DD (default: system date)")
    p.add_argument("--strict", action="store_true", help="treat warnings as failures")
    args = p.parse_args(argv)
    try:
        today = _date(args.today, "--today") if args.today else dt.date.today()
        return run(args.config, args.root, today, args.strict)
    except ConfigError as exc:
        print(f"error {args.config}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
