#!/usr/bin/env python3
"""Immutable version snapshots for architecture-review.

The live ``.codemap/modules.json`` remains the mutable source of truth.  This tool
publishes immutable, hash-chained audit snapshots under
``.codemap/versions/audit-vNNNN`` and detects project drift without requiring Git.

Commands:
  status  --root <project>
  publish --root <project> [--mode full|incremental|expanded_incremental]
  verify  --root <project>

Stdlib only; Python 3.9+.
"""

import argparse
import contextlib
import datetime
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

from aggregate_repair import protect_aggregates
from audit_contract import (
    AuditContract,
    AuditContractError,
    AuditSchemaRegistry,
    CANONICAL_DIMENSIONS,
    CANONICAL_LENSES,
    STATE_SCHEMA_VERSION,
    format_contract_error,
)
from audit_state import AuditStateRepository
from ledger import build_maintenance_ledger, issue_delta, issue_records
from repair_proof import progress, validate_bundle
from repair_gate import (PENDING_FILE, protected_aggregate_history, validate_repair,
                         withdrawn_freezes)
from version_snapshot import (
    SCHEMA_VERSION,
    SENSITIVE_NAMES,
    SENSITIVE_SUFFIXES,
    SNAPSHOT_CACHE_SCHEMA,
    SOURCE_EXCLUDES,
    SOURCE_FILE_EXCLUDES,
    VERSION_RE,
    _load_snapshot_cache,
    _save_snapshot_cache,
    _snapshot_cache_path,
    architecture_state_view,
    codemap_paths,
    collect_source_snapshot,
    detect_project_type,
    exact_audit_outputs,
    fail,
    is_sensitive,
    latest_paths,
    load_index,
    normalize_rel,
    now_iso,
    output_paths,
    path_excluded,
    project_snapshot_excludes,
    read_json,
    rel_if_inside,
    semantic_manifest_summary,
    sha256_file,
    snapshot_delta,
    snapshot_fingerprint,
    stable_json_hash,
    write_json,
    write_json_atomic,
)
from version_verify import (
    markdown_archive,
    verify_repository as _verify_repository,
    verify_retained_semantics,
    verify_snapshot,
)

TOOL_VERSION = "2.3"
MODES = {"full", "incremental", "expanded_incremental"}


def next_version(versions_root, index):
    nums = []
    for item in index.get("versions", []):
        match = VERSION_RE.match(str(item.get("version", "")))
        if match:
            nums.append(int(match.group(1)))
    if os.path.isdir(versions_root):
        for name in os.listdir(versions_root):
            match = VERSION_RE.match(name)
            if match:
                nums.append(int(match.group(1)))
    return "audit-v{:04d}".format((max(nums) if nums else 0) + 1)


def run_scan(root, state_path, use_cache=True):
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scan.py")
    cmd = [sys.executable, script, "--root", root, "--state", state_path]
    if not use_cache:
        cmd.append("--no-cache")
    proc = subprocess.run(
        cmd,
        capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    if proc.returncode != 0:
        fail("scan.py failed: " + (proc.stderr.strip() or proc.stdout.strip()))
    try:
        return json.loads(proc.stdout)
    except ValueError:
        fail("scan.py returned invalid JSON")


def module_map(state):
    return {m.get("id"): m for m in state.get("modules", []) if m.get("id")}


def module_delta(previous_state, current_state):
    old = module_map(previous_state or {})
    new = module_map(current_state)
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    content_changed = sorted(
        mid for mid in set(old) & set(new)
        if old[mid].get("contentHash") != new[mid].get("contentHash")
    )
    audit_changed = sorted(
        mid for mid in set(old) & set(new)
        if any(old[mid].get(k) != new[mid].get(k)
               for k in ("score", "grade", "tags", "findings", "auditedHash"))
    )
    return {
        "added": added,
        "removed": removed,
        "contentChanged": content_changed,
        "auditChanged": audit_changed,
    }


def keyed_state_delta(previous_state, current_state, key):
    old = {str(item.get("id")): item for item in (previous_state or {}).get(key, []) if item.get("id")}
    new = {str(item.get("id")): item for item in (current_state or {}).get(key, []) if item.get("id")}
    return {
        "added": sorted(set(new) - set(old)),
        "removed": sorted(set(old) - set(new)),
        "changed": sorted(
            item_id for item_id in set(old) & set(new)
            if stable_json_hash(old[item_id]) != stable_json_hash(new[item_id])
        ),
    }


def architecture_delta(previous_state, current_state):
    return {
        "dimensions": keyed_state_delta(previous_state, current_state, "architectureDimensions"),
        "lenses": keyed_state_delta(previous_state, current_state, "architectureLenses"),
    }


def architecture_delta_count(delta):
    return sum(len(values) for group in delta.values() for values in group.values())


def validate_complete_audit_state(state, contract):
    """Validate every publishable semantic fact through the shared contract."""
    try:
        contract.validate_publishable_state(state)
    except AuditContractError as exc:
        fail(format_contract_error(exc))


def reverse_dependency_scope(state, changed_ids):
    """Return direct and transitive consumers for incremental-audit scoping."""
    modules = module_map(state)
    changed = sorted(mid for mid in set(changed_ids) if mid in modules)
    reverse = {mid: set() for mid in modules}
    for mid, mod in modules.items():
        declared = (mod.get("reviewMeta") or {}).get("dependsOn") or []
        deps = set(mod.get("deps") or []) | {spec.split(":", 1)[0].strip() for spec in declared}
        for dep in deps:
            if dep in reverse:
                reverse[dep].add(mid)
    direct = sorted({consumer for mid in changed for consumer in reverse.get(mid, set())}
                    - set(changed))
    seen = set(changed)
    queue = list(changed)
    while queue:
        current = queue.pop(0)
        for consumer in sorted(reverse.get(current, set())):
            if consumer not in seen:
                seen.add(consumer)
                queue.append(consumer)
    transitive = sorted(seen - set(changed) - set(direct))
    return {
        "changedModules": changed,
        "directConsumers": direct,
        "transitiveConsumers": transitive,
        "suggestedAuditScope": changed + direct,
    }


# issue_records and issue_delta are imported from ledger.py (line-drift-resistant)


def flatten_values(values):
    result = []
    for value in values or []:
        for item in str(value).split(","):
            item = item.strip()
            if item and item not in result:
                result.append(item)
    return result


def glob_matches(path, pattern):
    path = normalize_rel(path)
    pattern = normalize_rel(pattern)
    return (fnmatch.fnmatchcase(path, pattern)
            or PurePosixPath(path).match(pattern)
            or (pattern.startswith("**/") and fnmatch.fnmatchcase(path, pattern[3:])))


def map_changed_files_to_modules(changed_files, state):
    mapped = {}
    unmapped = []
    modules = state.get("modules", [])
    # PurePosixPath.match 的字面路径也匹配后缀，不能只做全路径字典查找。
    # 将这些后缀一次建索引；只有真正的通配/特殊模式保留原匹配器。
    literals = {}
    wildcard_modules = []
    for index, mod in enumerate(modules):
        patterns = mod.get("paths") or []
        if isinstance(patterns, str):
            patterns = [patterns]
        if any(not PurePosixPath(normalize_rel(pattern)).parts for pattern in patterns):
            # 特殊/无效模式保留原顺序及短路/错误行为。
            wildcard_modules.append((index, patterns))
            continue
        wildcards = []
        for pattern in patterns:
            normalized = normalize_rel(pattern)
            parts = PurePosixPath(normalized).parts
            if parts and not any(ch in normalized for ch in "*?["):
                literals.setdefault(parts, set()).add(index)
            else:
                wildcards.append(pattern)
        if wildcards:
            wildcard_modules.append((index, wildcards))
    for path in changed_files:
        parts = PurePosixPath(normalize_rel(path)).parts
        indices = set()
        for start in range(len(parts)):
            indices.update(literals.get(parts[start:], ()))
        for index, patterns in wildcard_modules:
            if index not in indices and any(glob_matches(path, pat) for pat in patterns):
                indices.add(index)
        owners = [modules[index].get("id") for index in sorted(indices)]
        if owners:
            mapped[path] = owners
        else:
            unmapped.append(path)
    return mapped, sorted(unmapped)


def score_summary(state):
    modules = state.get("modules", [])
    scored = [m for m in modules if m.get("score") is not None]
    grades = {g: 0 for g in ("A", "B", "C", "D", "F")}
    severities = {s: 0 for s in ("HIGH", "MED", "LOW")}
    for mod in scored:
        grade = mod.get("grade")
        if grade in grades:
            grades[grade] += 1
        for finding in mod.get("findings") or []:
            sev = finding.get("sev")
            if sev in severities:
                severities[sev] += 1
    average = round(sum(m["score"] for m in scored) / len(scored), 2) if scored else None
    return {
        "moduleCount": len(modules),
        "scoredModules": len(scored),
        "averageScore": average,
        "gradeCounts": grades,
        "findingCounts": severities,
    }


@contextlib.contextmanager
def version_lock(codemap):
    os.makedirs(codemap, exist_ok=True)
    path = os.path.join(codemap, "version.lock")
    token = str(uuid.uuid4())
    payload = {"token": token, "pid": os.getpid(), "createdAt": now_iso()}
    try:
        with open(path, "x", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
    except FileExistsError:
        fail("another audit version writer holds .codemap/version.lock")
    try:
        yield
    finally:
        try:
            current = read_json(path)
            if current.get("token") == token:
                os.unlink(path)
        except (OSError, ValueError, TypeError):
            pass


def current_context(root, codemap, state_path, use_cache=True):
    if not os.path.isfile(state_path):
        return {"needsInit": True, "projectType": detect_project_type(root)}
    state = read_json(state_path)
    html_path, md_path = output_paths(root, state_path, state)
    exact = exact_audit_outputs(root, state_path, html_path, md_path)
    exact.update(project_snapshot_excludes(state))
    versions_root = os.path.join(codemap, "versions")
    index = load_index(versions_root)
    latest_base, _, latest_snapshot_path = latest_paths(versions_root, index)
    previous_snapshot = read_json(latest_snapshot_path) if latest_snapshot_path and os.path.isfile(latest_snapshot_path) else None
    cache_path = _snapshot_cache_path(codemap) if use_cache else None
    current_snapshot = collect_source_snapshot(
        root, previous_snapshot, exact, cache_path=cache_path, use_cache=use_cache)
    source_delta = snapshot_delta(previous_snapshot, current_snapshot)
    scan_report = run_scan(root, state_path, use_cache=use_cache)
    previous_state = None
    if latest_base:
        previous_state_path = os.path.join(latest_base, "modules.json")
        if os.path.isfile(previous_state_path):
            previous_state = read_json(previous_state_path)
    mod_delta = module_delta(previous_state, state)
    arch_delta = architecture_delta(previous_state, state)
    changed_files = source_delta["added"] + source_delta["modified"] + source_delta["removed"]
    mapped, unmapped = map_changed_files_to_modules(changed_files, state)
    changed_module_ids = set(scan_report["extended_needs_audit"])
    changed_module_ids.update(mod_delta.get("added", []))
    changed_module_ids.update(mod_delta.get("contentChanged", []))
    for owners in mapped.values():
        changed_module_ids.update(mid for mid in owners if mid)
    affected = reverse_dependency_scope(state, changed_module_ids)
    return {
        "needsInit": False,
        "projectType": detect_project_type(root),
        "state": state,
        "statePath": state_path,
        "htmlPath": html_path,
        "mdPath": md_path,
        "exactExcludes": exact,
        "versionsRoot": versions_root,
        "index": index,
        "latestBase": latest_base,
        "previousSnapshot": previous_snapshot,
        "currentSnapshot": current_snapshot,
        "sourceDelta": source_delta,
        "scan": scan_report,
        "previousState": previous_state,
        "moduleDelta": mod_delta,
        "architectureDelta": arch_delta,
        "mappedChangedFiles": mapped,
        "unmappedChangedFiles": unmapped,
        "affectedModules": affected,
    }


def cmd_status(args):
    root, codemap, state_path = codemap_paths(args.root, args.state)
    use_cache = not getattr(args, "no_cache", False)
    if os.path.isfile(state_path):
        versions_root = os.path.join(codemap, "versions")
        index = load_index(versions_root)
        if not index.get("latestVersion"):
            scan_report = run_scan(root, state_path, use_cache=use_cache)
            state = read_json(state_path)
            print(json.dumps({
                "status": "NEEDS_FULL_AUDIT",
                "projectType": detect_project_type(root),
                "statePath": state_path,
                "latestVersion": None,
                "activeVersion": None,
                "needsAudit": scan_report["extended_needs_audit"],
                "testStale": scan_report.get("test_stale", []),
                "contractStale": scan_report.get("contract_stale", []),
                "emptyModules": scan_report.get("empty", []),
                "locMismatches": scan_report["loc_mismatches"],
                "affectedModules": reverse_dependency_scope(
                    state, scan_report["extended_needs_audit"]),
                "maintenanceLedger": build_maintenance_ledger(state_path, state, scan_report=scan_report),
            }, ensure_ascii=False, indent=2))
            return
    ctx = current_context(root, codemap, state_path, use_cache=use_cache)
    if ctx.get("needsInit"):
        result = {
            "status": "NEEDS_FULL_AUDIT",
            "projectType": ctx["projectType"],
            "statePath": state_path,
        }
    else:
        delta_count = sum(ctx["sourceDelta"]["counts"][k] for k in ("added", "removed", "modified"))
        architecture_changed = architecture_delta_count(ctx["architectureDelta"]) > 0
        result = {
            "status": "UP_TO_DATE" if delta_count == 0 and not architecture_changed and ctx["scan"].get("up_to_date") else "NEEDS_INCREMENTAL_AUDIT",
            "projectType": ctx["projectType"],
            "latestVersion": ctx["index"].get("latestVersion"),
            "activeVersion": ctx["index"].get("activeVersion") or ctx["index"].get("latestVersion"),
            "sourceFingerprint": ctx["currentSnapshot"]["sourceFingerprint"],
            "sourceDelta": ctx["sourceDelta"],
            "needsAudit": ctx["scan"]["extended_needs_audit"],
            "testStale": ctx["scan"].get("test_stale", []),
            "contractStale": ctx["scan"].get("contract_stale", []),
            "emptyModules": ctx["scan"].get("empty", []),
            "locMismatches": ctx["scan"]["loc_mismatches"],
            "moduleDelta": ctx["moduleDelta"],
            "architectureDelta": ctx["architectureDelta"],
            "mappedChangedFiles": ctx["mappedChangedFiles"],
            "unmappedChangedFiles": ctx["unmappedChangedFiles"],
            "affectedModules": ctx["affectedModules"],
            "maintenanceLedger": build_maintenance_ledger(state_path, ctx["state"], scan_report=ctx["scan"]),
        }
    print(json.dumps(result, ensure_ascii=False, indent=2))


def effective_standard(state_path):
    project_standard = os.path.join(os.path.dirname(os.path.abspath(state_path)), "standard.json")
    if os.path.isfile(project_standard):
        return project_standard
    return os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "reference", "standard.json"))


def load_audit_contract(state_path):
    path = effective_standard(state_path)
    try:
        return AuditContract.from_path(path), path
    except (OSError, UnicodeError, ValueError) as exc:
        if isinstance(exc, AuditContractError):
            fail(format_contract_error(exc))
        fail("cannot load effective standard: " + str(exc))



def copy_artifact(src, dst):
    if not os.path.isfile(src):
        fail("required audit artifact missing: " + src)
    shutil.copy2(src, dst)


def default_template_path():
    return os.path.normpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "assets", "template.html"))


def render_staged_audit(stage, template_path):
    render_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "render.py")
    proc = subprocess.run(
        [sys.executable, render_script,
         "--state", os.path.join(stage, "modules.json"),
         "--template", template_path,
         "--out-html", os.path.join(stage, "codemap.html"),
         "--out-md", os.path.join(stage, "codemap.md"),
         "--standard", os.path.join(stage, "standard.json")],
        capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    if proc.returncode != 0:
        fail("render.py failed while staging: " + (proc.stderr.strip() or proc.stdout.strip()))


def atomic_copy(src, dst):
    """Copy one file through a same-directory temporary and atomic replace."""
    dst = os.path.abspath(dst)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-audit-", dir=os.path.dirname(dst))
    os.close(fd)
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def update_live_artifacts_and_index(codemap, replacements, versions_root, index):
    """Update mutable working artifacts and index as one recoverable transaction."""
    tx = tempfile.mkdtemp(prefix=".publish-transaction-", dir=codemap)
    backups = []
    index_path = os.path.join(versions_root, "index.json")
    try:
        for src, dst in replacements:
            existed = os.path.isfile(dst)
            backup = os.path.join(tx, "backup-{:03d}".format(len(backups)))
            if existed:
                shutil.copy2(dst, backup)
            backups.append((dst, backup, existed))
            atomic_copy(src, dst)
        write_json_atomic(index_path, index)
    except BaseException:
        for dst, backup, existed in reversed(backups):
            try:
                if existed and os.path.isfile(backup):
                    atomic_copy(backup, dst)
                elif not existed and os.path.isfile(dst):
                    os.unlink(dst)
            except OSError:
                pass
        raise
    else:
        shutil.rmtree(tx, ignore_errors=True)


def version_scope(args, state, mode, affected, architecture_change):
    explicit = flatten_values(getattr(args, "scope", []))
    if explicit:
        return explicit
    if mode == "full":
        return sorted(module_map(state)) + ["dimension:" + dim for dim in CANONICAL_DIMENSIONS]
    scope = list(affected.get("suggestedAuditScope") or [])
    for group, values in architecture_change.items():
        for key in ("added", "removed", "changed"):
            for item_id in values.get(key, []):
                token = "{}:{}".format("dimension" if group == "dimensions" else "lens", item_id)
                if token not in scope:
                    scope.append(token)
    return scope


def cmd_publish(args):
    root, codemap, state_path = codemap_paths(args.root, args.state)
    project_type = detect_project_type(root)
    if project_type == "unknown" and not args.allow_unknown:
        fail("project is not recognized as a website or game; use --allow-unknown only for an explicit audit")

    contract, standard_path = load_audit_contract(state_path)
    with version_lock(codemap), AuditStateRepository(state_path, contract).writer_lock():
        pending_path = Path(codemap) / PENDING_FILE
        ctx = current_context(root, codemap, state_path, use_cache=not pending_path.is_file())
        if ctx.get("needsInit"):
            fail("modules.json missing; run the full architecture-review init workflow first")
        state = ctx["state"]
        # Validate persisted audit meaning before interpreting scan freshness. This
        # preserves a stable semantic error for a forged auditedHash instead of
        # misclassifying it as ordinary source staleness.
        validate_complete_audit_state(state, contract)

        scan_report = ctx["scan"]
        if not args.allow_incomplete:
            if scan_report.get("needs_audit_count"):
                fail("stale/unaudited modules remain: " + ", ".join(scan_report.get("needs_audit", [])))
            if scan_report.get("empty"):
                fail("empty module paths remain: " + ", ".join(scan_report.get("empty", [])))
        if scan_report["test_stale"] or scan_report["contract_stale"]:
            fail("stale audit evidence remains: " + "; ".join(
                "{}: {}".format(label, ", ".join(scan_report[key]))
                for key, label in (("test_stale", "tests"), ("contract_stale", "upstream contracts"))
                if scan_report[key]
            ))
        latest_version = ctx["index"].get("latestVersion")
        pending = read_json(pending_path) if pending_path.is_file() else None
        completed = next((entry for entry in ctx["index"]["versions"]
                          if pending and entry.get("repairToken") == pending["token"]), None)
        if completed:
            if args.repair_evidence:
                expected = args.expected_baseline or pending["baseline"]
                completed_state = read_json(os.path.join(
                    ctx["versionsRoot"], completed["version"], "modules.json"))
                if (expected != pending["baseline"] or read_json(args.repair_evidence)
                        != completed_state["repairReview"]["acceptance"]):
                    fail("repair retry does not match the completed acceptance and baseline")
                print(json.dumps({"status": "ALREADY_PUBLISHED", "version": completed["version"]}))
                return
            pending = None
        try:
            if progress(ctx["index"]):
                fail("上一修复尚未汇报，请先执行 repair_gate.py report")
        except (KeyError, TypeError, ValueError) as exc:
            fail(str(exc))
        if args.expected_baseline is not None:
            expected = args.expected_baseline.strip()
            expected = None if expected.lower() in {"", "none", "null"} else expected
            if expected != latest_version:
                fail("expected baseline {!r}, found {!r}".format(expected, latest_version))

        if bool(pending) != bool(args.repair_evidence) or (args.trigger == "authorized_repair" and not pending):
            fail("active repair requires --repair-evidence and a frozen baseline")
        if pending and verify_repository(root, codemap, state_path, check_live=False)["errors"]:
            fail("修复前须通过留版历史核验")
        if pending and (args.force or args.allow_incomplete):
            fail("repair publication cannot relax completeness or force a duplicate")

        try:
            groups = protected_aggregate_history(
                ctx["index"], ctx["versionsRoot"], list(withdrawn_freezes(codemap)))
            allowed = None
            if pending and pending.get("aggregate"):
                group = pending["aggregate"]
                groups[group["parent"]] = group
                allowed = {"parent": group["parent"], "action": group["action"], "issues": set(pending["issues"])}
            protect_aggregates(ctx, groups, allowed)
        except (ValueError, KeyError, OSError) as exc:
            fail(str(exc))

        html_path, md_path = ctx["htmlPath"], ctx["mdPath"]

        previous_state = ctx["previousState"] or {}
        same_source = ctx["sourceDelta"]["counts"]["added"] == 0 \
            and ctx["sourceDelta"]["counts"]["removed"] == 0 \
            and ctx["sourceDelta"]["counts"]["modified"] == 0
        same_architecture = bool(previous_state) and (
            stable_json_hash(architecture_state_view(previous_state))
            == stable_json_hash(architecture_state_view(state))
        )
        loc_mismatches = scan_report["loc_mismatches"]
        if latest_version and same_source and same_architecture and not (pending or args.force or loc_mismatches):
            print(json.dumps({
                "status": "NO_DELTA",
                "latestVersion": latest_version,
                "activeVersion": ctx["index"].get("activeVersion") or latest_version,
                "sourceFingerprint": ctx["currentSnapshot"]["sourceFingerprint"],
            }, ensure_ascii=False, indent=2))
            return

        versions_root = ctx["versionsRoot"]
        module_size = scan_report["module_size"]
        if module_size["violations"]:
            details = ", ".join(
                "{} ({} lines)".format(module["id"], module["loc"])
                for module in module_size["violations"]
            )
            fail("module source line limit exceeded (max {}): {}".format(
                module_size["max_loc"], details))
        if loc_mismatches:
            details = ", ".join(
                "{scope}: {stored} -> {actual}".format(**item) for item in loc_mismatches
            )
            fail("stored source line counts differ from live scan: "
                 + details + "; run scan.py --write before publishing")

        os.makedirs(versions_root, exist_ok=True)
        version = next_version(versions_root, ctx["index"])
        base_version = latest_version
        mode = args.mode or ("full" if not base_version else "incremental")
        if mode not in MODES:
            fail("invalid audit mode: " + str(mode))
        if not base_version:
            mode = "full"
        architecture_change = ctx["architectureDelta"]
        affected = ctx["affectedModules"]
        scope = version_scope(args, state, mode, affected, architecture_change)
        issue_changes = issue_delta(previous_state, state)
        receipt_state = dict(state)
        receipt_state.pop("repairReview", None)
        repair = None
        if pending:
            try:
                repair = validate_repair(ctx, contract, pending, read_json(args.repair_evidence), version)
            except (ValueError, KeyError, OSError, TypeError, AttributeError) as exc:
                fail(str(exc))
            receipt_state["repairReview"] = repair
            scope = sorted(set(scope) | repair["modules"].keys())
            args.trigger = "authorized_repair"
        created_at = now_iso()
        try:
            semantic_receipt = contract.build_preflight_receipt(
                receipt_state,
                ctx["currentSnapshot"]["sourceFingerprint"],
                flatten_values(args.gate),
                scope,
                base_version,
                mode,
                project_type,
                created_at,
            )
        except AuditContractError as exc:
            fail(format_contract_error(exc))
        published_state = json.loads(json.dumps(receipt_state, ensure_ascii=False))
        published_state["schemaVersion"] = semantic_receipt["stateSchemaVersion"]
        published_state["semanticValidation"] = semantic_manifest_summary(semantic_receipt)
        published_state["auditVersion"] = {
            "version": version,
            "mode": mode,
            "baseline": base_version,
            "trigger": args.trigger,
            "scope": scope,
            "createdAt": created_at,
            "sourceFingerprint": ctx["currentSnapshot"]["sourceFingerprint"],
        }
        published_state["auditDelta"] = issue_changes if base_version else None

        stage = tempfile.mkdtemp(prefix=".staging-{}-".format(version), dir=versions_root)
        target = os.path.join(versions_root, version)
        if os.path.exists(target):
            fail("refusing to overwrite existing version: " + version)

        try:
            write_json(os.path.join(stage, "modules.json"), published_state)
            copy_artifact(standard_path, os.path.join(stage, "standard.json"))
            staged_standard = read_json(os.path.join(stage, "standard.json"))
            if stable_json_hash(staged_standard) != contract.standard_fingerprint:
                fail("STANDARD_DRIFT detected while publishing; no version was promoted")
            write_json(os.path.join(stage, "semantic-receipt.json"), semantic_receipt)
            config = os.path.join(os.path.dirname(state_path), "config.json")
            if os.path.isfile(config):
                copy_artifact(config, os.path.join(stage, "config.json"))
            template_path = os.path.abspath(args.template or default_template_path())
            if not os.path.isfile(template_path):
                fail("render template missing: " + template_path)
            render_staged_audit(stage, template_path)

            write_json(os.path.join(stage, "source-snapshot.json"), ctx["currentSnapshot"])
            write_json(os.path.join(stage, "delta.json"), {
                "schemaVersion": SCHEMA_VERSION,
                "baseVersion": base_version,
                "source": ctx["sourceDelta"],
                "modules": ctx["moduleDelta"],
                "architecture": architecture_change,
                "issues": issue_changes,
                "affectedModules": affected,
                "scope": scope,
                "mappedChangedFiles": ctx["mappedChangedFiles"],
                "unmappedChangedFiles": ctx["unmappedChangedFiles"],
            })

            artifact_hashes = {}
            for name in sorted(os.listdir(stage)):
                path = os.path.join(stage, name)
                if os.path.isfile(path):
                    artifact_hashes[name] = sha256_file(path)

            base_manifest_sha = None
            if ctx["index"].get("versions"):
                base_manifest_sha = ctx["index"]["versions"][-1].get("manifestSha256")
            manifest = {
                "schemaVersion": SCHEMA_VERSION,
                "version": version,
                "baseVersion": base_version,
                "baseManifestSha256": base_manifest_sha,
                "mode": mode,
                "trigger": args.trigger,
                "scope": scope,
                "expectedBaseline": args.expected_baseline,
                "validationGates": flatten_values(args.gate),
                "semanticValidation": semantic_manifest_summary(semantic_receipt),
                "toolVersion": TOOL_VERSION,
                "createdAt": created_at,
                "projectRoot": root,
                "projectType": project_type,
                "sourceFingerprint": ctx["currentSnapshot"]["sourceFingerprint"],
                "sourceFileCount": ctx["currentSnapshot"]["fileCount"],
                "sourceBytes": ctx["currentSnapshot"]["totalBytes"],
                "scoreSummary": score_summary(state),
                "auditComplete": scan_report.get("needs_audit_count", 0) == 0 and not scan_report.get("empty"),
                "sourceDeltaCounts": ctx["sourceDelta"]["counts"],
                "changedModules": sorted(set(
                    ctx["moduleDelta"]["added"]
                    + ctx["moduleDelta"]["removed"]
                    + ctx["moduleDelta"]["contentChanged"]
                    + ctx["moduleDelta"]["auditChanged"]
                )),
                "affectedModules": affected,
                "architectureDelta": architecture_change,
                "issueDelta": issue_changes,
                "unmappedChangedFiles": ctx["unmappedChangedFiles"],
                "artifacts": artifact_hashes,
            }
            if repair:
                manifest["proofVersion"] = 1
                manifest["repairToken"] = repair["token"]
            if repair and repair.get("aggregate"):
                manifest["aggregateParent"] = repair["aggregate"]["parent"]
            write_json(os.path.join(stage, "manifest.json"), manifest)

            # Re-read both product source and live audit artifacts. .codemap itself is
            # excluded, so only a real source mutation can change this fingerprint.
            stable_snapshot = collect_source_snapshot(
                root, ctx["currentSnapshot"], ctx["exactExcludes"], use_cache=False)
            if stable_snapshot["sourceFingerprint"] != ctx["currentSnapshot"]["sourceFingerprint"]:
                fail("SOURCE_DRIFT detected while publishing; no version was promoted")
            staged_path = stage
            os.replace(stage, target)
            stage = None
            manifest_sha = sha256_file(os.path.join(target, "manifest.json"))
            index = ctx["index"]
            entry = {
                "version": version,
                "createdAt": manifest["createdAt"],
                "mode": mode,
                "trigger": args.trigger,
                "sourceFingerprint": manifest["sourceFingerprint"],
                "manifestSha256": manifest_sha,
                "auditComplete": manifest["auditComplete"],
                "semanticValid": True,
                "contractFingerprint": semantic_receipt["contractFingerprint"],
            }
            if repair:
                entry["proofVersion"] = 1
                entry["repairToken"] = repair["token"]
                if repair.get("aggregate"):
                    entry["aggregateParent"] = repair["aggregate"]["parent"]
            index["schemaVersion"] = SCHEMA_VERSION
            index["latestVersion"] = version
            index["activeVersion"] = version
            index.setdefault("versions", []).append(entry)
            index.setdefault("rollbacks", [])
            from render import render_site
            try:
                with tempfile.TemporaryDirectory(prefix=".site-", dir=codemap) as site_stage:
                    site = Path(site_stage) / "audit-site.html"
                    site.write_text(render_site(index, os.path.relpath(html_path, codemap),
                                                state.get("meta", {}).get("project", "项目"), versions_root),
                                    encoding="utf-8")
                    update_live_artifacts_and_index(
                        codemap,
                        [(os.path.join(target, "modules.json"), state_path),
                         (os.path.join(target, "codemap.html"), html_path),
                         (os.path.join(target, "codemap.md"), md_path),
                         (str(site), os.path.join(codemap, site.name))],
                        versions_root, index,
                    )
            except BaseException:
                os.replace(target, staged_path)
                raise
            if args.open_dashboard:
                import webbrowser
                webbrowser.open((Path(codemap) / "audit-site.html").as_uri())
            print(json.dumps({
                "status": "PUBLISHED",
                "version": version,
                "mode": mode,
                "path": target,
                "manifestSha256": manifest_sha,
                "semanticValidation": manifest["semanticValidation"],
                "scope": scope,
                "sourceDeltaCounts": manifest["sourceDeltaCounts"],
                "changedModules": manifest["changedModules"],
                "affectedModules": affected,
                "unmappedChangedFiles": manifest["unmappedChangedFiles"],
            }, ensure_ascii=False, indent=2))
        finally:
            # Failed staging is intentionally preserved for diagnosis. Successful
            # publication atomically moves it to the immutable target directory.
            pass



def verify_repository(root, codemap, state_path, check_live=True):
    return _verify_repository(root, codemap, state_path, check_live=check_live, context_provider=current_context)


def cmd_verify(args):
    root, codemap, state_path = codemap_paths(args.root, args.state)
    result = verify_repository(root, codemap, state_path, check_live=True)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["errors"]:
        raise SystemExit(1)


def cmd_rollback(args):
    root, codemap, state_path = codemap_paths(args.root, args.state)
    versions_root = os.path.join(codemap, "versions")
    reason = args.reason.strip()
    if not reason:
        fail("rollback requires a non-empty reason")
    with version_lock(codemap):
        index = load_index(versions_root)
        listed = [item.get("version") for item in index.get("versions", [])]
        if args.to not in listed:
            fail("rollback target is not a published version: " + args.to)
        history = verify_repository(root, codemap, state_path, check_live=False)
        if history["errors"]:
            fail("rollback target/history verification failed: " + "; ".join(history["errors"]))
        current_active = index.get("activeVersion") or index.get("latestVersion")
        pending_path = Path(codemap) / PENDING_FILE
        if pending_path.is_file() and not any(
                entry.get("repairToken") == read_json(pending_path).get("token")
                for entry in index["versions"]):
            fail("finish the frozen repair before rollback")
        if progress(index):
            fail("上一修复尚未汇报，请先执行 repair_gate.py report")
        if current_active == args.to:
            print(json.dumps({
                "status": "ALREADY_ACTIVE",
                "activeVersion": current_active,
                "latestVersion": index.get("latestVersion"),
            }, ensure_ascii=False, indent=2))
            return

        target = os.path.join(versions_root, args.to)
        manifest = read_json(os.path.join(target, "manifest.json"))
        if not manifest.get("auditComplete"):
            fail("rollback target is not a complete audit: " + args.to)
        target_state = read_json(os.path.join(target, "modules.json"))
        html_path, md_path = output_paths(root, state_path, target_state)
        replacements = [
            (os.path.join(target, "modules.json"), state_path),
            (os.path.join(target, "codemap.md"), md_path),
        ]
        for optional in ("standard.json", "config.json"):
            source = os.path.join(target, optional)
            if os.path.isfile(source):
                replacements.append((source, os.path.join(codemap, optional)))
        record = {
            "fromVersion": current_active,
            "toVersion": args.to,
            "reason": reason,
            "createdAt": now_iso(),
        }
        index["activeVersion"] = args.to
        index.setdefault("rollbacks", []).append(record)
        from render import project_archive, render_site
        with tempfile.TemporaryDirectory(prefix=".site-", dir=codemap) as stage:
            page = Path(target) / "codemap.html"
            if markdown_archive(manifest):
                page = Path(stage) / "codemap.html"
                page.write_text(project_archive(target), encoding="utf-8")
            site = Path(stage) / "audit-site.html"
            site.write_text(render_site(index, os.path.relpath(html_path, codemap),
                                        target_state.get("meta", {}).get("project", "项目"), versions_root),
                            encoding="utf-8")
            replacements.extend([(str(page), html_path), (str(site), os.path.join(codemap, site.name))])
            update_live_artifacts_and_index(codemap, replacements, versions_root, index)
        print(json.dumps({
            "status": "ROLLED_BACK",
            "activeVersion": args.to,
            "latestVersion": index.get("latestVersion"),
            "reason": reason,
        }, ensure_ascii=False, indent=2))


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

    parser = argparse.ArgumentParser(description="version architecture-review audits")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p):
        p.add_argument("--root", required=True, help="project root")
        p.add_argument("--state", help="modules.json path (default: <root>/.codemap/modules.json)")

    status = sub.add_parser("status", help="read-only drift and next-audit status")
    common(status)
    status.add_argument("--no-cache", action="store_true",
                        help="ignore .codemap/.snapshot-cache.json and .scan-cache.json")
    status.set_defaults(func=cmd_status)

    publish = sub.add_parser("publish", help="publish an immutable architecture-audit version")
    common(publish)
    publish.add_argument("--mode", choices=sorted(MODES))
    publish.add_argument("--trigger", default="automatic_project_change")
    publish.add_argument("--scope", action="append", default=[],
                         help="audited module/dimension id; repeat or comma-separate")
    publish.add_argument("--expected-baseline",
                         help="fail closed unless latestVersion matches (use 'none' for v0001)")
    publish.add_argument("--gate", action="append", default=[],
                         help="validation gate evidence recorded and fingerprinted; any *:fail value rejects")
    publish.add_argument("--repair-evidence", help="acceptance JSON for the active frozen repair")
    publish.add_argument("--template",
                         help="render template (default: architecture-review/assets/template.html)")
    publish.add_argument("--force", action="store_true", help="publish even with no source/audit delta")
    publish.add_argument("--allow-incomplete", action="store_true",
                          help="relax scan completeness only; semantic audit validation is never bypassed")
    publish.add_argument("--allow-unknown", action="store_true",
                         help="explicitly audit a non-detected project type")
    publish.add_argument("--open-dashboard", action="store_true", help="open the local version site after publish")
    publish.set_defaults(func=cmd_publish)

    verify = sub.add_parser(
        "verify",
        help="verify integrity, retained audit semantics, contract compatibility and current drift")
    common(verify)
    verify.set_defaults(func=cmd_verify)

    rollback = sub.add_parser("rollback",
                              help="restore the working audit view from a verified version without deleting history")
    common(rollback)
    rollback.add_argument("--to", required=True, help="published audit-vNNNN to activate")
    rollback.add_argument("--reason", required=True, help="human-readable rollback reason")
    rollback.set_defaults(func=cmd_rollback)

    args = parser.parse_args()
    try:
        args.func(args)
    except AuditContractError as exc:
        fail(format_contract_error(exc))


if __name__ == "__main__":
    main()
