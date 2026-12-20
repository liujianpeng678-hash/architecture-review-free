"""按统一口径计算问题发生率，产出供报告和修复门禁共用的判定。"""

import argparse
import json
from decimal import Decimal, localcontext
from fractions import Fraction
from pathlib import Path


KINDS = {"sample": "实测样本发生率", "test": "测试复现率", "theory": "理论概率"}
ACTIONS = {"defend": "实施防御", "retain": "保留现有保护",
           "observe": "先补证据", "no-defense": "不追加防御"}
NO_REPAIR = {"retain", "no-defense"}
SCOPE = ("version", "window", "population", "unit")


def required_text(row, *fields):
    if not isinstance(row, dict) or any(
            not isinstance(row.get(k), str) or not row[k].strip() for k in fields):
        raise ValueError("发生概率缺少有效文字：" + " / ".join(fields))


def withheld_repairs(report):
    """从已校验的报告取出不追加防御的问题键。"""
    return {key for key, plan in report.get("plans", {}).items()
            if plan.get("occurrence", {}).get("decision", {}).get("action") in NO_REPAIR}


def count(value):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("计数须是非负整数")
    return value


def percent(value):
    with localcontext() as ctx:
        ctx.prec = 12
        ratio = (Decimal(value.numerator) / Decimal(value.denominator) * 100).normalize()
        return format(ratio, "f" if ratio == 0 or ratio >= Decimal("0.000001") else "e") + "%"


def chain(path, total, evidence):
    required_text(path, "name", "source")
    if path.get("scope", evidence["scope"]) != evidence["scope"]:
        raise ValueError("路径统计口径不一致：" + path["name"])
    steps = path.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("路径缺少触发条件：" + path["name"])
    previous = last_known = total
    missing = False
    lines = [path["name"] + " · 来源 " + path["source"]]
    for step in steps:
        required_text(step, "condition")
        current = count(step.get("count"))
        if current is not None and last_known is not None and current > last_known:
            raise ValueError("后置条件计数超过已知前置计数：" + step["condition"])
        detail = f"{current if current is not None else '?'} / {previous if previous is not None else '?'}"
        if previous and current is not None:
            detail += " = " + percent(Fraction(current, previous))
        else:
            detail += "（条件概率未知）"
            missing = True
        lines.append(step["condition"] + " · " + detail)
        previous = current
        if current is not None:
            last_known = current
    return previous, lines, missing


def combine(evidence, ends, total):
    if len(ends) == 1:
        if "union" in evidence:
            raise ValueError("单路径无需另填并集")
        return ends[0], []
    union = evidence.get("union")
    if union is None:
        return None, ["缺少跨路径唯一事件计数或联合证据"]
    required_text(union, "source")
    if union.get("scope", evidence["scope"]) != evidence["scope"]:
        raise ValueError("并集统计口径不一致")
    method = union.get("method")
    value = count(union.get("count"))
    if method == "deduplicated":
        required_text(union, "key")
        line = "按 " + union["key"] + " 去重后的并集"
    elif method == "intersection" and len(ends) == 2:
        if value is None or None in ends:
            return None, ["缺少两路径终点或联合计数"]
        if value > min(ends):
            raise ValueError("交集计数超过路径终点")
        line = f"容斥 {ends[0]} + {ends[1]} − {value}"
        value = sum(ends) - value
    else:
        raise ValueError("多路径须提供去重并集，或提供两路径交集")
    known = [end for end in ends if end is not None]
    if value is not None and (value < max(known, default=0)
            or (None not in ends and value > sum(ends))
            or (total is not None and value > total)):
        raise ValueError("并集计数超出可行范围")
    return value, [line + " · 来源 " + union["source"]]


def measure(evidence):
    if evidence.get("kind") == "theory":
        required_text(evidence, "assumptions", "derivation")
        n, d = count(evidence.get("favorable")), count(evidence.get("possible"))
        lines = ["假设 · " + evidence["assumptions"], "推导 · " + evidence["derivation"]]
        if n is not None and d is not None and n > d:
            raise ValueError("理论分子超过样本空间")
        return n, d, lines, False
    total = count(evidence.get("total"))
    paths = evidence.get("paths")
    if not isinstance(paths, list) or not paths:
        raise ValueError("缺少触发路径")
    ends, lines = [], []
    missing = False
    for path in paths:
        end, detail, gap = chain(path, total, evidence)
        ends.append(end)
        lines.extend(detail)
        missing |= gap
    numerator, detail = combine(evidence, ends, total)
    return numerator, total, lines + detail, missing


def project(evidence):
    """结构缺失拒绝提交，取数异常保留问题并将发生率标为未知。"""
    required_text(evidence, "event", "protections", "source", "confidence", "limits", "kind",
                  "trigger")
    kind = evidence["kind"]
    if kind not in KINDS:
        raise ValueError("发生概率类型无效")
    scope = evidence.get("scope")
    required_text(scope, *SCOPE)
    decision = evidence.get("decision")
    required_text(decision, "action", "reason", "loss", "goal", "performance", "maintenance")
    action = decision["action"]
    if action not in ACTIONS or type(decision.get("essential")) is not bool:
        raise ValueError("防御动作或必要保护标记无效")
    if decision["essential"] and action == "no-defense":
        raise ValueError("必要保护须保留、补强或先取证并保留")
    lines = [
        "事件 · " + evidence["event"],
        "口径 · " + " / ".join(scope[k] for k in SCOPE),
        "触发链 · " + evidence["trigger"],
        "已有保护 · " + evidence["protections"],
        "数据来源 · " + evidence["source"],
    ]
    value = None
    missing = False
    try:
        n, d, detail, missing = measure(evidence)
        lines += detail
        if n is not None and d:
            value = Fraction(n, d)
            lines.append(f"总比例 · {n} / {d} = {percent(value)}")
            if n == 0 and kind != "theory":
                lines.append("样本观察到 0 次，仍须考虑样本量及现有保护")
        else:
            lines.append(f"总比例 · {n if n is not None else '?'} / {d if d is not None else '?'}，缺计数或分母为空")
    except ValueError as exc:
        lines.append("数据待核 · " + str(exc))
    if value is None or missing or action == "observe":
        required_text(evidence, "collect")
        lines.append("最小取证 · " + evidence["collect"])
    if action == "no-defense" and value is None:
        raise ValueError("发生率未知时不能以此判定不追加防御")
    lines += ["可信度 · " + evidence["confidence"], "局限 · " + evidence["limits"]]
    verdict = [ACTIONS[action] + " · " + decision["reason"],
               "单次实际损失 · " + decision["loss"], "项目目标 · " + decision["goal"],
               "性能成本 · " + decision["performance"], "维护成本 · " + decision["maintenance"]]
    if decision["essential"]:
        verdict.append("保留并复验必要保护")
    return dict(result=KINDS[kind] + " " + (percent(value) if value is not None else "未知"),
                details=lines, action=action, verdict=verdict)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    try:
        data = json.loads(parser.parse_args().input.read_text("utf-8-sig"))
        print(json.dumps(project(data), ensure_ascii=False, indent=2))
    except (OSError, ValueError) as exc:
        parser.exit(1, str(exc) + "\n")
