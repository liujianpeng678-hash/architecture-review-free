"""聚合风险的子根因登记、留版与整体复验。"""

import copy
import json
from pathlib import Path

from audit_contract import stable_json_hash


def dimension(state, parent):
    return next((entry for entry in state.get("architectureDimensions") or []
                 if "dimension:" + entry["id"] == parent), {})


def aggregate_history(index, versions_root):
    """从受版本回执保护的状态读取登记与进度。"""
    groups = {}
    for entry in index["versions"]:
        parent = entry.get("aggregateParent")
        if not parent and not entry.get("repairToken"):
            continue
        path = Path(versions_root) / entry["version"] / "modules.json"
        review = json.loads(path.read_text(encoding="utf-8"))["repairReview"]
        group = review.get("aggregate")
        if not parent and not group:
            continue
        if (not group or group["parent"] != parent or review["version"] != entry["version"]
                or review["token"] != entry.get("repairToken")):
            raise ValueError("聚合风险留版索引与回执不符：" + entry["version"])
        groups[parent] = group
    return groups


def prepare_aggregate(plan, issue, state, risks, groups):
    if not isinstance(plan, dict) or set(plan) != {"parent", "children"}:
        raise ValueError("聚合计划须包含 parent 和 children")
    parent, children = plan["parent"], plan["children"]
    if not isinstance(parent, str) or not isinstance(children, dict) or not children:
        raise ValueError("聚合计划须声明母项和至少一个已证实的子根因")
    parent_dimension = dimension(state, parent)
    if parent_dimension.get("status") != "risk":
        raise ValueError("聚合母项必须为开放的高风险维度")
    prior = groups.get(parent)
    group = {"parent": parent, "children": {}, "completed": {}, "closed": False}
    if prior and not prior["closed"]:
        if any(children.get(key) != link for key, link in prior["children"].items()):
            raise ValueError("聚合计划不可删除或改写已经登记的子根因")
        group = copy.deepcopy(prior)
    anchors = {item.get("id"): item for item in parent_dimension.get("evidence") or []
               if isinstance(item, dict) and item.get("id")}
    for key in children.keys() - group["children"].keys():
        link, record = children[key], risks.get(key, {})
        if (record.get("kind") != "module-finding" or not isinstance(link, dict)
                or set(link) - {"parentEvidence", "location", "reason", "sameRoot"}
                or not all(isinstance(link.get(field), str) and link[field].strip()
                           for field in ("parentEvidence", "location", "reason"))):
            raise ValueError("子根因须关联现存模块问题和母项证据：" + key)
        anchor = anchors.get(link["parentEvidence"], {})
        anchor_location = "{}:{}".format(anchor.get("file"), anchor.get("line"))
        if (anchor.get("moduleId") != record.get("moduleId")
                or anchor_location != link["location"] or link["location"] != record.get("location")):
            raise ValueError("母项证据的模块及位置须与子根因一致：" + key)
        aliases = link.get("sameRoot", {})
        if not isinstance(aliases, dict):
            raise ValueError("同根记录须按问题 ID 指定定位和共因说明")
        for alias, relation in aliases.items():
            related = risks.get(alias, {})
            if (related.get("kind") != "module-finding" or not isinstance(relation, dict)
                    or set(relation) != {"location", "reason"}
                    or not isinstance(relation.get("reason"), str) or not relation["reason"].strip()
                    or relation["location"] != related.get("location")):
                raise ValueError("同根记录须对应原问题定位并注明共因：" + alias)
            if relation["location"].rsplit(":", 1)[0] != anchor["file"]:
                raise ValueError("共享根因的记录须指向同一源文件中的共因证据：" + alias)
    aliases = [key for link in children.values() for key in link.get("sameRoot", {})]
    if len(aliases) != len(set(aliases)) or children.keys() & set(aliases):
        raise ValueError("独立子根因与同根记录不可重叠或重复登记")
    if len({link["location"] for link in children.values()}) != len(children):
        raise ValueError("独立子根因须使用各自的问题定位")
    group["children"] = children
    occupied = {key for other, tracked in groups.items() if other != parent and not tracked["closed"]
                for key in issue_scope(tracked)}
    if occupied & issue_scope(group):
        raise ValueError("子根因已登记到其他开放的聚合母项")
    remaining = children.keys() - group["completed"].keys()
    if issue == parent:
        if remaining:
            raise ValueError("聚合母项仍有子根因待留版")
        group["action"] = "close"
    elif issue in remaining:
        group["action"] = "child"
    else:
        raise ValueError("该问题不是待留版的聚合子根因")
    return group


def issue_scope(group):
    return set(group["children"]) | {alias for link in group["children"].values()
                                     for alias in link.get("sameRoot", {})}


def aggregate_progress(groups):
    return {parent: {"completed": group["completed"], "closed": group["closed"],
                     "remaining": sorted(group["children"].keys() - group["completed"].keys())}
            for parent, group in sorted(groups.items())}


def protect_aggregates(ctx, groups, allowed=None):
    from ledger import issue_records

    current = issue_records(ctx["state"])
    for parent, group in groups.items():
        if group["closed"]:
            continue
        closing = allowed and allowed["parent"] == parent and allowed["action"] == "close"
        if not closing and dimension(ctx["state"], parent).get("status") != "risk":
            raise ValueError("聚合母项须保留高风险，子项完成后单独整体复验：" + parent)
        completed = {key for child in group["completed"]
                     for key in (child, *group["children"][child].get("sameRoot", {}))}
        reopened = completed & current.keys()
        if reopened:
            raise ValueError("已留版的聚合子根因复发，须重新确认治理范围：" + ", ".join(sorted(reopened)))
        allowed_issues = allowed["issues"] if allowed and allowed["parent"] == parent else set()
        for child in issue_scope(group) - completed - allowed_issues:
            if child not in current or current[child].get("severity") == "LOW":
                raise ValueError("待治理子根因必须经各自的冻结与留版结清：" + child)


def validate_aggregate(ctx, pending, acceptance, version):
    group = copy.deepcopy(pending["aggregate"])
    parent = group["parent"]
    child = pending["issue"]
    fingerprint = ctx["currentSnapshot"]["sourceFingerprint"]
    if any(proof.get("repairToken") != pending["token"] or proof.get("sourceFingerprint") != fingerprint
           for proof in acceptance.values()):
        raise ValueError("聚合修复验收须绑定本次冻结令牌与当前源指纹")
    checked = dimension(ctx["state"], parent)
    closing = group["action"] == "close"
    if (checked.get("status") != ("good" if closing else "risk")
            or checked.get("sourceRevision") != "sha256:" + fingerprint
            or not checked.get("evidence")):
        raise ValueError("聚合维度须用当前源码复验和证据更新后留版")
    for sibling, sibling_version in group["completed"].items():
        path = Path(ctx["versionsRoot"]) / sibling_version / "modules.json"
        prior = json.loads(path.read_text(encoding="utf-8"))["repairReview"]["acceptance"]
        if any(proof[field].strip().casefold() == old[field].strip().casefold()
               for proof in acceptance.values() for old in prior.values()
               for field in ("regression", "independentReview")):
            raise ValueError("子根因或整体复验不可重复使用既有验收证据：" + sibling)
    proof = acceptance[child]
    if closing:
        if (proof.get("childVersions") != group["completed"]
                or not isinstance(proof.get("wholeScope"), str) or not proof["wholeScope"].strip()
                or pending["moduleState"] != stable_json_hash(ctx["state"]["modules"])):
            raise ValueError("整体复验须覆盖全部子项留版，且不得混入模块审计改动")
        group["closed"] = True
    else:
        group["completed"][child] = version
    return group
