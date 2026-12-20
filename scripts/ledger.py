#!/usr/bin/env python3
"""ledger.py — stable finding identities, cross-version aging ledger, and theme helpers.

Shared by version.py and render.py (stdlib only, read-only over historical versions).
"""

from __future__ import annotations

import json
import os
import re

from audit_contract import stable_json_hash
from audit_state import dependency_evidence_stale, test_evidence_stale

VERSION_RE = re.compile(r"^audit-v(\d{4})$")
LOC_LINE_SUFFIX_RE = re.compile(r":\d+(?:-\d+)?$")
COVERAGE_HEADLINE_RE = re.compile(r"^Review coverage\s*[:：]\s*(.+)$", re.IGNORECASE)
SEV_ORDER = {"HIGH": 3, "MED": 2, "LOW": 1}

LOC_WARN_THRESHOLD = 4000
LOC_BUDGET_THRESHOLD = 4800
LOC_HARD_LIMIT = 5000


def normalize_theme_pair(item):
    """Accept both [headline, body] pairs and {headline, body} dicts."""
    if isinstance(item, dict):
        h = item.get("headline")
        b = item.get("body")
        if isinstance(h, str) and isinstance(b, str):
            return h.strip(), b.strip()
        return None
    if isinstance(item, (list, tuple)) and len(item) == 2:
        h, b = item[0], item[1]
        if isinstance(h, str) and isinstance(b, str):
            return h.strip(), b.strip()
    return None


def split_report_themes(themes):
    """Separate cross-cutting report themes from legacy per-module Review coverage prose."""
    clean = []
    coverage_by_module = {}
    for raw in themes or []:
        pair = normalize_theme_pair(raw)
        if not pair:
            continue
        headline, body = pair
        m = COVERAGE_HEADLINE_RE.match(headline)
        if m:
            mod_id = m.group(1).strip()
            if mod_id:
                coverage_by_module[mod_id] = body
            continue
        clean.append([headline, body])
    return clean, coverage_by_module


def _strip_line_number(loc: str) -> str:
    return LOC_LINE_SUFFIX_RE.sub("", (loc or "").strip())


def _normalize_text_anchor(text: str) -> str:
    compact = re.sub(r"\s+", " ", (text or "").strip().lower())
    return compact[:80]


def finding_identity_key(module_id, finding):
    """Return a line-drift-resistant key for tracking a finding across versions."""
    fid = finding.get("id")
    if isinstance(fid, str) and fid.strip():
        return "finding-id:{}:{}".format(module_id, fid.strip())
    anchor = {
        "moduleId": module_id,
        "severity": finding.get("sev"),
        "file": _strip_line_number(finding.get("loc") or ""),
        "textHead": _normalize_text_anchor(finding.get("text") or ""),
    }
    return "finding-auto:" + stable_json_hash(anchor)[:20]


def issue_records(state):
    """Stable issue identities for human-facing incremental summaries and aging ledgers."""
    records = {}
    for mod in (state or {}).get("modules") or []:
        if not isinstance(mod, dict):
            continue
        mid = mod.get("id")
        for finding in mod.get("findings") or []:
            if not isinstance(finding, dict):
                continue
            record = {
                "kind": "module-finding",
                "moduleId": mid,
                "severity": finding.get("sev"),
                "location": finding.get("loc"),
                "text": finding.get("text"),
            }
            fid = finding.get("id")
            if isinstance(fid, str) and fid.strip():
                record["findingId"] = fid.strip()
            key = finding_identity_key(mid, finding)
            # Disambiguate rare duplicate auto keys within the same module
            if key in records:
                key = stable_json_hash(record)
            records[key] = record
    for dim in (state or {}).get("architectureDimensions") or []:
        if not isinstance(dim, dict) or dim.get("status") not in {"warning", "risk"}:
            continue
        record = {
            "kind": "architecture-dimension",
            "dimensionId": dim.get("id"),
            "status": dim.get("status"),
            "summary": dim.get("summary"),
        }
        records["dimension:" + str(dim.get("id"))] = record
    return records


def issue_delta(previous_state, current_state):
    previous = issue_records(previous_state or {})
    current = issue_records(current_state or {})
    old_keys, new_keys = set(previous), set(current)
    added = sorted(new_keys - old_keys)
    removed = sorted(old_keys - new_keys)
    persisting = sorted(old_keys & new_keys)
    old_unknown = {
        d.get("id") for d in (previous_state or {}).get("architectureDimensions", [])
        if isinstance(d, dict) and d.get("status") == "unknown"
    }
    new_unknown = {
        d.get("id") for d in (current_state or {}).get("architectureDimensions", [])
        if isinstance(d, dict) and d.get("status") == "unknown"
    }
    return {
        "newIssues": len(added),
        "resolvedIssues": len(removed),
        "persistingIssues": len(persisting),
        "unknownChanged": len(old_unknown ^ new_unknown),
        "new": [current[key] for key in added],
        "resolved": [previous[key] for key in removed],
        "persisting": [current[key] for key in persisting],
        "unknownDimensions": sorted(new_unknown),
    }


def _find_versions_dir(state_path):
    if not state_path:
        return None
    cur = os.path.dirname(os.path.abspath(state_path))
    for _ in range(4):
        if not cur:
            break
        cand = os.path.join(cur, "versions")
        if os.path.isdir(cand):
            return cand
        if os.path.basename(cur).lower() == "versions" and os.path.isdir(cur):
            return cur
        nxt = os.path.dirname(cur)
        if nxt == cur:
            break
        cur = nxt
    return None


def _version_num(ver_name):
    m = VERSION_RE.match(str(ver_name or ""))
    return int(m.group(1)) if m else None


def _load_history_states(versions_dir, exclude_from_version=None):
    if not versions_dir or not os.path.isdir(versions_dir):
        return []
    cutoff = _version_num(exclude_from_version)
    entries = []
    try:
        names = sorted(os.listdir(versions_dir))
    except OSError:
        return []
    for name in names:
        num = _version_num(name)
        if num is None:
            continue
        if cutoff is not None and num >= cutoff:
            continue
        mpath = os.path.join(versions_dir, name, "modules.json")
        if not os.path.isfile(mpath):
            continue
        try:
            with open(mpath, encoding="utf-8") as handle:
                entries.append((name, json.load(handle)))
        except (OSError, ValueError, TypeError):
            continue
    return entries


def build_maintenance_ledger(state_path, state, current_version=None, scan_report=None):
    """Aggregate cross-version aging issues, regressions, LoC trends, and readiness."""
    state = state or {}
    cur_ver = current_version or (state.get("auditVersion") or {}).get("version")
    versions_dir = _find_versions_dir(state_path)
    history = _load_history_states(versions_dir, exclude_from_version=cur_ver)

    mods = [m for m in (state.get("modules") or []) if isinstance(m, dict) and m.get("id")]

    by_id = {m["id"]: m for m in mods}

    # 1. Audit readiness & indirect staleness
    if scan_report is None:
        fresh = stale = unaudited = empty = 0
        test_stale_ids = []
        contract_stale_ids = []
        for m in mods:
            mid = m["id"]
            test_stale = test_evidence_stale(m)
            contract_stale = dependency_evidence_stale(by_id, m)
            if test_stale:
                test_stale_ids.append(mid)
            if contract_stale:
                contract_stale_ids.append(mid)
            if not m.get("contentHash") and (m.get("loc") or 0) == 0:
                empty += 1
            elif m.get("score") is None or not m.get("auditedHash"):
                unaudited += 1
            elif m.get("auditedHash") != m.get("contentHash") or test_stale or contract_stale:
                stale += 1
            else:
                fresh += 1
    else:
        test_stale_ids = scan_report["test_stale"]
        contract_stale_ids = scan_report["contract_stale"]
        unaudited = len(scan_report["unaudited"])
        empty = len(scan_report["empty"])
        stale = len(set(scan_report["extended_needs_audit"])
                    - set(scan_report["unaudited"]) - set(scan_report["empty"]))
        fresh = len(mods) - unaudited - empty - stale

    total = len(mods)
    audit_progress = {
        "total": total,
        "fresh": fresh,
        "stale": stale,
        "unaudited": unaudited,
        "empty": empty,
        "testStale": sorted(test_stale_ids),
        "contractStale": sorted(contract_stale_ids),
        "readyPct": round(100 * fresh / total) if total else 100,
    }

    # 2. Cross-version finding aging & reopen tracking
    history_keys_by_ver = []
    for vname, hstate in history:
        recs = issue_records(hstate)
        mod_keys = {k for k, v in recs.items() if v.get("kind") == "module-finding"}
        history_keys_by_ver.append((vname, mod_keys))

    cur_recs = issue_records(state)
    aging_issues = []
    reopened_count = 0

    # Also track findings claimed resolved by lastFix
    fixed_ids_by_mod = {}
    for m in mods:
        lf = m.get("lastFix")
        if isinstance(lf, dict) and lf.get("accepted") and isinstance(lf.get("finding"), str) and lf["finding"].strip():
            fixed_ids_by_mod.setdefault(m["id"], set()).add(lf["finding"].strip())

    for key, rec in cur_recs.items():
        if rec.get("kind") != "module-finding":
            continue
        sev = rec.get("severity") or "LOW"
        if sev not in {"HIGH", "MED"}:
            continue
        seen_versions = [vname for vname, kset in history_keys_by_ver if key in kset]
        # Detect if it appeared earlier, disappeared in an intermediate version, then returned
        reopened = False
        if seen_versions:
            first_idx = next(i for i, (vn, _) in enumerate(history_keys_by_ver) if vn == seen_versions[0])
            for _, kset in history_keys_by_ver[first_idx + 1:]:
                if key not in kset:
                    reopened = True
                    break
        fid = rec.get("findingId")
        if fid and fid in fixed_ids_by_mod.get(rec["moduleId"], set()):
            reopened = True
        if reopened:
            reopened_count += 1

        # Respect explicit finding.since if older/provided when no history folder is present
        explicit_since = None
        mod_obj = by_id.get(rec["moduleId"])
        if mod_obj:
            for f in mod_obj.get("findings") or []:
                if isinstance(f, dict) and finding_identity_key(rec["moduleId"], f) == key and f.get("since"):
                    explicit_since = str(f["since"])
                    break

        since_ver = seen_versions[0] if seen_versions else (explicit_since or cur_ver or "working")
        age_versions = len(seen_versions) + 1
        aging_issues.append({
            "moduleId": rec["moduleId"],
            "moduleLabel": (by_id.get(rec["moduleId"]) or {}).get("label") or rec["moduleId"],
            "findingId": fid,
            "severity": sev,
            "location": rec.get("location") or "",
            "text": rec.get("text") or "",
            "sinceVersion": since_ver,
            "ageVersions": age_versions,
            "reopened": reopened,
        })

    aging_issues.sort(key=lambda item: (
        not item["reopened"],
        -SEV_ORDER.get(item["severity"], 0),
        -item["ageVersions"],
        item["moduleId"],
    ))

    # 3. Module LoC capacity & growth trends
    first_locs = {}
    prev_locs = {}
    if history:
        for m in (history[0][1].get("modules") or []):
            if isinstance(m, dict) and m.get("id") and isinstance(m.get("loc"), int):
                first_locs[m["id"]] = m["loc"]
        for m in (history[-1][1].get("modules") or []):
            if isinstance(m, dict) and m.get("id") and isinstance(m.get("loc"), int):
                prev_locs[m["id"]] = m["loc"]

    loc_trends = []
    near_limit_count = 0
    over_limit_count = 0
    for m in mods:
        loc = m.get("loc") or 0
        mid = m["id"]
        d_first = (loc - first_locs[mid]) if mid in first_locs else None
        d_prev = (loc - prev_locs[mid]) if mid in prev_locs else None
        over = loc > LOC_HARD_LIMIT
        near = loc >= LOC_BUDGET_THRESHOLD
        if over:
            over_limit_count += 1
        elif near:
            near_limit_count += 1
        if loc >= LOC_WARN_THRESHOLD or (d_first is not None and d_first >= 300) or (d_prev is not None and d_prev >= 200):
            loc_trends.append({
                "id": mid,
                "label": m.get("label") or mid,
                "loc": loc,
                "limit": LOC_HARD_LIMIT,
                "budget": LOC_BUDGET_THRESHOLD,
                "remaining": max(0, LOC_HARD_LIMIT - loc),
                "deltaFromFirst": d_first,
                "deltaFromPrev": d_prev,
                "nearLimit": near,
                "overLimit": over,
            })

    loc_trends.sort(key=lambda item: (not item["overLimit"], not item["nearLimit"], -item["loc"]))

    return {
        "historyCount": len(history),
        "auditProgress": audit_progress,
        "agingIssues": aging_issues[:25],
        "agingTotal": len(aging_issues),
        "persistentAgingCount": sum(1 for item in aging_issues if item["ageVersions"] >= 2),
        "reopenedCount": reopened_count,
        "locTrends": loc_trends[:15],
        "nearLimitCount": near_limit_count,
        "overLimitCount": over_limit_count,
    }
