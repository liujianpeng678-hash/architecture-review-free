"""用同一工作负载的端到端样本与独占关键路径区间解释耗时变化。"""
import argparse
import json
import math
from pathlib import Path
from statistics import mean


def require(ok, field):
    if not ok:
        raise ValueError("performance." + field)


def words(row, fields):
    for key in fields.split():
        require(isinstance(row.get(key), str) and row[key].strip(), key)


def number(value):
    return type(value) in (int, float) and 0 <= value <= 1e15


def series(run, mode):
    require(isinstance(run, dict), "before/after")
    words(run, "revision source")
    context = run.get("context")
    require(isinstance(context, dict), "context")
    words(context, "device data workload cache load")
    samples = run.get("samplesMs")
    require(isinstance(samples, list) and samples and all(map(number, samples)), "samplesMs")
    require(mode != "measured" or len(samples) >= 2, "实测每侧至少两次")
    return dict(mean=mean(samples), low=min(samples), high=max(samples), n=len(samples),
                source=run["source"], revision=run["revision"], context=context)


def attribution(rows, before, after, known_issues):
    """区间以各轮入口为零点，跨操作、模块和行统一核对重叠。"""
    require(isinstance(rows, list), "rows")
    used = [[[] for _ in samples] for samples in (before, after)]
    result, seen = [], set()
    for row in rows:
        require(isinstance(row, dict), "rows")
        words(row, "id scenario operation module evidence")
        require(row["id"] not in seen, "rows.id 重复")
        seen.add(row["id"])
        issues = row.get("issues", [])
        require(isinstance(issues, list) and all(isinstance(k, str) for k in issues)
                and len(set(issues)) == len(issues), "rows.issues")
        require(known_issues is None or set(issues) <= known_issues, "rows.issues 未知问题")
        count = row.get("count")
        require(type(count) is int and count > 0, "rows.count")
        averages = []
        for side, samples, occupied in zip(("beforeSpans", "afterSpans"), (before, after), used):
            runs = row.get(side)
            require(isinstance(runs, list) and len(runs) == len(samples), side + " 轮次")
            totals = []
            for spans, runtime, occupied_run in zip(runs, samples, occupied):
                require(isinstance(spans, list) and len(spans) == count, side + " 频次")
                total = 0
                for span in spans:
                    require(isinstance(span, list) and len(span) == 2 and all(map(number, span))
                            and span[0] <= span[1] <= runtime, side + " 区间超出端到端样本")
                    start, end = span
                    if start < end:
                        occupied_run.append((start, end))
                    total += end - start
                totals.append(total)
            averages.append(mean(totals) / count)
        left, right = averages
        delta = (left - right) * count
        result.append(dict(id=row["id"], scenario=row["scenario"], operation=row["operation"],
                           module=row["module"], evidence=row["evidence"], issues=issues,
                           count=count, beforeMs=left, afterMs=right, deltaMs=delta))
    for side in used:
        for spans in side:
            spans.sort()
            require(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])), "关键路径区间重叠")
    return result


def project(data, known_issues=None):
    require(isinstance(data, dict), "记录应为对象")
    words(data, "mode scope entry result coverage")
    mode = data["mode"]
    require(mode in {"measured", "estimate", "simulated", "unmeasured"}, "mode")
    if mode == "estimate":
        words(data, "assumptions")
    scope = data["scope"]
    require(scope in {"workload", "project"}, "scope")
    if scope == "project":
        words(data, "frequencySource")
        require(mode not in {"estimate", "simulated"}, "估算和模拟限指定工作负载")
    issues = data.get("issues", [])
    require(isinstance(issues, list) and all(isinstance(k, str) for k in issues)
            and len(set(issues)) == len(issues), "issues")
    require(known_issues is None or set(issues) <= known_issues, "issues 未知问题")
    extra = data.get("otherMetrics", [])
    require(isinstance(extra, list), "otherMetrics")
    for metric in extra:
        require(isinstance(metric, dict), "otherMetrics")
        words(metric, "name unit before after source")
    before, after = [series(data[k], mode) if data.get(k) is not None else None
                     for k in ("before", "after")]
    rows = data.get("rows", [])
    require(isinstance(rows, list), "rows")
    result = dict(mode=mode, scope=scope, status="未测", before=before, after=after,
                  issues=issues, rows=[], reductionPct=None, unexplainedMs=None, unexplainedPp=None)
    if mode == "unmeasured" or not (before and after):
        words(data, "reason")
        require(not rows, "缺少成对样本时不可分摊")
    elif before["context"] != after["context"]:
        require(not rows, "不可比时不可分摊")
        result["status"] = "不可比"
    elif before["mean"] == 0:
        require(not rows, "零基线时不可分摊")
        result["status"] = "零基线，无法计算比例"
    else:
        base = before["mean"]
        delta = base - after["mean"]
        contributions = attribution(rows, data["before"]["samplesMs"], data["after"]["samplesMs"],
                                    known_issues)
        remainder = delta - math.fsum(row["deltaMs"] for row in contributions)
        if before["low"] > after["high"]:
            status = "耗时减少"
        elif after["low"] > before["high"]:
            status = "耗时增加"
        else:
            status = "未见明确变化（观测范围重叠）"
        for row in contributions:
            row["contributionPp"] = percentage(row["deltaMs"], base)
        result.update(status=status, reductionPct=percentage(delta, base), rows=contributions,
                      unexplainedMs=remainder, unexplainedPp=percentage(remainder, base))
    result["lines"] = lines(data, result, extra)
    return result


def percentage(delta, base):
    value = 100 * delta / base
    require(math.isfinite(value), "基线与差值过于悬殊，无法表示百分比")
    return value


def lines(data, result, extra):
    mode = {"measured": "重复实测", "estimate": "评估估算",
            "simulated": "合成演示", "unmeasured": "未测"}[data["mode"]]
    if result["status"] == "未测" and data["mode"] == "measured":
        mode = "实测对照未齐"
    scope = {"workload": "指定工作负载", "project": "项目代表性工作负载"}[data["scope"]]
    output = [f'{mode} · {scope} · {result["status"]}',
              f'{data["entry"]} → {data["result"]} · 覆盖 {data["coverage"]}']
    for key, label in (("frequencySource", "频次来源"), ("assumptions", "估算假设"),
                       ("reason", "证据缺口")):
        if data.get(key):
            output.append(f"{label} · {data[key]}")
    for side, label in (("before", "调整前"), ("after", "调整后")):
        run = result[side]
        if run is None:
            output.append(f"{label} · 暂无样本")
            continue
        ctx = run["context"]
        output.append(f'{label} · {run["mean"]:.2f} ms（{run["n"]} 次，'
                      f'{run["low"]:.2f}–{run["high"]:.2f} ms）· {run["revision"]} · {run["source"]} · '
                      f'设备 {ctx["device"]} / 数据 {ctx["data"]} / 工作负载 {ctx["workload"]} / '
                      f'缓存 {ctx["cache"]} / 负载 {ctx["load"]}')
    if result["reductionPct"] is not None:
        output.append(f'平均耗时减少率（负值为回退） {result["reductionPct"]:+.2f}%')
        for row in result["rows"]:
            row["line"] = (f'{row["scenario"]} / {row["operation"]} / {row["module"]} · '
                           f'{row["beforeMs"]:.2f} → {row["afterMs"]:.2f} ms × {row["count"]} · '
                           f'{row["deltaMs"]:+.2f} ms，{row["contributionPp"]:+.2f} 个百分点 · '
                           f'{row["evidence"]}')
            output.append(row["line"])
        output.append(f'未解释差额 {result["unexplainedMs"]:+.2f} ms，'
                      f'{result["unexplainedPp"]:+.2f} 个百分点')
    for metric in extra:
        output.append(f'{metric["name"]} · {metric["before"]} → {metric["after"]} '
                      f'{metric["unit"]} · {metric["source"]}')
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(project(json.loads(args.input.read_text("utf-8-sig"))),
                         ensure_ascii=False, indent=2))
    except ValueError as exc:
        parser.exit(2, str(exc) + "\n")
