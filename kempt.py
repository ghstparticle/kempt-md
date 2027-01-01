#!/usr/bin/env python3
"""Fail CI when instruction files or role routing outlive the models they target.

Reads model-rules.yaml, scans CLAUDE.md, AGENTS.md, GEMINI.md (when opted in)
and MEMORY.md for rule markers, validates optional role_topology and
review_tiers sections, and runs up to eight checks.
Exit 0 = pass, 1 = a check failed, 2 = bad config or usage.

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
GEMINI_MAX_LINES = 200          # size target for GEMINI.md; warns, not a hard limit
AGENTS_MAX_BYTES = 32 * 1024    # Codex stops reading AGENTS.md past 32 KiB
CORE_INSTRUCTION_FILES = ("CLAUDE.md", "AGENTS.md")
OPTIONAL_INSTRUCTION_FILES = (("GEMINI.md", "gemini"),)
INSTRUCTION_FILES = CORE_INSTRUCTION_FILES + tuple(name for name, _ in OPTIONAL_INSTRUCTION_FILES)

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
        if not inner:
            return []
        parts = _split_flow(inner)
        if parts and not parts[-1].strip():
            parts.pop()
        if not parts or any(not part.strip() for part in parts):
            raise ConfigError(f"line {lineno}: empty item in flow list")
        return [_scalar(part, lineno) for part in parts]
    if text == "{}":
        return {}
    if text in ("null", "Null", "NULL", "~", ""):
        return None
    if text in ("true", "True", "TRUE", "false", "False", "FALSE"):
        return text in ("true", "True", "TRUE")
    if re.fullmatch(r"-?(?:0|[1-9]\d*)", text):
        return int(text)
    if text.startswith("*"):
        raise ConfigError(f"line {lineno}: unquoted leading '*' is a YAML alias; quote globs like '\"*.md\"'")
    return text


def parse_yaml_subset(text):
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = []
    for n, raw in enumerate(text.splitlines(), 1):
        body = _strip_comment(raw).rstrip()
        if not body.strip():
            continue
        if "\t" in body[: len(body) - len(body.lstrip())]:
            raise ConfigError(f"line {n}: tabs are not allowed for indentation")
        lines.append([len(body) - len(body.lstrip(" ")), body.strip(), n])
    if lines and lines[0][0] == 0 and lines[0][1] == "---":
        lines.pop(0)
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

    class _UniqueKeyLoader(yaml.SafeLoader):
        pass

    def _construct_mapping(loader, node, deep=False):
        mapping = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            try:
                dup = key in mapping
            except TypeError:
                line = key_node.start_mark.line + 1
                raise ConfigError(f"line {line}: unhashable mapping key")
            if dup:
                line = key_node.start_mark.line + 1
                raise ConfigError(f"line {line}: duplicate key '{key}'")
            mapping[key] = loader.construct_object(value_node, deep=deep)
        return mapping

    _UniqueKeyLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
        _construct_mapping,
    )
    try:
        loaded = yaml.load(text, Loader=_UniqueKeyLoader)
        return {} if loaded is None else _normalize(loaded)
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


def _parse_model_list(value, where):
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(m, str) and m.strip() for m in value):
        raise ConfigError(f"{where} must be a list of model IDs")
    return list(value)


def _parse_role_topology(rt, source_name):
    if not isinstance(rt, dict):
        raise ConfigError("role_topology must be a mapping")
    review_after = _date(rt["review_after"], "role_topology") if rt.get("review_after") is not None else None
    raw_roles = rt.get("roles")
    if raw_roles is None:
        raw_roles = []
    if not isinstance(raw_roles, list):
        raise ConfigError("role_topology.roles must be a list")
    roles = []
    for idx, entry in enumerate(raw_roles):
        where = f"role_topology.roles[{idx}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{where} must be a mapping")
        name = entry.get("role")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"{where}: missing 'role'")
        models = _parse_model_list(entry.get("models"), f"{where}.models")
        opp = entry.get("opposite_family", False)
        if not isinstance(opp, bool):
            raise ConfigError(f"{where}.opposite_family must be a boolean")
        covers = entry.get("covers")
        if covers is not None and not isinstance(covers, str):
            raise ConfigError(f"{where}.covers must be a string")
        never = entry.get("never")
        if never is not None and not isinstance(never, str):
            raise ConfigError(f"{where}.never must be a string")
        fb_raw = entry.get("fallback")
        fallback = None
        if fb_raw is not None:
            if not isinstance(fb_raw, dict):
                raise ConfigError(f"{where}.fallback must be a mapping")
            fb_when = fb_raw.get("when")
            if fb_when is not None and not isinstance(fb_when, str):
                raise ConfigError(f"{where}.fallback.when must be a string")
            fb_models = _parse_model_list(fb_raw.get("models"), f"{where}.fallback.models")
            fallback = {"when": fb_when, "models": fb_models}
        roles.append({
            "role": name.strip(),
            "covers": covers,
            "models": models,
            "fallback": fallback,
            "opposite_family": opp,
            "never": never,
        })
    return {"review_after": review_after, "roles": roles, "source": source_name}


def review_tier_errors(rt):
    """Return a list of validation errors for a review_tiers mapping."""
    errors = []
    t0 = rt.get("tier0_max_lines")
    t0_ok = isinstance(t0, int) and not isinstance(t0, bool) and t0 >= 0
    if not t0_ok:
        errors.append("review_tiers.tier0_max_lines must be an integer >= 0")
    t2 = rt.get("tier2_min_lines")
    t2_ok = isinstance(t2, int) and not isinstance(t2, bool)
    if not t2_ok:
        errors.append("review_tiers.tier2_min_lines must be an integer")
    elif t0_ok and t2 <= t0:
        errors.append(f"review_tiers.tier2_min_lines ({t2}) must be greater than tier0_max_lines ({t0})")
    elif not t0_ok and t2 < 1:
        errors.append("review_tiers.tier2_min_lines must be >= 1")
    for key in ("high_risk_paths", "uncounted_paths", "doc_and_test_globs"):
        val = rt.get(key)
        if not isinstance(val, list) or not val or not all(isinstance(p, str) and p.strip() for p in val):
            errors.append(f"review_tiers.{key} must be a non-empty list of strings")
    return errors


def load_config(path, topology_path=None):
    config_path = Path(path)
    try:
        data = load_yaml(config_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc.strerror}")
    if not isinstance(data, dict):
        raise ConfigError("top level must be a mapping")
    if data.get("schema_version") != 1:
        raise ConfigError("schema_version must be 1")

    topo_source = config_path.name
    if topology_path is not None:
        tpath = Path(topology_path)
        try:
            tdata = load_yaml(tpath.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ConfigError(f"cannot read {topology_path}: {exc.strerror}")
        if not isinstance(tdata, dict):
            raise ConfigError(f"{topology_path}: top level must be a mapping")
        if "role_topology" not in tdata and "review_tiers" not in tdata:
            raise ConfigError(f"{topology_path}: expected 'role_topology' or 'review_tiers'")
        data = dict(data)
        if "role_topology" in tdata:
            data["role_topology"] = tdata["role_topology"]
            topo_source = tpath.name
        if "review_tiers" in tdata:
            data["review_tiers"] = tdata["review_tiers"]

    models = data.get("active_models") or {}
    if not isinstance(models, dict):
        raise ConfigError("active_models must map harness -> list of model IDs")
    active = set()
    active_by_family = {}
    model_family = {}
    for harness, ids in models.items():
        if isinstance(ids, str):
            id_list = [ids]
        elif ids is None:
            id_list = []
        elif isinstance(ids, list) and all(isinstance(m, str) and m.strip() for m in ids):
            id_list = list(ids)
        else:
            raise ConfigError(f"active_models.{harness} must be a list of model IDs")
        active_by_family[harness] = id_list
        for m in id_list:
            if m in model_family and model_family[m] != harness:
                raise ConfigError(f"active_models: model '{m}' listed under both '{model_family[m]}' and '{harness}'")
            model_family[m] = harness
            active.add(m)

    rules = {}
    for idx, rule in enumerate(data.get("model_rules") or []):
        where = f"model_rules[{idx}]"
        if not isinstance(rule, dict):
            raise ConfigError(f"{where} must be a mapping")
        for key in ("id", "file", "model_id", "added_at", "review_after", "evidence", "delete_when"):
            if not rule.get(key):
                raise ConfigError(f"{where}: missing '{key}'")
        if rule["file"] not in INSTRUCTION_FILES:
            raise ConfigError(f"{where}: file must be one of {', '.join(INSTRUCTION_FILES)}")
        if rule["id"] in rules:
            raise ConfigError(f"{where}: duplicate id '{rule['id']}'")
        rule = dict(rule)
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
        entry = dict(entry)
        entry["review_after"] = _date(entry["review_after"], where)
        _date(entry["added_at"], where)
        entry["file"] = memory["file"]
        memory["entries"][entry["id"]] = entry

    shared = data.get("shared_invariants") or []
    if not isinstance(shared, list) or not all(isinstance(s, str) for s in shared):
        raise ConfigError("shared_invariants must be a list of strings")

    role_topology = None
    if data.get("role_topology") is not None:
        role_topology = _parse_role_topology(data["role_topology"], topo_source)

    review_tiers = None
    if data.get("review_tiers") is not None:
        if not isinstance(data["review_tiers"], dict):
            raise ConfigError("review_tiers must be a mapping")
        review_tiers = dict(data["review_tiers"])

    return {
        "active": active,
        "active_by_family": active_by_family,
        "model_family": model_family,
        "rules": rules,
        "memory": memory,
        "shared": shared,
        "role_topology": role_topology,
        "review_tiers": review_tiers,
    }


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


def active_instruction_files(cfg, root):
    """Return instruction filenames to check: CLAUDE.md, AGENTS.md, plus optional files when opted in."""
    names = list(CORE_INSTRUCTION_FILES)
    referenced = {r["file"] for r in cfg["rules"].values()}
    for name, family in OPTIONAL_INSTRUCTION_FILES:
        if name in referenced or (family in cfg["active_by_family"] and (root / name).is_file()):
            names.append(name)
    return tuple(names)


# --- checks ----------------------------------------------------------------

def check_shared(cfg, files, instruction_files=CORE_INSTRUCTION_FILES):
    out, blocks = [], {}
    for name in instruction_files:
        if name not in files:
            out.append(("FAIL", f"{name} not found"))
            continue
        block = shared_block(files[name])
        if block is None:
            out.append(("FAIL", f"{name} needs exactly one {SHARED_START} ... {SHARED_END} block"))
        else:
            blocks[name] = block
    present = [n for n in instruction_files if n in blocks]
    if len(present) >= 2:
        base = present[0]
        for other in present[1:]:
            if blocks[base] != blocks[other]:
                a, b = blocks[base].splitlines(), blocks[other].splitlines()
                n = next((i for i in range(max(len(a), len(b)))
                          if i >= len(a) or i >= len(b) or a[i] != b[i]), 0)
                out.append(("FAIL", f"{base} and {other} shared blocks differ at block line {n + 1}"))
    expected = "\n".join(f"- {s}" for s in cfg["shared"])
    for name, block in blocks.items():
        if block != expected:
            out.append(("FAIL", f"{name} shared block does not match shared_invariants in the registry"))
    if not out:
        out.append(("ok", f"{' == '.join(instruction_files)} == registry ({len(cfg['shared'])} invariants)"))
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
    dated = []
    registry = {**cfg["rules"], **cfg["memory"]["entries"]}
    for rule_id, rule in registry.items():
        dated.append((
            rule["review_after"],
            rule_id,
            f"'{rule_id}' ({rule['file']}) review was due {rule['review_after']} "
            f"({(today - rule['review_after']).days}d ago); delete when: {rule['delete_when']}",
        ))
    rt = cfg.get("role_topology")
    if rt and rt.get("review_after") is not None:
        rt_date = rt["review_after"]
        dated.append((
            rt_date,
            "role_topology",
            f"'role_topology' ({rt['source']}) review was due {rt_date} "
            f"({(today - rt_date).days}d ago); re-verify active role assignments",
        ))
    for review_after, _, msg in sorted(dated, key=lambda item: (item[0], item[1])):
        if review_after < today:
            out.append((level, msg))
    if not out:
        nxt = min((item[0] for item in dated), default=None)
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
    if "GEMINI.md" in files:
        lines = line_count(files["GEMINI.md"])
        parts.append(f"GEMINI.md {lines}/{GEMINI_MAX_LINES} lines")
        if lines > GEMINI_MAX_LINES:
            out.append(("FAIL" if strict else "warn",
                        f"GEMINI.md is {lines} lines (guidance: {GEMINI_MAX_LINES})"))
    return out or [("ok", ", ".join(parts) or "no instruction files")]


def check_role_topology(cfg):
    rt = cfg["role_topology"]
    roles = rt["roles"]
    out = []
    if not roles:
        return [("FAIL", "role_topology.roles is empty")]
    seen = set()
    for role in roles:
        name = role["role"]
        if name in seen:
            out.append(("FAIL", f"duplicate role '{name}' in role_topology"))
        seen.add(name)
        if not role["models"]:
            out.append(("FAIL", f"role '{name}' has an empty models list"))
        for model in role["models"]:
            if model not in cfg["active"]:
                out.append(("FAIL", f"role '{name}' references inactive model '{model}': "
                                    f"update role_topology or active_models"))
        fb = role.get("fallback")
        fb_models = []
        if fb is not None:
            fb_models = fb["models"]
            if not fb_models:
                out.append(("FAIL", f"role '{name}' fallback has an empty models list"))
            for model in fb_models:
                if model not in cfg["active"]:
                    out.append(("FAIL", f"role '{name}' fallback references inactive model '{model}': "
                                        f"update role_topology or active_models"))
        if role["opposite_family"]:
            eligible_active = [m for m in (role["models"] + fb_models) if m in cfg["active"]]
            families = sorted({cfg["model_family"][m] for m in eligible_active})
            if len(families) < 2:
                fam_label = ", ".join(families) if families else "none"
                out.append(("FAIL", f"role '{name}' has opposite_family: true but only {len(families)} "
                                    f"active family ({fam_label}); need at least 2"))
    if not out:
        out.append(("ok", f"{len(roles)} roles, all models active"))
    return out


def check_review_tiers(cfg):
    rt = cfg["review_tiers"]
    errors = review_tier_errors(rt)
    if errors:
        return [("FAIL", e) for e in errors]
    return [(
        "ok",
        f"tier0 <= {rt['tier0_max_lines']} lines, tier2 >= {rt['tier2_min_lines']} lines "
        f"({len(rt['high_risk_paths'])} high-risk, {len(rt['uncounted_paths'])} uncounted, "
        f"{len(rt['doc_and_test_globs'])} doc/test)",
    )]


# --- main ------------------------------------------------------------------

def run(config, root, today, strict, stream=sys.stdout, topology=None):
    cfg = load_config(config, topology_path=topology)
    root = Path(root)
    mem_path = (root / cfg["memory"]["file"]).resolve()
    if not mem_path.is_relative_to(root.resolve()):
        raise ConfigError(f"memory_rules.file '{cfg['memory']['file']}' resolves outside --root")
    instruction_files = active_instruction_files(cfg, root)
    files = {}
    for name in instruction_files + (cfg["memory"]["file"],):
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
        ("shared-invariants", check_shared(cfg, files, instruction_files)),
        ("retired-model-rules", check_retired(cfg, markers, marker_errors)),
        ("orphan-registry-rules", check_orphans(cfg, markers)),
        ("stale-review-dates", check_stale(cfg, today, strict)),
        ("memory-cap", check_memory_cap(cfg, files)),
        ("file-budgets", check_budgets(files, strict)),
    ]
    if cfg["role_topology"] is not None:
        results.append(("role-topology", check_role_topology(cfg)))
    if cfg["review_tiers"] is not None:
        results.append(("review-tiers", check_review_tiers(cfg)))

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
    p = argparse.ArgumentParser(prog="kempt.py", description=__doc__.splitlines()[0])
    p.add_argument("--config", default="model-rules.yaml", help="registry file (default: model-rules.yaml)")
    p.add_argument("--topology", help="optional separate YAML file providing role_topology and/or review_tiers")
    p.add_argument("--root", default=".", help="directory holding instruction files and MEMORY.md (default: .)")
    p.add_argument("--today", help="pretend today is YYYY-MM-DD (default: system date)")
    p.add_argument("--strict", action="store_true", help="treat warnings as failures")
    args = p.parse_args(argv)
    try:
        today = _date(args.today, "--today") if args.today else dt.date.today()
        return run(args.config, args.root, today, args.strict, topology=args.topology)
    except ConfigError as exc:
        print(f"error {args.config}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
