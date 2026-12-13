#!/usr/bin/env python3
"""guard.py — fast, deterministic architecture boundary & capacity guard.

Designed for sub-second execution (<0.2s on incremental edits, 0 LLM tokens)
during daily coding (`code-execution`) as well as pre-audit checks.

Checks:
1. Explicit boundary rules (`meta.boundaryRules`: forbidden band/module edges).
2. Undeclared reverse-layer imports (`LAYER_VIOLATION`: lower band importing
   upper band without an explicit approved `deps` contract).
3. Undeclared cross-module static imports (`UNDECLARED_DEP`: static import in
   Python / JS·TS·MJS / GDScript·TSCN not listed in `module.deps`).
4. Module-level dependency cycles (`DEPENDENCY_CYCLE`).
5. Capacity budget early warnings (`loc >= --loc-budget`, default 4800) and
   hard-limit violations (`loc > 5000`).

Stdlib only; Python 3.9+.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import os
from pathlib import PurePosixPath
import re
import sys

from scan import (
    DEFAULT_EXCLUDES,
    MODULE_LOC_LIMIT,
    MODULE_LOC_WARNING,
    iter_files,
    source_lines,
)

LOC_EARLY_BUDGET_DEFAULT = 4800

JS_EXTS = {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte"}
PY_EXTS = {".py"}
GD_EXTS = {".gd", ".tscn"}

JS_COMMENT_RE = re.compile(r"/\*[\s\S]*?\*/|//[^\n]*")
JS_IMPORT_RE = re.compile(
    r"""(?:import|export)\s+(?:[^"'`]*?\s+from\s+)?["']([^"']+)["']"""
    r"""|import\s*\(\s*["']([^"']+)["']\s*\)"""
    r"""|require\s*\(\s*["']([^"']+)["']\s*\)"""
)

GD_CLASS_NAME_RE = re.compile(r"^\s*class_name\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)
GD_RES_PATH_RE = re.compile(r"""(?:preload|load|extends)\s*\(?\s*["'](res://[^"']+)["']""")
GD_EXTENDS_IDENT_RE = re.compile(r"^\s*extends\s+([A-Za-z_][A-Za-z0-9_]*)\b", re.MULTILINE)
GD_IDENT_USE_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]{2,})\s*\.")
TSCN_EXT_RES_RE = re.compile(r"""\[ext_resource[^\]]*path=["'](res://[^"']+)["']""")

TEST_FILE_PATTERNS = (
    "test_*", "*_test.*", "*.test.*", "*.spec.*", "*_qa_runner.gd",
)


def normalize_rel(path: str) -> str:
    val = str(path).replace("\\", "/")
    while val.startswith("./"):
        val = val[2:]
    return val.lstrip("/")


def is_test_path(rel_path: str, explicit_test_files: set[str]) -> bool:
    if rel_path in explicit_test_files:
        return True
    parts = rel_path.lower().split("/")
    if any(seg in {"tests", "test", "__tests__"} for seg in parts[:-1]):
        return True
    name = parts[-1]
    return any(fnmatch.fnmatchcase(name, pat) for pat in TEST_FILE_PATTERNS)


def find_godot_roots(root: str, tracked_files: list[str]) -> list[str]:
    """Locate directories containing project.godot (root-relative, '' for root)."""
    candidates = set()
    if os.path.isfile(os.path.join(root, "project.godot")):
        candidates.add("")
    for rel in tracked_files:
        parts = rel.split("/")
        for i in range(1, min(len(parts), 4)):
            sub = "/".join(parts[:i])
            if os.path.isfile(os.path.join(root, sub, "project.godot")):
                candidates.add(sub)
    return sorted(candidates, key=len)


def resolve_res_path(res_uri: str, godot_roots: list[str], known_files: set[str]) -> str | None:
    sub = normalize_rel(res_uri[len("res://"):])
    for groot in godot_roots or [""]:
        cand = normalize_rel(f"{groot}/{sub}" if groot else sub)
        if cand in known_files:
            return cand
    if sub in known_files:
        return sub
    return None


def resolve_js_import(spec: str, importer_rel: str, known_files: set[str]) -> str | None:
    if not spec.startswith("."):
        return None
    base_dir = os.path.dirname(importer_rel).replace("\\", "/")
    joined = os.path.normpath(os.path.join(base_dir, spec)).replace("\\", "/")
    cand_base = normalize_rel(joined)
    if cand_base.startswith(".."):
        return None
    candidates = [cand_base]
    for ext in (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte", ".json"):
        candidates.append(cand_base + ext)
        candidates.append(cand_base + "/index" + ext)
    for cand in candidates:
        if cand in known_files:
            return cand
    return None


def resolve_py_import(module_name: str | None, level: int, importer_rel: str,
                      known_files: set[str]) -> list[str]:
    parts = importer_rel.split("/")
    if level > 0:
        if level > len(parts):
            return []
        base_parts = parts[:-level]
        if module_name:
            base_parts.extend(module_name.split("."))
    else:
        if not module_name:
            return []
        base_parts = module_name.split(".")

    prefixes = ["/".join(base_parts)]
    # Also check src/<pkg> layout when top-level import is used
    if level == 0:
        prefixes.append("src/" + "/".join(base_parts))

    hits = []
    for pref in prefixes:
        pref = normalize_rel(pref)
        for cand in (pref + ".py", pref + "/__init__.py"):
            if cand in known_files and cand not in hits:
                hits.append(cand)
    return hits


def extract_file_imports(
    full_path: str,
    rel_path: str,
    known_files: set[str],
    godot_roots: list[str],
    gd_classes: dict[str, str],
) -> list[tuple[str, int, str]]:
    """Return list of (target_rel_path, line_no, raw_expr) for static imports."""
    ext = os.path.splitext(rel_path)[1].lower()
    if ext not in (PY_EXTS | JS_EXTS | GD_EXTS):
        return []
    try:
        with open(full_path, "r", encoding="utf-8", errors="replace") as handle:
            source = handle.read()
    except OSError:
        return []

    edges: list[tuple[str, int, str]] = []

    if ext in PY_EXTS:
        try:
            tree = ast.parse(source, filename=rel_path)
        except SyntaxError:
            return []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for target in resolve_py_import(alias.name, 0, rel_path, known_files):
                        edges.append((target, getattr(node, "lineno", 1), f"import {alias.name}"))
            elif isinstance(node, ast.ImportFrom):
                targets = resolve_py_import(node.module, node.level or 0, rel_path, known_files)
                if not targets and node.module:
                    for alias in node.names:
                        sub_mod = f"{node.module}.{alias.name}"
                        targets.extend(resolve_py_import(sub_mod, node.level or 0, rel_path, known_files))
                expr = f"from {'.' * (node.level or 0)}{node.module or ''} import ..."
                for target in targets:
                    edges.append((target, getattr(node, "lineno", 1), expr))
        return edges

    if ext in JS_EXTS:
        # Preserve newlines while stripping comments so line numbers stay accurate
        cleaned = JS_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), source)
        for match in JS_IMPORT_RE.finditer(cleaned):
            spec = match.group(1) or match.group(2) or match.group(3)
            if not spec:
                continue
            target = resolve_js_import(spec, rel_path, known_files)
            if target:
                line_no = cleaned.count("\n", 0, match.start()) + 1
                edges.append((target, line_no, match.group(0).strip()[:90]))
        return edges

    if ext == ".tscn":
        for match in TSCN_EXT_RES_RE.finditer(source):
            res_uri = match.group(1)
            target = resolve_res_path(res_uri, godot_roots, known_files)
            if target:
                line_no = source.count("\n", 0, match.start()) + 1
                edges.append((target, line_no, res_uri))
        return edges

    if ext == ".gd":
        lines_clean = []
        for raw_line in source.splitlines():
            code_part = raw_line.split("#", 1)[0]
            lines_clean.append(code_part)
        cleaned = "\n".join(lines_clean)

        for match in GD_RES_PATH_RE.finditer(cleaned):
            res_uri = match.group(1)
            target = resolve_res_path(res_uri, godot_roots, known_files)
            if target:
                line_no = cleaned.count("\n", 0, match.start()) + 1
                edges.append((target, line_no, match.group(0).strip()[:90]))

        for match in GD_EXTENDS_IDENT_RE.finditer(cleaned):
            cls_name = match.group(1)
            target = gd_classes.get(cls_name)
            if target and target != rel_path:
                line_no = cleaned.count("\n", 0, match.start()) + 1
                edges.append((target, line_no, f"extends {cls_name}"))

        if gd_classes:
            for match in GD_IDENT_USE_RE.finditer(cleaned):
                cls_name = match.group(1)
                target = gd_classes.get(cls_name)
                if target and target != rel_path:
                    line_no = cleaned.count("\n", 0, match.start()) + 1
                    edges.append((target, line_no, f"{cls_name}.*"))
        return edges

    return edges


def tarjan_cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    index = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    cycles: list[list[str]] = []

    def strongconnect(v: str):
        nonlocal index
        indices[v] = index
        lowlink[v] = index
        index += 1
        stack.append(v)
        on_stack.add(v)

        for w in sorted(graph.get(v, ())):
            if w == v:
                continue
            if w not in indices:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])

        if lowlink[v] == indices[v]:
            scc = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                scc.append(w)
                if w == v:
                    break
            if len(scc) > 1:
                cycles.append(list(reversed(scc)))

    for node in sorted(graph):
        if node not in indices:
            strongconnect(node)
    return cycles


def build_module_index(root: str, state: dict):
    excludes = list(dict.fromkeys(DEFAULT_EXCLUDES + list(state.get("excludes") or [])))
    glob_cache: dict = {}
    file_to_modules: dict[str, list[str]] = {}
    module_files: dict[str, list[tuple[str, str]]] = {}
    explicit_tests: set[str] = set()

    for mod in state.get("modules") or []:
        mid = mod.get("id")
        if not mid:
            continue
        t_pats = mod.get("tests") or []
        if isinstance(t_pats, str):
            t_pats = [t_pats]
        if t_pats:
            for _, trp in iter_files(root, t_pats, excludes, glob_cache):
                explicit_tests.add(normalize_rel(trp))

        pats = mod.get("paths") or []
        if isinstance(pats, str):
            pats = [pats]
        mod_excl = excludes + list(mod.get("exclude") or [])
        matched = sorted(
            ((p, normalize_rel(rp)) for p, rp in iter_files(root, pats, mod_excl, glob_cache)),
            key=lambda x: x[1],
        )
        module_files[mid] = matched
        for _, rp in matched:
            owners = file_to_modules.setdefault(rp, [])
            if mid not in owners:
                owners.append(mid)

    return file_to_modules, module_files, explicit_tests


def collect_gd_class_names(module_files: dict[str, list[tuple[str, str]]],
                           explicit_tests: set[str]) -> dict[str, str]:
    classes: dict[str, str] = {}
    for files in module_files.values():
        for full_path, rel_path in files:
            if not rel_path.endswith(".gd") or is_test_path(rel_path, explicit_tests):
                continue
            try:
                with open(full_path, "r", encoding="utf-8", errors="replace") as f:
                    head = f.read(4096)
            except OSError:
                continue
            m = GD_CLASS_NAME_RE.search(head)
            if m:
                classes[m.group(1)] = rel_path
    return classes


def run_guard(root: str, state_path: str, target_files: list[str] | None = None,
              strict_deps: bool = False, loc_budget: int = LOC_EARLY_BUDGET_DEFAULT) -> dict:
    with open(state_path, encoding="utf-8") as handle:
        state = json.load(handle)

    root = os.path.abspath(root)
    modules = {m["id"]: m for m in (state.get("modules") or []) if isinstance(m, dict) and m.get("id")}
    bands = [b for b in (state.get("bands") or []) if isinstance(b, dict) and b.get("id") and not b.get("wire")]
    band_rank = {b["id"]: idx for idx, b in enumerate(bands)}
    band_meta = {b["id"]: b for b in bands}

    # Verification / ops / tooling bands naturally inspect upper layers
    exempt_observer_bands = {
        b["id"] for b in bands
        if any(tok in (b["id"].lower() + " " + str(b.get("t", "")).lower())
               for tok in ("verif", "test", "qa", "ops", "deploy", "验证", "测试", "部署", "维护"))
    }

    boundary_rules = (state.get("meta") or {}).get("boundaryRules") or []
    file_to_modules, module_files, explicit_tests = build_module_index(root, state)
    known_files = set(file_to_modules)
    godot_roots = find_godot_roots(root, list(known_files)) if any(
        f.endswith((".gd", ".tscn")) for f in known_files
    ) else []
    gd_classes = collect_gd_class_names(module_files, explicit_tests) if godot_roots is not None else {}

    normalized_targets = None
    focus_modules = set(modules)
    if target_files:
        normalized_targets = set()
        focus_modules = set()
        for raw in target_files:
            rel = normalize_rel(
                os.path.relpath(os.path.abspath(os.path.join(root, raw)), root)
                if not os.path.isabs(raw) else os.path.relpath(raw, root)
            )
            normalized_targets.add(rel)
            for mid in file_to_modules.get(rel, []):
                focus_modules.add(mid)
            # Also match against module path globs in case file is newly added
            if rel not in file_to_modules:
                for mid, mod in modules.items():
                    for pat in (mod.get("paths") or []):
                        pat_n = normalize_rel(pat)
                        if fnmatch.fnmatchcase(rel, pat_n) or PurePosixPath(rel).match(pat_n):
                            focus_modules.add(mid)

    layer_violations = []
    boundary_violations = []
    undeclared_deps = []
    seen_edge_keys = set()
    observed_graph: dict[str, set[str]] = {mid: set(modules[mid].get("deps") or []) & set(modules) for mid in modules}

    for mid in sorted(focus_modules):
        mod = modules[mid]
        declared_deps = set(mod.get("deps") or [])
        src_band = mod.get("band", "")
        src_rank = band_rank.get(src_band)

        for full_path, rel_path in module_files.get(mid, []):
            if normalized_targets is not None and rel_path not in normalized_targets:
                continue
            if is_test_path(rel_path, explicit_tests):
                continue

            for target_rel, line_no, expr in extract_file_imports(
                full_path, rel_path, known_files, godot_roots, gd_classes
            ):
                target_owners = file_to_modules.get(target_rel, [])
                if not target_owners or mid in target_owners:
                    # Shared/overlapping file or intra-module import
                    continue
                for dst_id in target_owners:
                    observed_graph.setdefault(mid, set()).add(dst_id)
                    dst_mod = modules[dst_id]
                    dst_band = dst_mod.get("band", "")
                    dst_rank = band_rank.get(dst_band)

                    # 1. Explicit meta.boundaryRules check (always enforced)
                    matched_rule = None
                    for rule in boundary_rules:
                        if not isinstance(rule, dict):
                            continue
                        frm = rule.get("from")
                        forbid = set(rule.get("forbid") or [])
                        if frm in {mid, src_band} and (dst_id in forbid or dst_band in forbid):
                            matched_rule = rule
                            break
                    if matched_rule is not None:
                        key = ("rule", mid, dst_id, rel_path, line_no)
                        if key not in seen_edge_keys:
                            seen_edge_keys.add(key)
                            boundary_violations.append({
                                "code": "BOUNDARY_RULE_VIOLATION",
                                "fromModule": mid,
                                "toModule": dst_id,
                                "fromBand": src_band,
                                "toBand": dst_band,
                                "location": f"{rel_path}:{line_no}",
                                "targetFile": target_rel,
                                "expression": expr,
                                "reason": matched_rule.get("reason") or f"{frm} forbids importing {dst_id}",
                            })
                        continue

                    if dst_id in declared_deps:
                        continue

                    # 2. Undeclared reverse-layer or cross-tier direct persistence jump
                    is_reverse = (
                        src_rank is not None
                        and dst_rank is not None
                        and src_rank > dst_rank
                        and src_band not in exempt_observer_bands
                    )
                    src_tier = (band_meta.get(src_band) or {}).get("tier")
                    dst_is_storage = any(
                        tok in (dst_band.lower() + " " + str((band_meta.get(dst_band) or {}).get("t", "")).lower())
                        for tok in ("storage", "persist", "持久化", "存储")
                    )
                    is_fe_to_storage = (src_tier == "fe" and dst_is_storage)

                    if is_reverse or is_fe_to_storage:
                        key = ("layer", mid, dst_id, rel_path)
                        if key not in seen_edge_keys:
                            seen_edge_keys.add(key)
                            reason = (
                                f"前端层 ({src_band}) 禁止未声明直连持久化层 ({dst_band})"
                                if is_fe_to_storage else
                                f"下层模块 ({src_band}) 反向引用上层模块 ({dst_band}) 且未在 deps 声明"
                            )
                            layer_violations.append({
                                "code": "LAYER_VIOLATION",
                                "fromModule": mid,
                                "toModule": dst_id,
                                "fromBand": src_band,
                                "toBand": dst_band,
                                "location": f"{rel_path}:{line_no}",
                                "targetFile": target_rel,
                                "expression": expr,
                                "reason": reason,
                            })
                    else:
                        key = ("undeclared", mid, dst_id)
                        if key not in seen_edge_keys:
                            seen_edge_keys.add(key)
                            undeclared_deps.append({
                                "code": "UNDECLARED_DEP",
                                "fromModule": mid,
                                "toModule": dst_id,
                                "location": f"{rel_path}:{line_no}",
                                "targetFile": target_rel,
                                "expression": expr,
                            })

    # 3. Module-level cycles (scoped to focus_modules if --files was passed)
    all_cycles = tarjan_cycles(observed_graph)
    cycles = [
        cyc for cyc in all_cycles
        if not target_files or any(m in focus_modules for m in cyc)
    ]

    # 4. Capacity checks on focus_modules
    loc_violations = []
    loc_budget_warnings = []
    loc_warnings = []
    for mid in sorted(focus_modules):
        loc = 0
        for full_path, rel_path in module_files.get(mid, []):
            try:
                with open(full_path, "rb") as f:
                    loc += source_lines(rel_path, f.read())
            except OSError:
                pass
        if loc > MODULE_LOC_LIMIT:
            loc_violations.append({
                "id": mid, "loc": loc, "limit": MODULE_LOC_LIMIT,
                "overBy": loc - MODULE_LOC_LIMIT,
            })
        elif loc >= loc_budget:
            loc_budget_warnings.append({
                "id": mid, "loc": loc, "limit": MODULE_LOC_LIMIT,
                "remaining": MODULE_LOC_LIMIT - loc,
            })
        elif loc >= MODULE_LOC_WARNING:
            loc_warnings.append({
                "id": mid, "loc": loc, "warningAt": MODULE_LOC_WARNING,
            })

    blocking = (
        bool(boundary_violations)
        or bool(layer_violations)
        or bool(loc_violations)
        or (strict_deps and bool(undeclared_deps))
    )

    return {
        "status": "FAIL" if blocking else ("WARN" if (loc_budget_warnings or undeclared_deps or cycles) else "PASS"),
        "blocking": blocking,
        "checkedModules": len(focus_modules),
        "totalModules": len(modules),
        "boundaryViolations": boundary_violations,
        "layerViolations": layer_violations,
        "undeclaredDeps": undeclared_deps,
        "cycles": cycles,
        "locViolations": loc_violations,
        "locBudgetWarnings": loc_budget_warnings,
        "locWarnings": loc_warnings,
    }


def format_text(report: dict) -> str:
    lines = [
        f"[guard] status={report['status']} "
        f"(checked {report['checkedModules']}/{report['totalModules']} modules)"
    ]
    for v in report["boundaryViolations"] + report["layerViolations"]:
        lines.append(
            f"  ✗ {v['code']} [{v['fromModule']} -> {v['toModule']}] "
            f"at {v['location']} ({v['expression']}): {v['reason']}"
        )
    for lv in report["locViolations"]:
        lines.append(
            f"  ✗ MODULE_LOC_EXCEEDED [{lv['id']}]: {lv['loc']} > {lv['limit']} lines (+{lv['overBy']})"
        )
    for bw in report["locBudgetWarnings"]:
        lines.append(
            f"  ⚠ MODULE_LOC_NEAR_LIMIT [{bw['id']}]: {bw['loc']}/{bw['limit']} lines "
            f"(only {bw['remaining']} lines remaining before hard block)"
        )
    for cyc in report["cycles"]:
        lines.append("  ⚠ DEPENDENCY_CYCLE: " + " -> ".join(cyc + [cyc[0]]))
    for u in report["undeclaredDeps"][:15]:
        lines.append(
            f"  ! UNDECLARED_DEP [{u['fromModule']} -> {u['toModule']}] at {u['location']}"
        )
    if len(report["undeclaredDeps"]) > 15:
        lines.append(f"  ... and {len(report['undeclaredDeps']) - 15} more undeclared module edges")
    return "\n".join(lines)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

    ap = argparse.ArgumentParser(description="Fast architecture boundary and LoC budget guard")
    ap.add_argument("--root", default=".", help="project root")
    ap.add_argument("--state", help="path to modules.json (default: <root>/.codemap/modules.json)")
    ap.add_argument("--files", nargs="*", default=[],
                    help="optional changed file paths (space or comma separated) for incremental check")
    ap.add_argument("--if-present", action="store_true",
                    help="exit 0 cleanly when .codemap/modules.json does not exist")
    ap.add_argument("--strict-deps", action="store_true",
                    help="treat undeclared forward cross-module imports as blocking failures")
    ap.add_argument("--loc-budget", type=int, default=LOC_EARLY_BUDGET_DEFAULT,
                    help=f"early warning source-line budget before 5000 limit (default: {LOC_EARLY_BUDGET_DEFAULT})")
    ap.add_argument("--format", choices=["json", "text"], default="text")
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    state_path = os.path.abspath(args.state) if args.state else os.path.join(root, ".codemap", "modules.json")
    if not os.path.isfile(state_path):
        if args.if_present:
            out = {"status": "SKIPPED_NO_CODEMAP", "blocking": False, "statePath": state_path}
            print(json.dumps(out, ensure_ascii=False) if args.format == "json" else "[guard] skipped (no .codemap/modules.json)")
            return
        raise SystemExit(f"guard: ERROR — state file not found: {state_path}")

    flat_files: list[str] = []
    for item in args.files or []:
        for part in str(item).split(","):
            part = part.strip()
            if part:
                flat_files.append(part)

    report = run_guard(
        root=root,
        state_path=state_path,
        target_files=flat_files or None,
        strict_deps=args.strict_deps,
        loc_budget=args.loc_budget,
    )
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_text(report))
    if report["blocking"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
