"""以证据限制可推荐范围。选择和取舍由审查者结合项目目标说明。"""

AXES = {"simple": "业务简单", "domains": "多领域", "replace": "外部替换",
        "extend": "持续独立扩展", "scale": "独立发布或扩容", "ops": "团队运维能力"}
PATTERNS = {"layers": "适度分层", "modules": "模块化单体", "ports": "六边形接口",
            "plugins": "插件式", "services": "微服务"}


def candidates(signals):
    yes = {key for key in AXES if signals[key]["value"] == "yes"}
    choices = set()
    if "simple" in yes:
        choices.add("layers")
    if "domains" in yes:
        choices.add("modules")
    if "replace" in yes:
        choices.add("ports")
    if "extend" in yes:
        choices.add("plugins")
    if {"scale", "ops"} <= yes:
        choices.add("services")
    return choices


def check_fit(fit, flows):
    def check(ok):
        if not ok:
            raise ValueError("reader.fit 请核对识别证据、六项条件、推荐范围和同一流程的前后对应")

    def words(row, fields):
        check(isinstance(row, dict) and all(isinstance(row.get(k), str)
              and row[k].strip() for k in fields.split()))

    words(fit, "basis extent action reason cost confidence acceptance")
    basis, extent = fit["basis"], fit["extent"]
    check(basis in ("inspected", "requirements", "unknown"))
    check(extent in ("保持现状", "局部调整", "逐步迁移", "待验证"))
    if basis == "inspected":
        words(fit, "current")
        words(fit.get("evidence"), "entry calls data deployment")
        check(bool(flows))
    else:
        check(not fit.get("current") and not flows and extent != "保持现状")
    check(basis != "unknown" or extent == "待验证")
    signals = fit.get("signals")
    check(isinstance(signals, dict) and signals.keys() == AXES.keys())
    for row in signals.values():
        words(row, "value evidence")
        check(row["value"] in ("yes", "no", "unknown"))
    choices = fit.get("choices")
    check(isinstance(choices, list) and all(isinstance(k, str) for k in choices)
          and len(choices) == len(set(choices)) and set(choices) <= candidates(signals))
    questions = fit.get("questions", [])
    check(isinstance(questions, list) and len(questions) <= 2
          and all(isinstance(q, str) and q.strip() for q in questions))
    check(not questions or any(s["value"] == "unknown" for s in signals.values()))
    target = fit.get("nodes", [])
    check(isinstance(target, list))
    if extent in ("保持现状", "待验证"):
        check(not target and not choices)
    else:
        check(basis != "unknown" and choices and target)
        if basis == "inspected":
            check(type(fit.get("flow")) is int and 0 <= fit["flow"] < len(flows))
        for i, node in enumerate(target):
            words(node, "name role change" + (" action edge" if i else ""))
            check(node["change"] in ("新增", "变化", "保留", "拟建"))
            check(not i or node["edge"] in ("新增", "变化", "保留", "拟建"))
            if basis == "inspected":
                check(node["change"] != "拟建" and (not i or node["edge"] != "拟建"))
            if basis == "requirements":
                check(node["change"] == "拟建" and (not i or node["edge"] == "拟建"))
    scenarios = fit.get("scenarios", [])
    check(isinstance(scenarios, list))
    if scenarios:
        check(basis == "inspected" and len(scenarios) >= 2)
        words(fit, "scene")
        for item in scenarios:
            words(item, "action before after")


def project_fit(fit, flows):
    if not fit:
        return None
    check_fit(fit, flows)
    result = dict(fit)
    if fit["extent"] == "保持现状":
        result["title"] = fit["current"]
        result["graphs"] = [dict(name=f["name"], nodes=[dict(n, change="保留", edge="保留")
                            for n in f["nodes"]]) for f in flows]
    else:
        result["title"] = " ＋ ".join(PATTERNS[k] for k in fit["choices"]) or "推荐待验证"
        name = flows[fit["flow"]]["name"] if flows and fit.get("nodes") else "拟议流程"
        result["graphs"] = [dict(name=name, nodes=fit["nodes"])] if fit.get("nodes") else []
    result["axes"] = [dict(fit["signals"][key], label=label) for key, label in AXES.items()]
    return result
