#!/usr/bin/env python3
"""Plan and check the authorized high-risk repair loop."""

import argparse
import hashlib
import re
import json
from pathlib import Path
import subprocess
import sys
import uuid

from aggregate_repair import (aggregate_history, aggregate_progress, issue_scope, prepare_aggregate,
                              protect_aggregates, validate_aggregate)
from apply_audit import effective_standard_path
from audit_contract import AuditContract, AuditContractError, stable_json_hash
from audit_state import AuditStateRepository
from ledger import issue_records
from repair_proof import capture, collect_bundle, progress, record_report

PENDING_FILE = "repair-pending.json"
WITHDRAWALS = "repair-withdrawals"


def risk_level(record):
    if record.get("severity") == "HIGH" or record.get("status") == "risk":
        return "HIGH"
    if record.get("severity") == "MED" or record.get("status") == "warning":
        return "MED"
    return None


def ordered_risks(records):
    return {key: records[key] for level in ("HIGH", "MED") for key in sorted(records)
            if risk_level(records[key]) == level}


def load_state(path, contract):
    state = read_json(path)
    contract.validate_working_state(state)
    if not state["modules"]:
        raise ValueError("审计状态至少需要一个模块")
    return state


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def high_risks(records):
    return {
        key: record for key, record in records.items()
        if record.get("severity") == "HIGH" or record.get("status") == "risk"
    }


def scan(root, state):
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(Path(__file__).with_name("scan.py")),
         "--root", root, "--state", state, "--no-cache"],
        capture_output=True, encoding="utf-8", check=True,
    )
    return json.loads(result.stdout)


def acceptance_valid(item, independent):
    fields = {"fixAuthor", "resolution", "regression", "reviewer", "independentReview"}
    return (isinstance(item, dict)
            and all(isinstance(item.get(field), str) and item[field].strip() for field in fields)
            and item.get("regressionStatus") == item.get("reviewStatus") == "pass"
            and (not independent
                 or item["fixAuthor"].strip().casefold() != item["reviewer"].strip().casefold()))


def withdrawn_freezes(codemap):
    for original in sorted((Path(codemap) / WITHDRAWALS).glob("*/freeze.json")):
        raw = original.read_bytes()
        receipt = read_json(original.with_name("receipt.json"))
        prior = json.loads(raw.decode("utf-8-sig"))
        if (receipt.get("freezeSha256") != hashlib.sha256(raw).hexdigest()
                or receipt.get("token") != prior.get("token")
                or receipt.get("baseline") != prior.get("baseline")
                or receipt.get("status") != "WITHDRAWN"
                or original.parent.name != prior.get("token")):
            raise ValueError("已撤回冻结的审计记录不一致：" + str(original.parent))
        yield prior


def protected_aggregate_history(index, versions, withdrawn):
    groups = aggregate_history(index, versions)
    ranks = {entry["version"]: rank for rank, entry in enumerate(index["versions"])}
    last = {entry["aggregateParent"]: ranks[entry["version"]] for entry in index["versions"]
            if entry.get("aggregateParent")}
    for prior in sorted(withdrawn, key=lambda item: ranks.get(item["baseline"], -1)):
        group = prior.get("aggregate")
        if not group:
            continue
        parent = group["parent"]
        if prior["baseline"] not in ranks:
            raise ValueError("已撤回的聚合冻结缺少历史基线")
        rank = ranks[prior["baseline"]]
        if last.get(parent, -1) > rank:
            continue
        known = groups.get(parent)
        if known and not known["closed"]:
            children = known["children"]
            if any(key in children and children[key] != item for key, item in group["children"].items()):
                raise ValueError("已撤回聚合冻结的子根因证据不一致：" + parent)
            groups[parent] = {**known, "children": {**children, **group["children"]}}
        else:
            groups[parent] = group
    return groups


def withdraw_repair(args, contract):
    from version import (codemap_paths, collect_source_snapshot, exact_audit_outputs,
                         latest_paths, load_index, now_iso, output_paths,
                         project_snapshot_excludes, sha256_file, verify_snapshot,
                         version_lock, write_json_atomic)

    if not re.fullmatch(r"[0-9a-f]{32}", args.expected_token):
        raise ValueError("预期令牌须为完整冻结令牌")
    actor, reason = args.actor.strip(), args.reason.strip()
    if not actor or not reason:
        raise ValueError("撤回须记录操作者和授权原因")
    root, codemap, state_path = codemap_paths(args.root, args.state)
    pending_path = Path(codemap) / PENDING_FILE
    archive = Path(codemap) / WITHDRAWALS / args.expected_token
    original = archive / "freeze.json"
    receipt_path = archive / "receipt.json"
    versions = Path(codemap) / "versions"
    with version_lock(codemap), AuditStateRepository(state_path, contract).writer_lock():
        if original.exists():
            raise ValueError("冻结已撤回：" + args.expected_token)
        if not pending_path.is_file():
            raise ValueError("没有待撤回的冻结")
        raw = pending_path.read_bytes()
        pending = json.loads(raw.decode("utf-8-sig"))
        if pending.get("token") != args.expected_token:
            raise ValueError("冻结令牌不匹配")
        index = load_index(versions)
        if any(entry.get("repairToken") == args.expected_token for entry in index["versions"]):
            raise ValueError("已发布冻结不能撤回")
        baseline = pending["baseline"]
        if (not baseline or index.get("latestVersion") != baseline
                or index.get("activeVersion") != baseline or pending.get("statePath") != state_path
                or pending.get("standardFingerprint") != contract.standard_fingerprint):
            raise ValueError("冻结基线、活动版本、状态路径或评分标准已漂移")

        base, manifest_path, snapshot_path = latest_paths(versions, index)
        latest = index["versions"][-1]
        if latest.get("version") != baseline or sha256_file(manifest_path) != latest.get("manifestSha256"):
            raise ValueError("基线清单完整性核验失败")
        manifest = read_json(manifest_path)
        retained_state = Path(base) / "modules.json"
        artifacts = manifest.get("artifacts") or {}
        if any(sha256_file(path) != artifacts.get(name)
               for path, name in ((snapshot_path, "source-snapshot.json"), (retained_state, "modules.json"))):
            raise ValueError("基线源码快照或审计状态完整性核验失败")
        before = read_json(snapshot_path)
        fingerprint = pending["sourceFingerprint"]
        if (before.get("unreadable") or not verify_snapshot(before)
                or before.get("sourceFingerprint") != fingerprint
                or manifest.get("sourceFingerprint") != fingerprint):
            raise ValueError("归档基线源码指纹不完整或与冻结不一致")

        state = load_state(state_path, contract)
        groups = protected_aggregate_history(index, versions, list(withdrawn_freezes(codemap)))
        if pending.get("aggregate"):
            group = pending["aggregate"]
            groups[group["parent"]] = group
        protect_aggregates({"state": state}, groups)
        levels = {None: 0, "MED": 1, "HIGH": 2}
        current = issue_records(state)
        if any(levels[risk_level(current.get(key, {}))] < levels[risk_level(record)]
               for key, record in pending["issues"].items()):
            raise ValueError("须先恢复被冻结的问题和原风险级别")

        archived = read_json(retained_state)
        exact = exact_audit_outputs(root, state_path, *output_paths(root, state_path, archived))
        exact.update(project_snapshot_excludes(archived))
        working_exact = exact_audit_outputs(root, state_path, *output_paths(root, state_path, state))
        working_exact.update(project_snapshot_excludes(state))
        if exact != working_exact:
            raise ValueError("源码快照排除范围或审计输出路径已漂移")
        # 不传 previous，避免归档条目基于大小和时间戳复用摘要。
        restored = collect_source_snapshot(root, exact_excludes=exact, use_cache=False)
        if restored["unreadable"] or restored["sourceFingerprint"] != fingerprint:
            raise ValueError("源码尚未完整恢复到冻结指纹，或存在无法读取的路径")

        record = {"status": "WITHDRAWN", "token": args.expected_token, "actor": actor,
                  "reason": reason, "baseline": baseline, "sourceFingerprint": fingerprint,
                  "manifestSha256": latest["manifestSha256"], "issue": pending["issue"],
                  "freezeSha256": hashlib.sha256(raw).hexdigest()}
        if receipt_path.exists():
            recorded = read_json(receipt_path)
            if {key: val for key, val in recorded.items() if key != "recordedAt"} != record:
                raise ValueError("撤回草稿与当前请求不一致，须使用原操作者及原因重试")
            record = recorded
        else:
            record["recordedAt"] = now_iso()
            write_json_atomic(receipt_path, record)
        if pending_path.read_bytes() != raw or original.exists():
            raise ValueError("提交前冻结记录已漂移")
        # 原件移入档案是提交点；只有回执存在时仍由原冻结拦截旧入口。
        pending_path.rename(original)
        return {**record, "archive": str(archive)}


def freeze_repair(args, contract):
    from version import (codemap_paths, current_context, load_index, module_map,
                         reverse_dependency_scope, version_lock, write_json_atomic)

    root, codemap, state_path = codemap_paths(args.root, args.state)
    pending_path = Path(codemap) / PENDING_FILE
    versions = Path(codemap) / "versions"
    with version_lock(codemap), AuditStateRepository(state_path, contract).writer_lock():
        state = load_state(state_path, contract)
        index = load_index(versions)
        from version import verify_repository
        if verify_repository(root, codemap, state_path, check_live=False)["errors"]:
            raise ValueError("冻结前须核验留版历史")
        if progress(index):
            raise ValueError("上一修复尚未向用户汇报，请先用 report 登记回执")
        if pending_path.exists():
            pending = read_json(pending_path)
            if not any(entry.get("repairToken") == pending.get("token")
                       for entry in index["versions"]):
                raise ValueError("上一根因尚未留版")
        contract.validate_publishable_state(state)
        risks = ordered_risks(issue_records(state))
        keys = [args.issue, *args.same_root]
        authorized = set(args.authorize)
        if (len(set(keys)) != len(keys) or not set(keys) <= authorized
                or not authorized <= risks.keys() or not args.root_cause.strip()):
            raise ValueError("当前根因和授权清单须对应现存风险")
        withdrawn = list(withdrawn_freezes(codemap))
        groups = protected_aggregate_history(index, versions, withdrawn)
        protect_aggregates({"state": state}, groups)
        group = None
        if args.aggregate_plan:
            group = prepare_aggregate(read_json(args.aggregate_plan), args.issue, state, risks, groups)
            aliases = group["children"].get(args.issue, {}).get("sameRoot", {})
            if set(args.same_root) != aliases.keys():
                raise ValueError("逐版同根记录须与已登记的同根清单完全一致")
        elif any(set(keys) & ({parent} | issue_scope(item))
                 for parent, item in groups.items() if not item["closed"]):
            raise ValueError("已登记的聚合风险须使用原聚合计划")
        modules = {mid: dict({k: m.get(k) for k in ("contentHash", "testsHash", "score", "grade")},
                             basis=(m.get("reviewMeta") or {}).get("scoreBasis"))
                   for mid, m in module_map(state).items()}
        owners = {risks[key].get("moduleId") for key in keys} - {None}
        reach = reverse_dependency_scope(state, owners)
        for mid in reach["suggestedAuditScope"] + reach["transitiveConsumers"]:
            if not modules[mid]["basis"]:
                raise ValueError("修前缺少可追溯评分依据：" + mid)
        ctx = current_context(root, codemap, state_path, use_cache=False)
        latest = ctx.get("index", {}).get("latestVersion")
        fingerprint = ctx.get("currentSnapshot", {}).get("sourceFingerprint")
        if (ctx["currentSnapshot"]["unreadable"] or not latest or ctx["index"].get("activeVersion") != latest
                or fingerprint != (ctx["previousSnapshot"] or {}).get("sourceFingerprint")
                or ctx["scan"]["extended_needs_audit"] or ctx["scan"]["empty"]
                or ctx["scan"]["loc_mismatches"]):
            raise ValueError("修前须有来源一致、审计新鲜的完整活动留版")
        if issue_records(ctx["previousState"]) != issue_records(state):
            raise ValueError("问题清单与留版不一致，请先留存审查更正")
        # 此入口只冻结范围，不运行项目修改。保留架构和推荐调整不能互相借用授权。
        receipt = None
        if args.strategy == "recommended":
            from recovery import verified
            try:
                receipt = verified(root, args.recovery)
            except (OSError, KeyError, TypeError, ValueError) as exc:
                raise ValueError("备份或隔离恢复验证不完整，停止改动") from exc
        elif args.recovery:
            raise ValueError("恢复凭据仅适用于按推荐架构调整")
        if receipt and "reader" not in state:
            raise ValueError("须先核实本版推荐方案")
        withheld = set()
        if "reader" in state or "reader" in ctx["previousState"]:
            from occurrence import withheld_repairs
            from reader import review
            report, warning = review(state)
            fit = report.get("fit", {})
            if warning or report != ctx["previousState"].get("reader"):
                raise ValueError("方案已过期或与留版不符，请先复核")
            if receipt and (fit.get("basis") != "inspected" or
                            fit.get("extent") not in ("局部调整", "逐步迁移")):
                raise ValueError("无可实施的推荐架构")
            withheld = withheld_repairs(report)
            if withheld.intersection(keys):
                raise ValueError("发生概率判定未安排追加防御，请先复核")
            for key in keys:
                plan = report["plans"][key]
                keep = plan.get("keep")
                if plan.get("pending") or (not receipt and (not keep or
                        isinstance(keep, dict) and keep.get("conflict"))):
                    raise ValueError("缺少兼容所选策略的方案，请先复核")
        if (not group and risk_level(risks[args.issue]) != "HIGH"
                and high_risks(risks).keys() - withheld):
            raise ValueError("存在未结清的高风险，不能领取中风险")
        pending = {
            "graph": dependency_graph(state), "allIssues": issue_records(state),
            "token": uuid.uuid4().hex, "baseline": latest, "sourceFingerprint": fingerprint,
            "standardFingerprint": contract.standard_fingerprint, "issue": args.issue,
            "issues": {key: risks[key] for key in keys}, "rootCause": args.root_cause.strip(),
            "authorized": sorted(authorized), "risks": risks, "modules": modules,
            "statePath": state_path,
        }
        pending["strategy"] = args.strategy
        if receipt:
            pending["recoveryDigest"] = receipt
        if group:
            pending["aggregate"] = group
            if group["action"] == "close":
                pending["moduleState"] = stable_json_hash(state["modules"])
        predecessors = [prior["token"] for prior in withdrawn if set(keys) & prior["issues"].keys()]
        if predecessors:
            pending["withdrawnPredecessors"] = predecessors
        write_json_atomic(pending_path, pending)
        return {"status": "FROZEN", "token": pending["token"], "baseline": latest,
                "sourceFingerprint": fingerprint, "issues": keys,
                **({"aggregate": aggregate_progress({group["parent"]: group})} if group else {})}


def dependency_graph(state):
    return {m["id"]: {"id": m["id"], "deps": m.get("deps") or [],
                      "reviewMeta": {"dependsOn": (m.get("reviewMeta") or {}).get("dependsOn") or []}}
            for m in state["modules"]}


def risk_delta(ctx, pending, current):
    # 引用未升级的在途冻结时，从已留版基线恢复低风险记录。
    before = pending.get("allIssues", issue_records(ctx["previousState"]))
    if ordered_risks(before) != pending["risks"] or before != issue_records(ctx["previousState"]):
        raise ValueError("冻结风险与留版不一致")
    added = current.keys() - before.keys()
    seen = set()
    if added:
        for entry in ctx["index"]["versions"]:
            retained = read_json(Path(ctx["versionsRoot"]) / entry["version"] / "modules.json")
            seen.update(issue_records(retained))
    rank = {None: 0, "MED": 1, "HIGH": 2}
    delta = {"new": sorted(added - seen), "reopened": sorted(added & seen),
             "escalated": sorted(k for k in before.keys() & current.keys()
                                 if rank[risk_level(current[k])] > rank[risk_level(before[k])])}
    blocked = [kind + "=" + ",".join(keys) for kind, keys in delta.items()
               if any(risk_level(current[k]) for k in keys)]
    if blocked:
        raise ValueError("新增、升级或复发中高风险阻断留版：" + " / ".join(blocked))
    return delta


def validate_repair(ctx, contract, pending, evidence, version):
    from version import module_map, reverse_dependency_scope

    state = ctx["state"]
    scan_report = ctx["scan"]
    fingerprint = ctx["currentSnapshot"]["sourceFingerprint"]
    baseline = ctx["index"].get("latestVersion")
    aggregate = pending.get("aggregate")
    closing = bool(aggregate and aggregate["action"] == "close")
    if (pending["baseline"] != baseline or pending["statePath"] != ctx["statePath"]
            or pending["sourceFingerprint"] != (ctx["previousSnapshot"] or {}).get("sourceFingerprint")
            or (fingerprint == pending["sourceFingerprint"]) != closing
            or pending["standardFingerprint"] != contract.standard_fingerprint):
        raise ValueError("修复基线、评分标准或源指纹不匹配")
    if ctx["currentSnapshot"]["unreadable"] or scan_report["extended_needs_audit"] or scan_report["empty"]:
        raise ValueError("修复版须满足审计覆盖检查")
    if (not isinstance(evidence, dict) or set(evidence) != set(pending["issues"])
            or any(not acceptance_valid(evidence[key], bool(aggregate) or risk_level(record) == "HIGH")
                   for key, record in pending["issues"].items())):
        raise ValueError("仅当前根因的问题可留版，且每项须具备通过的回归和验收记录")
    if any(
            item.get("repairToken") != pending["token"] or item.get("sourceFingerprint") != fingerprint
            for item in evidence.values()):
        raise ValueError("验收须绑定新令牌与修后源指纹")
    current_issues = issue_records(state)
    if set(pending["issues"]) & current_issues.keys():
        raise ValueError("当前根因仍有未解决的问题")
    delta = risk_delta(ctx, pending, current_issues)
    priority = {"HIGH": 2, "MED": 1, None: 0}
    outside = {key for key, issue in pending["risks"].items()
               if key not in pending["issues"]
               and priority[risk_level(current_issues.get(key, {}))] < priority[risk_level(issue)]}
    if outside:
        raise ValueError("本版还关闭或降级了独立或未授权风险：" + ", ".join(sorted(outside)))

    previous, current = pending["modules"], module_map(state)
    if previous.keys() != current.keys():
        raise ValueError("修复复评须保留稳定模块身份")
    changed = {mid for mid, m in current.items()
               if previous[mid]["contentHash"] != m.get("contentHash")}
    direct = changed | {mid for mid, m in current.items()
                        if previous[mid]["testsHash"] != m.get("testsHash")}
    for owners in ctx["mappedChangedFiles"].values():
        direct.update(mid for mid in owners if mid in current)
    direct.update(item["moduleId"] for item in pending["issues"].values() if item.get("moduleId"))
    old_graph = pending.get("graph") or dependency_graph(ctx["previousState"])
    new_graph = dependency_graph(state)
    direct.update(mid for mid in current if old_graph[mid] != new_graph[mid])
    affected = set()
    for graph in (old_graph, new_graph):
        reach = reverse_dependency_scope({"modules": list(graph.values())}, direct)
        affected.update(reach["suggestedAuditScope"] + reach["transitiveConsumers"])
    if not closing and not changed:
        raise ValueError("没有审计范围内实际改动的模块")
    views = {}
    for mid in sorted(affected):
        m, old = current[mid], previous[mid]
        before = old["basis"]
        after = (m.get("reviewMeta") or {}).get("scoreBasis")
        if (not before or before["contentHash"] != old["contentHash"]
                or not after or before["rubric"] != after["rubric"]
                or after.get("repairToken") != pending["token"]
                or after.get("sourceFingerprint") != fingerprint
                or after["contentHash"] != m.get("contentHash")):
            raise ValueError("修复版缺少同量表、新指纹绑定的复评：" + mid)
        views[mid] = {
            "before": old["score"], "beforeGrade": old["grade"], "beforeBasis": before,
            "after": m["score"], "afterGrade": m["grade"], "afterBasis": after,
            "delta": round(m["score"] - old["score"], 6), "changed": mid in changed,
        }
    if aggregate:
        aggregate = validate_aggregate(ctx, pending, evidence, version)
    proof = collect_bundle(ctx, pending, evidence)
    return {"proof": proof, "riskDelta": delta, "authorized": pending["authorized"],
            "version": version, "baseline": baseline, "token": pending["token"],
            "issue": pending["issue"], "issues": pending["issues"], "rootCause": pending["rootCause"],
            "sourceBefore": pending["sourceFingerprint"], "sourceAfter": fingerprint,
            "modules": views, "acceptance": evidence,
            **({"aggregate": aggregate} if aggregate else {})}


def check_retention(root, state_path, records, authorized):
    from version import codemap_paths, verify_repository

    root, codemap, state_path = codemap_paths(root, state_path)
    verified = verify_repository(root, codemap, state_path, check_live=False)
    versions = Path(codemap) / "versions"
    by_issue = {}
    if not verified["errors"] and (versions / "index.json").is_file():
        for entry in read_json(versions / "index.json")["versions"]:
            if not entry.get("repairToken"):
                continue
            state = read_json(versions / entry["version"] / "modules.json")
            review = state.get("repairReview") or {}
            if (review.get("token") != entry["repairToken"]
                    or review.get("version") != entry["version"]):
                continue
            for key, proof in review["acceptance"].items():
                by_issue[key] = proof
                if entry.get("proofVersion"):
                    report = entry.get("report")
                    by_issue[key] = {**proof, "progressReport": report["text"]} if report else None
    missing = []
    for key in authorized:
        evidence, retained = records.get(key), by_issue.get(key)
        if (not isinstance(evidence, dict) or not retained
                or any(evidence.get(field) != value for field, value in retained.items())):
            missing.append(key)
    return sorted(missing)


def check_closure(before, current, evidence, scan_report, authorized=None):
    tracked = {}
    for state in before:
        tracked.update((ordered_risks if authorized is not None else high_risks)(issue_records(state)))
    current_records = issue_records(current)
    remaining = set(high_risks(current_records)) | (set(tracked) & set(current_records))
    if authorized is not None:
        if not authorized <= (tracked.keys() | ordered_risks(current_records).keys()):
            raise ValueError("授权清单中有未知问题")
        tracked = {key: tracked[key] for key in authorized if key in tracked}
        remaining = (set(tracked) | authorized) & current_records.keys()
    old_modules = {m["id"] for state in before for m in state["modules"]}
    new_modules = {m["id"] for m in current["modules"]}

    if not isinstance(evidence, dict):
        raise ValueError("逐项验收记录必须是以问题标识为键的对象")
    pending = []
    for key, record in tracked.items():
        item = evidence.get(key)
        if (not acceptance_valid(item, risk_level(record) == "HIGH")
                or not isinstance(item.get("progressReport"), str)
                or not item["progressReport"].strip()):
            pending.append(key)

    coverage = {
        "missingModules": sorted(old_modules - new_modules),
        "unreviewedModules": sorted(set(scan_report["extended_needs_audit"]) |
                                    set(scan_report["empty"])),
    }
    ready = not (remaining or pending or any(coverage.values()))
    return {
        "status": "pass" if ready else "pending",
        "trackedCount": len(tracked),
        "unscopedRisks": sorted(ordered_risks(current_records).keys() - (authorized or set())
                                if authorized is not None else []),
        "remaining": {key: current_records[key] for key in sorted(remaining)},
        "pendingEvidence": sorted(pending),
        **coverage,
    }


def plan_repairs(args, state):
    from version import codemap_paths, load_index

    risks = ordered_risks(issue_records(state))
    groups = {}
    waiting = None
    if not args.root and Path(args.state).resolve().parent.name == ".codemap":
        args.root = str(Path(args.state).resolve().parent.parent)
    if args.root:
        _, codemap, _ = codemap_paths(args.root, args.state)
        versions = Path(codemap) / "versions"
        index = load_index(versions)
        waiting = progress(index)
        groups = protected_aggregate_history(index, versions, list(withdrawn_freezes(codemap)))
    elif args.aggregate_plan:
        raise ValueError("预览聚合计划须提供 --root")
    authorized = set(args.authorize or [])
    if authorized - risks.keys():
        raise ValueError("授权清单中有未知问题")
    from occurrence import withheld_repairs
    from reader import review
    report, _ = review(state)
    withheld = withheld_repairs(report)
    high = high_risks(risks).keys() - withheld
    registered = {key for parent, group in groups.items() if not group["closed"]
                  for key in ({parent} | issue_scope(group))}
    eligible = [key for key in risks if key in authorized and key not in registered and key not in withheld
                and (not high or key in high)]
    if args.aggregate_plan:
        plan = read_json(args.aggregate_plan)
        if not isinstance(plan, dict) or not isinstance(plan.get("parent"), str):
            raise ValueError("聚合计划须声明母项")
        parent = plan["parent"]
        prior = groups.get(parent)
        if not isinstance(plan.get("children"), dict):
            raise ValueError("聚合计划须声明子根因")
        completed = prior["completed"] if prior and not prior["closed"] else {}
        remaining = sorted(plan["children"].keys() - completed.keys())
        group = prepare_aggregate(plan, remaining[0] if remaining else parent, state, risks, groups)
        groups[parent] = group
        candidates = remaining or [parent]
        eligible = [key for key in eligible if key != parent and key not in candidates]
        eligible.extend(key for key in candidates if key in authorized and key not in withheld
                        and set(group["children"].get(key, {}).get("sameRoot", {})) <= authorized)
    return {"risks": risks, "authorized": sorted(authorized), "eligible": [] if waiting else eligible,
            "pendingReport": waiting,
            "aggregates": aggregate_progress(groups)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("--state", required=True)
    plan.add_argument("--authorize", action="append")
    plan.add_argument("--root")
    plan.add_argument("--aggregate-plan")
    freeze = commands.add_parser("freeze")
    freeze.add_argument("--root", required=True)
    freeze.add_argument("--state")
    freeze.add_argument("--issue", required=True)
    freeze.add_argument("--authorize", required=True, action="append")
    freeze.add_argument("--same-root", default=[], action="append")
    freeze.add_argument("--root-cause", required=True)
    freeze.add_argument("--aggregate-plan")
    freeze.add_argument("--strategy", choices=["keep", "recommended"], default="keep")
    freeze.add_argument("--recovery", help="受保护目录下的 verified.json")
    withdraw = commands.add_parser("withdraw", help="核验恢复基线，归档未发布冻结")
    withdraw.add_argument("--root", required=True)
    withdraw.add_argument("--state")
    withdraw.add_argument("--expected-token", required=True)
    withdraw.add_argument("--actor", required=True)
    withdraw.add_argument("--reason", required=True)
    run = commands.add_parser("run", help="采集冻结修复的回归输出")
    report = commands.add_parser("report", help="登记已向用户发送的逐版汇报")
    for command in (run, report):
        command.add_argument("--root", required=True)
        command.add_argument("--state")
        command.add_argument("--expected-token", required=True)
    run.add_argument("--author", required=True)
    run.add_argument("argv", nargs=argparse.REMAINDER)
    report.add_argument("--version", required=True)
    report.add_argument("--message-ref", required=True)
    report.add_argument("--text", required=True)
    check = commands.add_parser("check")
    check.add_argument("--before", required=True, action="append")
    check.add_argument("--state", required=True)
    check.add_argument("--root", required=True)
    check.add_argument("--evidence", required=True)
    check.add_argument("--authorize", action="append")
    args = parser.parse_args()
    try:
        if args.command in {"freeze", "withdraw", "run", "report"}:
            from version import codemap_paths
            args.state = codemap_paths(args.root, args.state)[2]
        contract = AuditContract.from_path(effective_standard_path(args.state))
        if args.command == "freeze":
            result = freeze_repair(args, contract)
        elif args.command == "run":
            result = capture(args, contract)
        elif args.command == "report":
            result = record_report(args)
        elif args.command == "withdraw":
            result = withdraw_repair(args, contract)
        else:
            current = load_state(args.state, contract)
            if args.command == "plan":
                result = plan_repairs(args, current)
            else:
                before = [load_state(path, contract) for path in args.before]
                evidence = read_json(args.evidence)
                authorized = set(args.authorize) if args.authorize is not None else None
                result = check_closure(before, current, evidence, scan(args.root, args.state), authorized)
                from version import codemap_paths, load_index
                _, codemap, _ = codemap_paths(args.root, args.state)
                versions = Path(codemap) / "versions"
                index = load_index(versions)
                result["pendingReport"] = progress(index)
                if result["pendingReport"]:
                    result["status"] = "pending"
                if authorized is None and any(e.get("proofVersion") for e in index["versions"]):
                    authorized = set().union(*(high_risks(issue_records(st)) for st in before))
                if authorized is not None:
                    groups = protected_aggregate_history(index, versions, list(withdrawn_freezes(codemap)))
                    result["openAggregates"] = {
                        parent: progress for parent, progress in aggregate_progress(groups).items()
                        if not progress["closed"] and authorized & ({parent} | issue_scope(groups[parent]))}
                    result["pendingVersions"] = check_retention(args.root, args.state, evidence, authorized)
                    if result["pendingVersions"] or result["openAggregates"]:
                        result["status"] = "pending"
    except (AuditContractError, KeyError, OSError, TypeError, AttributeError, ValueError, subprocess.CalledProcessError) as error:
        detail = getattr(error, "stderr", None) or str(error)
        print(json.dumps({"status": "invalid", "error": detail.strip()}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result.get("status") == "pending" else 0


if __name__ == "__main__":
    sys.exit(main())
