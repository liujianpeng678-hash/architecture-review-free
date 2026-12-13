"""修复证据采集、留版校验和逐版汇报。"""
import json
from pathlib import Path
import re
import subprocess
import unicodedata
import uuid

from audit_contract import stable_json_hash


def identity(value):
    if not isinstance(value, str):
        raise ValueError("缺少身份或可追溯引用")
    key = "".join(unicodedata.normalize("NFKC", value).casefold().split())
    if not re.fullmatch(r"[\w@./:+-]+", key) or key in {"pass", "ok", "none", "unknown", "self", "待定"}:
        raise ValueError("身份或引用无效")
    return key


def reference(value):
    ref = identity(value)
    if not re.fullmatch(r"[\w.-]+:[\w./@+-][\w./@:+-]*", ref):
        raise ValueError("须提供来源及可追溯标识")
    return ref


def binding(pending, fingerprint):
    return {"repairToken": pending["token"], "baseline": pending["baseline"],
            "sourceFingerprint": fingerprint, "issues": sorted(pending["issues"])}


def capture(args, contract):
    from version import (codemap_paths, current_context, now_iso, read_json,
                         version_lock, write_json_atomic)
    from audit_state import AuditStateRepository
    from repair_gate import PENDING_FILE

    root, codemap, state = codemap_paths(args.root, args.state)
    path = Path(codemap) / PENDING_FILE
    command = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
    if not command:
        raise ValueError("须提供实际测试命令")
    identity(args.author)
    with version_lock(codemap), AuditStateRepository(state, contract).writer_lock():
        pending = read_json(path)
        start = current_context(root, codemap, state, use_cache=False)
        index = start["index"]
        if (pending["token"] != args.expected_token or pending["statePath"] != state
                or pending["baseline"] != index["latestVersion"] or index["activeVersion"] != index["latestVersion"]
                or pending.get("fixAuthor", args.author) != args.author):
            raise ValueError("非当前冻结或修复者已变更")
        pending["fixAuthor"] = args.author
        pending.pop("run", None)
        write_json_atomic(path, pending)
        run_id = uuid.uuid4().hex
        folder = Path(codemap) / "repair-runs" / run_id
        fp = start["currentSnapshot"]["sourceFingerprint"]
        result = subprocess.run(command, cwd=root, capture_output=True, encoding="utf-8", errors="replace")
        run = {**binding(pending, fp), "runId": run_id, "fixAuthor": args.author,
               "command": command, "exitCode": result.returncode, "recordedAt": now_iso(),
               "stdout": result.stdout, "stderr": result.stderr}
        write_json_atomic(folder / "run.json", run)
        end = current_context(root, codemap, state, use_cache=False)
        if (end["currentSnapshot"]["sourceFingerprint"] != fp or end["currentSnapshot"]["unreadable"]
                or read_json(path) != pending):
            raise ValueError("测试期间源码或冻结发生变化")
        link = {"runId": run_id, "runSha256": stable_json_hash(run)}
        pending["run"] = link
        write_json_atomic(path, pending)
        return {**binding(pending, fp), **link, "folder": str(folder), "exitCode": result.returncode,
                "status": "pending" if result.returncode else "CAPTURED"}


def validate_bundle(bundle, pending, fp, acceptance, independent):
    run, review = bundle["run"], bundle["review"]
    common = binding(pending, fp)
    link = pending["run"]
    if (stable_json_hash(run) != link["runSha256"] or run["runId"] != link["runId"]
            or run["fixAuthor"] != pending["fixAuthor"] or not run["command"]
            or type(run["exitCode"]) is not int or run["exitCode"] != 0
            or any(run.get(k) != v for k, v in common.items())):
        raise ValueError("测试产物已变化、错版或退出码非零")
    if any(review.get(k) != v for k, v in {**common, **link}.items()):
        raise ValueError("复审未绑定当前测试与冻结")
    author, reviewer = identity(run["fixAuthor"]), identity(review["reviewer"])
    mode = review.get("mode")
    if (mode not in {"self", "independent"} or independent and mode != "independent"
            or (mode == "independent") != (author != reviewer)):
        raise ValueError("复审身份或独立性不合格")
    ref = reference(review["reference"])
    if ref in {author, reviewer} or review.get("verdict") != "pass":
        raise ValueError("须提供通过的复审及独立来源引用")
    if set(review["checks"]) != set(common["issues"]):
        raise ValueError("复审范围不完整")
    for key, item in acceptance.items():
        check = review["checks"][key]
        if (item.get("regressionStatus") != "pass" or item.get("reviewStatus") != "pass"
                or any(item.get(k) != v for k, v in {**link, "repairToken": pending["token"],
                "sourceFingerprint": fp, "fixAuthor": run["fixAuthor"], "reviewer": review["reviewer"],
                "reviewSha256": stable_json_hash(review), "independentReview": check["observation"],
                "resolution": check["resolution"], "regression": check["test"]}.items())
                or "progressReport" in item or check.get("verdict") != "pass"):
            raise ValueError("逐项验收与测试或复审产物不一致")
        test = check["test"]
        if (not isinstance(test, str) or not re.search(r"[A-Za-z_\u4e00-\u9fff]", test)
                or len(test.strip()) < 3 or "\n" in test
                or test.strip().casefold() in {"pass", "passed", "success", "tests", "test", "通过"}):
            raise ValueError("须提供具体的通过用例")
        pattern = re.compile(r"(?<!\w)" + re.escape(test) + r"(?!\w)")
        matches = [pattern.sub("", line) for line in (run["stdout"] + "\n" + run["stderr"]).splitlines()
                   if pattern.search(line)]
        if (not any(re.search(r"\b(?:ok|passed|pass|success)\b|通过", line, re.I) for line in matches)
                or any(re.search(r"\b(?:fail(?:ed)?|error|skipped)\b|失败|跳过", line, re.I) for line in matches)):
            raise ValueError("测试输出缺少对应的通过用例")
        if (not re.fullmatch(r".+:[1-9]\d*", check["location"])
                or check["observation"] == check["resolution"]
                or any(len(re.sub(r"\W", "", check[field])) < 8
                       for field in ("resolution", "observation"))):
            raise ValueError("复审须具体记录代码位置、修复和行为观察")


def collect_bundle(ctx, pending, evidence):
    from version import read_json
    if not pending.get("run"):
        raise ValueError("缺少本次冻结的实跑测试，请先执行 run")
    folder = Path(ctx["versionsRoot"]).parent / "repair-runs" / pending["run"]["runId"]
    bundle = {key: read_json(folder / (key + ".json")) for key in ("run", "review")}
    required = bool(pending.get("aggregate")) or any(
        row.get("severity") == "HIGH" or row.get("status") == "risk" for row in pending["issues"].values())
    validate_bundle(bundle, pending, ctx["currentSnapshot"]["sourceFingerprint"], evidence, required)
    paths = {f["path"] for f in ctx["currentSnapshot"]["files"]}
    for check in bundle["review"]["checks"].values():
        relative, line = check["location"].rsplit(":", 1)
        if relative not in paths:
            raise ValueError("复审定位不属于当前源码快照")
        with (Path(ctx["versionsRoot"]).parent.parent / relative).open("rb") as source:
            if not any(n == int(line) for n, _ in enumerate(source, 1)):
                raise ValueError("复审行号超出源码范围")
    for entry in ctx["index"]["versions"]:
        if entry.get("proofVersion"):
            prior = read_json(Path(ctx["versionsRoot"]) / entry["version"] / "modules.json")
            old = prior["repairReview"]["proof"]["review"]
            if identity(old["reference"]) == identity(bundle["review"]["reference"]):
                raise ValueError("复审来源引用已用于其他版本")
    return bundle


def progress(index):
    seen = set()
    for entry in index["versions"]:
        if not entry.get("proofVersion"):
            continue
        expected = {k: entry[k] for k in ("version", "repairToken", "manifestSha256", "sourceFingerprint")}
        if "report" not in entry:
            if entry != index["versions"][-1]:
                raise ValueError("历史版本缺少逐项汇报回执")
            return expected
        report = entry["report"]
        ref = reference(report["messageRef"])
        if (stable_json_hash(report) != entry.get("reportSha256") or ref in seen
                or not report["recordedAt"] or expected["version"] not in report["text"]
                or any(report.get(k) != v for k, v in expected.items())):
            raise ValueError("逐版汇报回执重复、损坏或错版")
        seen.add(ref)
    return None


def record_report(args):
    from version import (codemap_paths, load_index, now_iso, verify_repository,
                         version_lock, write_json_atomic)
    root, codemap, state = codemap_paths(args.root, args.state)
    versions = Path(codemap) / "versions"
    with version_lock(codemap):
        index = load_index(versions)
        if not index["versions"] or verify_repository(root, codemap, state, check_live=False)["errors"]:
            raise ValueError("须先核验留版历史")
        entry = index["versions"][-1]
        if (not entry.get("proofVersion") or entry["version"] != args.version
                or entry["repairToken"] != args.expected_token):
            raise ValueError("只能登记当前修复版的汇报")
        old = entry.get("report")
        if old:
            if old["text"] != args.text or old["messageRef"] != args.message_ref:
                raise ValueError("已登记汇报不可改写")
            return old
        if args.version not in args.text or len(args.text.replace(args.version, "").strip()) < 10:
            raise ValueError("须记录包含版本、修复和回归的已发送原文")
        report = {**progress(index), "text": args.text, "messageRef": args.message_ref,
                  "recordedAt": now_iso()}
        entry.update(report=report, reportSha256=stable_json_hash(report))
        progress(index)
        write_json_atomic(versions / "index.json", index)
        return report
