"""四段报告的审查输入、写入约束与只读投影。评分和问题身份沿用原审计。"""
import argparse
import json
import re
from pathlib import Path

from audit_contract import stable_json_hash
from audit_state import test_evidence_stale, dependency_evidence_stale
from ledger import issue_records, SEV_ORDER, _find_versions_dir
from repair_gate import risk_level
from architecture_fit import check_fit, project_fit
import occurrence
import runtime_performance


def by_id(state):
    return {m["id"]: m for m in state.get("modules", [])}


def source(state):
    # 留版时间、回执和活动版本不改变审查内容。
    fields = "id label paths path excludes deps desc contentHash testsHash auditedHash auditedTestsHash auditedDepsHash score grade tags findings reviewMeta"
    return stable_json_hash([
        [{k: m.get(k) for k in fields.split()} for m in state.get("modules", [])],
        state.get("architectureDimensions"), state.get("meta", {}).get("project")])


def skills():
    return {
        "goal": "未安装，使用内置简版。从真实入口、当前操作和结果出发，给出同一场景可逐步比较的目标效果与代价，等待用户明确确认。",
        "规划skill": "未安装，使用内置简版。按依赖和风险列范围、步骤、保留功能、验证信号和可恢复退路。未确认只给草案，确认后再细化，授权独立核对。",
    }


def require(ok, path):
    if not ok:
        raise ValueError("reader 缺项或引用无效：" + path)


def strings(row, keys):
    return isinstance(row, dict) and all(isinstance(row.get(k), str) and row[k].strip()
                                         for k in keys.split())


def items(value, minimum=1):
    return isinstance(value, list) and len(value) >= minimum


def validate(state, report, writing=False):
    """仅对新交付数据执行。渲染旧档时不追溯要求当年的技能版本。"""
    ids, risks = set(by_id(state)), issue_records(state)
    require(strings(report, "goal summary source skills"), "goal/summary/source/skills")
    require(report["source"] == source(state), "审查输入已变化，请重新核对")
    if writing:
        require(report["skills"] == stable_json_hash(skills()), "请读取当前目标和规划技能")
    for field, required in (("detach", ids), ("plans", set(risks))):
        require(isinstance(report.get(field), dict) and set(report[field]) == required,
                field + " 必须逐项覆盖")
    for mid, row in report["detach"].items():
        require(strings(row, "status reason impact evidence test"), mid)
        peers = row.get("peers")
        require(items(peers, 0) and all(isinstance(p, str) and p in ids - {mid} for p in peers)
                and len(peers) == len(set(peers)), mid + ".peers")
        require(row["status"] in ("independent", "joint", "unknown")
                and (row["status"] == "joint") == bool(peers), mid + ".status")
        require("condition" not in row or strings(row, "condition"), mid + ".condition")
    require(items(report.get("flows"), 0), "flows")
    for flow in report["flows"]:
        require(strings(flow, "name note evidence") and items(flow.get("nodes")), "flows")
        for i, node in enumerate(flow["nodes"]):
            require(strings(node, "name role" + (" action" if i else ""))
                    and items(node.get("modules"))
                    and all(isinstance(mid, str) and mid in ids for mid in node["modules"]),
                    flow["name"] + ".nodes")
    if writing or "fit" in report:
        check_fit(report.get("fit"), report["flows"])
    plans = report["plans"]
    if "performance" in report:
        runtime_performance.project(report["performance"], set(risks))
    requires_occurrence = writing or any(isinstance(p, dict) and "occurrence" in p
                                         for p in plans.values())
    for key, p in plans.items():
        require(isinstance(p, dict), key)
        if requires_occurrence:
            try:
                action = occurrence.project(p.get("occurrence"))["action"]
            except ValueError as exc:
                raise ValueError(key + ".occurrence · " + str(exc)) from exc
            if action in occurrence.NO_REPAIR:
                require(set(p) <= {"occurrence", "feature", "problem"}, key + ".不追加修复步骤")
                continue
            if action == "observe":
                require(strings(p, "pending"), key + ".pending")
        if strings(p, "pending"):
            continue
        require(strings(p, "feature problem impact proof"), key)
        require(all(type(p.get(k)) is int and 1 <= p[k] <= 3
                    for k in ("relevance", "harm", "cost")), key + ".priority")
        validate_steps(p, key)
        if writing or "fit" in report:
            alternative = p.get("keep")
            if alternative != "same" and not strings(alternative, "conflict"):
                validate_steps(alternative, key + ".keep")
    changes = report.get("changes", {})
    require(isinstance(changes, dict), "changes")
    if changes:
        require(re.fullmatch(r"audit-v[0-9]+", str(report.get("baseline"))), "baseline")
    for mid, row in changes.items():
        require(strings(row, "what why result proof") and type(row.get("comparable")) is bool,
                "changes." + mid)


def validate_steps(p, key):
    require(strings(p, "target scene tradeoff scope rollback"), key)
    require(items(p.get("stages"), 2) and all(strings(s, "action before after effect")
            for s in p["stages"]), key + ".stages")
    for field in ("steps", "checks"):
        require(items(p.get(field)) and all(isinstance(s, str) and s.strip()
                for s in p[field]), key + "." + field)
    require("confirmation" not in p or strings(p, "confirmation"), key + ".confirmation")


def fresh(mods, m):
    if (m.get("contentHash") and m.get("auditedHash") and m["contentHash"] != m["auditedHash"]
            or test_evidence_stale(m) or dependency_evidence_stale(mods, m)):
        return "已过期"
    if m.get("score") is None:
        return "未评分"
    return "" if m.get("auditedHash") and m.get("contentHash") else "时效待验证"


def review(state):
    data = state.get("reader")
    if data is None:
        return {}, "未记录功能映射与拆卸证据"
    try:
        validate(state, data)
    except (TypeError, KeyError, ValueError, AttributeError):
        return {}, "报告依据已过期或不完整，待重新核对"
    return data, ""


def boundaries(state, report):
    mods = by_id(state)
    result = {}
    for mid, m in mods.items():
        row = report.get("detach", {}).get(mid, {})
        peers = row.get("peers", [])
        names = list(dict.fromkeys(mods[k].get("label") or k for k in peers))
        status = row.get("status", "unknown")
        association = "、".join(names) or ("无" if status == "independent" else "待验证")
        label = {"joint": "不可独立拆卸", "independent": "可独立拆卸", "unknown": "待验证"}[status]
        detail = label + ("，需与【" + association + "】一起处理" if peers else "")
        if row.get("condition"):
            detail += "（前提：" + row["condition"] + "）"
        result[mid] = dict(row, label=label, detail=detail, peers=peers, association=association)
    return result


def issue_list(state, report):
    mods = by_id(state)
    dims = {d["id"]: d for d in state.get("architectureDimensions", [])}
    rows = []
    for key, record in issue_records(state).items():
        plan = report.get("plans", {}).get(key, {})
        dim = dims.get(record.get("dimensionId"), {})
        mid = record.get("moduleId")
        owners = [mid] if mid else dim.get("relatedModules") or []
        evidence = "；".join(filter(None, (record.get("location"), record.get("text"))))
        if dim:
            evidence = "；".join(str(e) if not isinstance(e, dict) else " ".join(
                str(e.get(k) or "") for k in ("file", "line", "symbol", "description")).strip()
                for e in dim.get("evidence") or [])
        probability = occurrence.project(plan["occurrence"]) if "occurrence" in plan else None
        repair = probability is None or probability["action"] not in occurrence.NO_REPAIR
        gap = plan.get("pending") or ("" if plan and evidence else "证据或方案待补")
        if any(k not in mods or fresh(mods, mods[k]) for k in owners):
            gap = "涉及未评分或过期模块，需先核实"
        level = risk_level(record) or record.get("severity")
        if level not in SEV_ORDER:
            continue
        name = plan.get("feature") or mods.get(mid, {}).get("label") or mid or record.get("dimensionId")
        rows.append(dict(key=key, name=name, severity=level, evidence=evidence,
                         problem=plan.get("problem") or record.get("text") or record.get("summary"),
                         gap=gap, plan={} if gap or not repair else
                         {k: v for k, v in plan.items() if k != "occurrence"},
                         occurrence=probability, repair=repair))
    def priority(row):
        p = row["plan"]
        return (-p.get("relevance", 0), -p.get("harm", 0), p.get("cost", 0),
                -SEV_ORDER[row["severity"]], row["key"])
    return sorted(rows, key=priority)


def changes(state, path, report, marks):
    version = state.get("auditVersion") or {}
    base = version.get("baseline")
    if not base:
        return None
    root = _find_versions_dir(path)
    if not root or not re.fullmatch(r"audit-v[0-9]+", str(base)):
        return None
    try:
        previous = json.loads((Path(root) / base / "modules.json").read_text("utf-8-sig"))
    except (OSError, ValueError):
        return None
    old, new = by_id(previous), by_id(state)
    prior = boundaries(previous, review(previous)[0])
    repair = state.get("repairReview") or {}
    if repair.get("baseline") != base or repair.get("version") != version.get("version"):
        repair = {}
    notes = report.get("changes", {}) if report.get("baseline") == base else {}
    rows = []
    for mid in sorted(old.keys() | new.keys()):
        a, b = old.get(mid, {}), new.get(mid, {})
        before, after = a.get("score"), b.get("score")
        d1, d2 = prior.get(mid, {}), marks.get(mid, {})
        evidence = repair.get("modules", {}).get(mid, {})
        note = notes.get(mid, {})
        if not a or not b:
            kind = "新增" if b else "移除"
        elif a.get("contentHash") != b.get("contentHash"):
            kind = "内容修改" if a.get("contentHash") and b.get("contentHash") else "内容待核"
        elif any(a.get(k) != b.get(k) for k in ("deps", "paths", "path", "label", "band", "excludes")):
            kind = "模块定义变化"
        elif note or evidence or d1 != d2 or any(a.get(k) != b.get(k) for k in
                ("score", "grade", "tags", "findings", "reviewMeta", "testsHash", "auditedDepsHash")):
            kind = "仅复评" if b.get("contentHash") else "变化待核"
        else:
            continue
        left, right = a.get("reviewMeta") or {}, b.get("reviewMeta") or {}
        comparable = (a and b and not fresh(old, a) and not fresh(new, b)
                      and (evidence or note.get("comparable"))
                      and all(left.get(k) == right.get(k) and left.get(k) for k in ("coverage", "reviewerMode"))
                      and all(a.get(k) == b.get(k) for k in ("paths", "path", "excludes"))
                      and (left.get("scoreBasis") or {}).get("rubric")
                      == (right.get("scoreBasis") or {}).get("rubric") is not None)
        row = dict(id=mid, name=b.get("label") or a.get("label") or mid, kind=kind,
                   before=before, after=after, diff=after-before if comparable else None,
                   scoreChanged=(before is not None and after is not None and before != after),
                   contentChanged=(not a) or (not b) or (a.get("contentHash") != b.get("contentHash")),
                   findingsChanged=(a.get("findings") or []) != (b.get("findings") or []),
                   was=d1.get("detail", "未纳入"), now=d2.get("detail", "未纳入"))
        if evidence:
            proofs = repair.get("acceptance", {}).values()
            row.update(why=repair.get("rootCause"),
                       what="；".join(p.get("resolution", "") for p in proofs) if evidence.get("changed") else "受影响模块复评",
                       result=(evidence.get("afterBasis") or {}).get("reason"),
                       proof=(evidence.get("afterBasis") or {}).get("regression"))
        row.update({k: note[k] for k in ("what", "why", "result", "proof") if k in note})
        rows.append(row)
    return rows


def baseline_fit_extent(state, path):
    version = state.get("auditVersion") or {}
    base = version.get("baseline")
    if not base or not re.fullmatch(r"audit-v[0-9]+", str(base)):
        return None
    root = _find_versions_dir(path)
    if not root:
        return None
    try:
        previous = json.loads((Path(root) / base / "modules.json").read_text("utf-8-sig"))
    except (OSError, ValueError):
        return None
    return ((previous.get("reader") or {}).get("fit") or {}).get("extent")


def project(state, path):
    report, warning = review(state)
    marks = boundaries(state, report)
    mods = by_id(state)
    return dict(goal=report.get("goal"), summary=report.get("summary"),
                flows=report.get("flows", []), warning=warning,
                fit=project_fit(report.get("fit"), report.get("flows", [])),
                performance=performance(report),
                baselineFitExtent=baseline_fit_extent(state, path),
                issues=issue_list(state, report), changes=changes(state, path, report, marks),
                marks=marks, freshness={k: fresh(mods, m) for k, m in mods.items()})


def performance(report):
    return runtime_performance.project(report["performance"]) if "performance" in report else None


def report_performance(runtime, baseline):
    """普通报告只投影本版可使用的性能证据。"""
    if not runtime or runtime["mode"] == "simulated":
        return None
    if baseline:
        return runtime
    before = runtime["before"]
    if not before or runtime["mode"] == "unmeasured":
        return None
    mode = "首次基线实测" if runtime["mode"] == "measured" else "首次基线估算"
    ctx = before["context"]
    lines = [mode,
             f'端到端均值 {before["mean"]:.2f} ms（{before["n"]} 次，'
             f'{before["low"]:.2f}–{before["high"]:.2f} ms）· {before["revision"]} · {before["source"]}',
             f'设备 {ctx["device"]} / 数据 {ctx["data"]} / 工作负载 {ctx["workload"]} / '
             f'缓存 {ctx["cache"]} / 负载 {ctx["load"]}']
    return dict(mode=runtime["mode"], scope=runtime["scope"], status=mode, before=before,
                after=None, issues=[], rows=[], reductionPct=None, lines=lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="读取本机目标、规划原文及当前审查输入，供审查智能体逐项生成")
    parser.add_argument("--state", required=True, type=Path)
    state = json.loads(parser.parse_args().state.read_text("utf-8-sig"))
    docs = skills()
    for name, content in docs.items():
        print(name, content, sep="\n")
    print(json.dumps(dict(skills=stable_json_hash(docs), source=source(state),
                           modules=list(by_id(state)), issues=issue_records(state),
                           previousPerformance=review(state)[0].get("performance")), ensure_ascii=False))
