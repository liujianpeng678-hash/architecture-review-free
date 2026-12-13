#!/usr/bin/env python3
"""render.py — regenerate codemap.html + codemap.md from modules.json.

modules.json is the single source of truth. The HTML and MD are pure projections
of it and must never be hand-edited. Run scan.py --write before rendering so LoC /
content hashes are current.

Usage:
  python render.py --state modules.json \
      --template assets/template.html \
      --out-html codemap.html --out-md codemap.md

Stdlib only.
"""
import argparse, json, os, re
from urllib.parse import quote
from pathlib import Path
from html import escape
from base64 import b64encode
from hashlib import sha256
from reader import project

from ledger import build_maintenance_ledger, split_report_themes


DIMENSION_DEFS = [
    {"id": "responsibility", "lens": "split", "order": 1,
     "label": "Module responsibilities", "labelZh": "模块职责",
     "question": "Does each module own one coherent responsibility?",
     "questionZh": "每个模块是不是只管自己的事？"},
    {"id": "boundary", "lens": "split", "order": 2,
     "label": "Module boundaries", "labelZh": "模块边界",
     "question": "Do UI, combat, persistence, and data stay inside their boundaries?",
     "questionZh": "UI、战斗、存档、数据有没有互相乱伸手？"},
    {"id": "contract", "lens": "connect", "order": 3,
     "label": "Contracts and interfaces", "labelZh": "Contract / 接口",
     "question": "Do modules communicate through stable interfaces, events, and data structures?",
     "questionZh": "模块是不是通过固定接口、事件和数据结构沟通？"},
    {"id": "dependency", "lens": "connect", "order": 4,
     "label": "Dependency direction", "labelZh": "依赖方向",
     "question": "Are there cycles, reversed layers, or wide change blast radii?",
     "questionZh": "有没有循环依赖、底层反向依赖上层、改一处牵一大片？"},
    {"id": "data_logic", "lens": "change", "order": 5,
     "label": "Data and logic separation", "labelZh": "数据与逻辑分离",
     "question": "Can content be added as data without editing many code paths?",
     "questionZh": "新增武器、怪物、商品，是加数据就行吗？"},
    {"id": "composition_state", "lens": "change", "order": 6,
     "label": "State and composition", "labelZh": "状态与组合",
     "question": "Are complex behaviors composed with state machines and components?",
     "questionZh": "复杂行为有没有状态机和组件，而不是无限 if/else 与继承？"},
    {"id": "evolution", "lens": "change", "order": 7,
     "label": "Long-term evolution", "labelZh": "长期演进",
     "question": "Can old saves and data upgrade through stable IDs and migrations?",
     "questionZh": "旧存档、旧数据和稳定 ID 能不能升级？"},
    {"id": "safeguards", "lens": "protect", "order": 8,
     "label": "Engineering safeguards", "labelZh": "工程保障",
     "question": "Can regressions be detected, traced, and recovered quickly?",
     "questionZh": "改坏后能不能及时发现、追踪并恢复？"},
]

LENS_DEFS = [
    {"id": "split", "label": "Split", "labelZh": "分", "order": 1,
     "question": "Who owns each responsibility, and where are the boundaries?",
     "questionZh": "每个模块管什么，哪些事情不归它管？",
     "dimensionIds": ["responsibility", "boundary"]},
    {"id": "connect", "label": "Connect", "labelZh": "连", "order": 2,
     "question": "How do modules communicate, and who depends on whom?",
     "questionZh": "模块怎么沟通，谁依赖谁？",
     "dimensionIds": ["contract", "dependency"]},
    {"id": "change", "label": "Change", "labelZh": "变", "order": 3,
     "question": "Can the system add content, combine behavior, and upgrade old data safely?",
     "questionZh": "加内容、改行为、升旧数据，会不会牵一大片？",
     "dimensionIds": ["data_logic", "composition_state", "evolution"]},
    {"id": "protect", "label": "Protect", "labelZh": "保", "order": 4,
     "question": "Can a bad change be found, traced, and recovered?",
     "questionZh": "改坏了能否发现、追踪并恢复？",
     "dimensionIds": ["safeguards"]},
]

VALID_STATUSES = {"good", "warning", "risk", "unknown"}
STATUS_RANK = {"good": 0, "unknown": 1, "warning": 2, "risk": 3}


def effective_lang(meta):
    raw = (meta or {}).get("lang")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return "zh"


def normalize_architecture(state):
    """Return a validated four-lens/eight-dimension projection.

    Old state files remain renderable: absent structured audit data becomes explicit
    `unknown`, never an invented pass. When structured data is present, warning/risk
    results must carry evidence and every referenced module id must exist.
    """
    modules = {m.get("id") for m in state.get("modules", []) if m.get("id")}
    raw_dims = state.get("architectureDimensions") or []
    if not isinstance(raw_dims, list):
        raise ValueError("architectureDimensions must be an array")
    by_dim = {}
    allowed_dims = {d["id"] for d in DIMENSION_DEFS}
    for item in raw_dims:
        if not isinstance(item, dict) or item.get("id") not in allowed_dims:
            raise ValueError("architectureDimensions contains an unknown or malformed id")
        if item["id"] in by_dim:
            raise ValueError(f"duplicate architecture dimension: {item['id']}")
        by_dim[item["id"]] = item

    dims = []
    for definition in DIMENSION_DEFS:
        src = by_dim.get(definition["id"], {})
        status = src.get("status", "unknown")
        if status not in VALID_STATUSES:
            raise ValueError(f"invalid architecture status for {definition['id']}: {status}")
        score = src.get("score")
        if score is not None and (isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 100):
            raise ValueError(f"invalid architecture score for {definition['id']}")
        evidence = src.get("evidence") or []
        if not isinstance(evidence, list):
            raise ValueError(f"evidence must be an array for {definition['id']}")
        normalized_evidence = []
        for ev in evidence:
            if isinstance(ev, str):
                ev = {"type": "note", "description": ev}
            if not isinstance(ev, dict) or not ev.get("description"):
                raise ValueError(f"malformed evidence for {definition['id']}")
            normalized_evidence.append({k: ev.get(k) for k in (
                "id", "type", "description", "file", "symbol", "line", "moduleId") if ev.get(k) is not None})
        if status in {"warning", "risk"} and not normalized_evidence:
            raise ValueError(f"{status} architecture dimension requires evidence: {definition['id']}")
        related = src.get("relatedModules") or []
        if not isinstance(related, list) or any(mid not in modules for mid in related):
            raise ValueError(f"architecture dimension references an unknown module: {definition['id']}")
        dim = dict(definition)
        dim.update({
            "status": status,
            "score": score,
            "summary": src.get("summary") or ("Evidence has not been structured yet." if effective_lang(state.get("meta")) != "zh" else "尚未完成结构化审计。"),
            "evidence": normalized_evidence,
            "relatedModules": related,
            "recommendation": src.get("recommendation") or "",
            "sourceRevision": src.get("sourceRevision") or state.get("meta", {}).get("rev"),
            "verifiedAt": src.get("verifiedAt"),
            "inheritedFrom": src.get("inheritedFrom"),
        })
        dims.append(dim)

    raw_lenses = state.get("architectureLenses") or []
    if not isinstance(raw_lenses, list):
        raise ValueError("architectureLenses must be an array")
    by_lens = {}
    allowed_lenses = {x["id"] for x in LENS_DEFS}
    for item in raw_lenses:
        if not isinstance(item, dict) or item.get("id") not in allowed_lenses:
            raise ValueError("architectureLenses contains an unknown or malformed id")
        if item["id"] in by_lens:
            raise ValueError(f"duplicate architecture lens: {item['id']}")
        by_lens[item["id"]] = item

    dim_by_id = {d["id"]: d for d in dims}
    lenses = []
    for definition in LENS_DEFS:
        src = by_lens.get(definition["id"], {})
        owned = [dim_by_id[i] for i in definition["dimensionIds"]]
        status = max((d["status"] for d in owned), key=lambda x: STATUS_RANK[x])
        scores = [d["score"] for d in owned]
        score = round(sum(scores) / len(scores)) if scores and all(s is not None for s in scores) else None
        issues = [
            {"dimensionId": d["id"], "label": d["label"], "labelZh": d["labelZh"],
             "status": d["status"], "summary": d["summary"],
             "recommendation": d["recommendation"], "relatedModules": d["relatedModules"]}
            for d in sorted(owned, key=lambda d: (-STATUS_RANK[d["status"]], d["order"]))
            if d["status"] in {"risk", "warning", "unknown"}
        ][:3]
        lens = dict(definition)
        lens.update({
            "status": status,
            "score": score,
            "summary": src.get("summary") or next((d["summary"] for d in owned if d["status"] == status), owned[0]["summary"]),
            "issues": issues,
        })
        lenses.append(lens)

    version = state.get("auditVersion") or {
        "version": None,
        "mode": "working",
        "baseline": None,
        "trigger": "structured-view",
        "scope": [],
        "createdAt": None,
    }
    delta = state.get("auditDelta")
    if delta is not None and not isinstance(delta, dict):
        raise ValueError("auditDelta must be an object or null")
    return lenses, dims, version, delta


def health_color(s):
    if s is None: return "#6b7280"
    if s < 50:  return "#e0524b"
    if s < 65:  return "#e0804a"
    if s < 75:  return "#d9a441"
    if s < 85:  return "#8f969d"
    return "#5d6b63"


def band_order(state):
    return [b["id"] for b in state.get("bands", []) if not b.get("wire")]


def load_standard(state_path, explicit=None):
    """Effective audit standard: explicit path → project override next to the state
    file (`<state dir>/standard.json`) → the skill's default `reference/standard.json`."""
    candidates = []
    if explicit:
        candidates.append(explicit)
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(state_path)), "standard.json"))
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "reference", "standard.json"))
    for c in candidates:
        if c and os.path.isfile(c):
            try:
                return json.load(open(c, encoding="utf-8"))
            except (ValueError, OSError):
                pass
    return None


def render_site(index, live_html, project_name='架构审查', versions_root=None):
    """Version browser over the existing live page and immutable archived HTML."""
    options = ['<option value="current">当前工作视图</option>']
    legacy = {}
    for entry in reversed(index["versions"]):
        version = entry["version"]
        if re.fullmatch(r"audit-v[0-9]+", version):
            if versions_root:
                folder = Path(versions_root) / version
                page = folder / "codemap.html"
                current = False
                if page.is_file():
                    with page.open("rb") as handle:
                        current = b'data-reader="four"' in handle.read(2048)
                if not current:
                    legacy[version] = project_archive(folder)
            prefix = "V" + str(int(version.split("-v")[1]))
            title = "首次审查" if entry == index["versions"][0] else "修复复评" if entry.get("repairToken") else "增量审查"
            label = prefix + " · " + title + ("（最新）" if version == index.get("latestVersion") else "")
            options.append(f'<option value="{version}">{label}</option>')
    live = quote(live_html.replace(os.sep, "/"))
    return """<!doctype html>
<html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>架构审查版本</title>
<style>
body{margin:0;height:100dvh;display:grid;grid-template-rows:auto minmax(0,1fr);font:14px system-ui;color:#172033;background:#f4f7fb}
nav{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;width:min(850px,92%);margin:auto;padding:12px 0;border-bottom:1px solid #d8e1ef}
body{background:white;font-family:"Microsoft YaHei",sans-serif;color:#172e3a}
strong{font-size:17px;overflow-wrap:anywhere}label{margin-left:auto}select{max-width:72%}
select{font:inherit;border:1px solid #a9b9d2;border-radius:5px;background:white;padding:5px;color:inherit}
iframe{width:100%;height:100%;border:0}
</style>
<nav><strong>""" + escape(str(project_name)) + """ · 架构审查</strong><label for="audit-version">查看版本</label><select id="audit-version">""" + "".join(options) + """</select></nav>
<iframe id="audit-page" title="架构审查"></iframe>
<script>
const picker=document.getElementById("audit-version"), page=document.getElementById("audit-page");
function selectVersion(){
  const version=location.hash.slice(1);
  picker.value=[...picker.options].some(option=>option.value===version)?version:"current";
  const target=picker.value==="current"?""" + json.dumps(live) + """:`versions/${picker.value}/codemap.html`;
  const legacy=""" + json.dumps(legacy, ensure_ascii=False).replace("<", "\\u003c") + """;
  if(Object.hasOwn(legacy,picker.value))page.srcdoc=legacy[picker.value];
  else{page.src=new URL(target,document.baseURI).href;page.removeAttribute("srcdoc");}
}
picker.onchange=()=>{location.hash=picker.value;};
window.addEventListener("message",e=>{
  if(e.source===page.contentWindow && [...picker.options].some(o=>o.value===e.data?.baseline))
    location.hash=e.data.baseline;
});
window.addEventListener("hashchange",selectVersion);
selectVersion();
</script></html>
"""


def project_archive(folder):
    """以只读方式投影旧留版，不改动其清单或产物。"""
    path = Path(folder) / "modules.json"
    template = Path(__file__).resolve().parents[1] / "assets" / "template.html"
    return render_html(json.loads(path.read_text("utf-8-sig")), template.read_text("utf-8"),
                       load_standard(path), path)


def render_html(state, template, standard=None, state_path=None):
    lenses, dimensions, version, delta = normalize_architecture(state)
    clean_themes, legacy_cov = split_report_themes(state.get("reportThemes", []))
    ledger = state.get("maintenanceLedger") or build_maintenance_ledger(state_path, state)
    overview = project(state, state_path)
    marks, freshness = overview.pop("marks"), overview.pop("freshness")
    mod_views = []
    for m in state.get("modules", []):
        view = {k: m.get(k) for k in (
            "id", "label", "band", "path", "desc", "coupling", "deps",
            "loc", "score", "grade", "tags", "findings", "reviewMeta",
            "lastFix", "tests", "contentHash", "auditedHash",
            "testsHash", "auditedTestsHash", "auditedDepsHash")}
        mid = m.get("id")
        if mid and mid in legacy_cov and not view.get("reviewMeta"):
            view["legacyCoverageNote"] = legacy_cov[mid]
        view.update(detach=marks[mid], freshness=freshness[mid])
        if type(view["score"]) is not int or not 0 <= view["score"] <= 100:
            view["score"] = view["grade"] = None
        mod_views.append(view)
    data = {
        "meta": state.get("meta", {}),
        "bands": state.get("bands", []),
        "spine": state.get("spine", []),
        "reportThemes": clean_themes,
        "architectureLenses": lenses,
        "architectureDimensions": dimensions,
        "auditVersion": version,
        "auditDelta": delta,
        "repairReview": state.get("repairReview"),
        "maintenanceLedger": ledger,
        "standard": standard,
        "modules": mod_views,
        "reader": overview,
    }
    blob = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    if "__OVERVIEW__" in template:
        assets = Path(__file__).resolve().parents[1] / "assets"
        template = template.replace("__OVERVIEW__", (assets / "overview.html").read_text("utf-8"))
        template = template.replace("__READER_CODE__", (assets / "overview.js").read_text("utf-8"))
        blob = "JSON.parse(" + json.dumps(blob, ensure_ascii=False) + ")"
    page = template.replace("__ARCH_DATA__", blob)
    if 'id="readerStyle"' in template:
        script = page.split("<script>", 1)[1].split("</script>", 1)[0]
        digest = b64encode(sha256(script.encode("utf-8")).digest()).decode("ascii")
        policy = f"default-src 'none'; script-src 'sha256-{digest}'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
        page = page.replace("<head>", f'<head>\n<meta http-equiv="Content-Security-Policy" content="{policy}">', 1)
    return page


def render_md(state, state_path=None):
    meta = state.get("meta", {})
    lang_zh = effective_lang(meta) == "zh"
    lenses, dimensions, version, delta = normalize_architecture(state)
    ledger = state.get("maintenanceLedger") or build_maintenance_ledger(state_path, state)
    mods = [m for m in state.get("modules", []) if m.get("score") is not None]
    out = []
    proj = meta.get("project", "项目" if lang_zh else "Project")
    md_path = meta.get("mdPath", "codemap.md")
    html_path = meta.get("htmlPath", "codemap.html")
    html_base = os.path.basename(html_path)
    if lang_zh:
        out.append("<!--")
        out.append(f"  书面报告：{md_path}")
        out.append(f"  交互视图：{html_path}")
        out.append("-->\n")
        out.append(f"# {proj} — 功能模块质量审计报告\n")
        out.append(f"> **交互式架构图：** [`{html_path}`]({html_base}) — "
                   "查看逐模块评分、审计发现、源码行数与依赖图。本文档为书面审计报告。\n")
        gen = meta.get("generatedAt", "—")
        loc_line = meta.get("locLine") or (
            f"{meta.get('tracked_loc','?')} 行源码（共 {meta.get('tracked_files','?')} 个受跟踪文件）")
        out.append(f"**生成日期：** {gen} · **已评模块：** {len(mods)} · **规模：** {loc_line}\n")
    else:
        out.append("<!--")
        out.append(f"  This file:        {md_path}   (written report)")
        out.append(f"  Interactive map:  {html_path}")
        out.append("-->\n")
        out.append(f"# {proj} — Functional Module Quality Audit\n")
        out.append(f"> **Interactive view:** [`{html_path}`]({html_base}) — "
                   "per-module scores, findings, LoC, and the dependency graph. This file is the written report.\n")
        gen = meta.get("generatedAt", "")
        loc_line = meta.get("locLine") or (
            f"{meta.get('tracked_loc','?')} tracked LoC across {meta.get('tracked_files','?')} files")
        out.append(f"**Generated:** {gen} · **Modules:** {len(mods)} · **Size:** {loc_line}\n")

    out.append("## 分 · 连 · 变 · 保\n" if lang_zh else "## Split · Connect · Change · Protect\n")
    out.append("| 入口 | 状态 | 分数 | 结论 |" if lang_zh else "| Lens | Status | Score | Summary |")
    out.append("|---|:--:|--:|---|")
    for lens in lenses:
        label = lens["labelZh"] if lang_zh else lens["label"]
        score = lens["score"] if lens["score"] is not None else "—"
        out.append(f"| {label} | {lens['status']} | {score} | {lens['summary']} |")
    out.append("")
    for lens in lenses:
        label = lens["labelZh"] if lang_zh else lens["label"]
        out.append(f"### {label}\n")
        for dim in [d for d in dimensions if d["lens"] == lens["id"]]:
            dlabel = dim["labelZh"] if lang_zh else dim["label"]
            out.append(f"- **{dlabel} · {dim['status']}** — {dim['summary']}")
            for ev in dim["evidence"][:3]:
                where = ev.get("file") or ev.get("moduleId") or ev.get("type", "evidence")
                out.append(f"  - `{where}` — {ev['description']}")
        out.append("")
    ver = version.get("version") or ("未留版" if lang_zh else "not retained")
    out.append(f"**{'审计版本' if lang_zh else 'Audit version'}:** {ver}\n")

    # long-term maintainability pulse
    prog = ledger.get("auditProgress") or {}
    aging = ledger.get("agingIssues") or []
    trends = ledger.get("locTrends") or []
    if prog.get("total"):
        out.append("## 长期维护脉搏\n" if lang_zh else "## Long-term maintainability pulse\n")
        if lang_zh:
            out.append(
                f"- **审查就绪度**：{prog.get('fresh', 0)}/{prog.get('total', 0)} 模块最新"
                f"（{prog.get('readyPct', 0)}%），待审 {prog.get('stale', 0) + prog.get('unaudited', 0)}，"
                f"测试网变动 {len(prog.get('testStale') or [])}，契约受波及 {len(prog.get('contractStale') or [])}"
            )
            out.append(
                f"- **跨版本老化与复发**：HIGH/MED 共 {ledger.get('agingTotal', 0)} 项，"
                f"存续 ≥2 版 {ledger.get('persistentAgingCount', 0)} 项，"
                f"复发 {ledger.get('reopenedCount', 0)} 项（基于 {ledger.get('historyCount', 0)} 个历史版本）"
            )
            near_mods = [t for t in trends if t.get("nearLimit") or t.get("overLimit")]
            if near_mods:
                near_str = "、".join(f"`{t['id']}` ({t['loc']:,}/{t['limit']:,}行)" for t in near_mods[:5])
                out.append(f"- **容量红线预警（≥4,800 行）**：{near_str}")
        else:
            out.append(
                f"- **Audit readiness:** {prog.get('fresh', 0)}/{prog.get('total', 0)} fresh"
                f" ({prog.get('readyPct', 0)}%), test-stale {len(prog.get('testStale') or [])},"
                f" contract-stale {len(prog.get('contractStale') or [])}"
            )
            out.append(
                f"- **Aging & regressions:** {ledger.get('agingTotal', 0)} HIGH/MED open,"
                f" {ledger.get('persistentAgingCount', 0)} persisting ≥2 versions,"
                f" {ledger.get('reopenedCount', 0)} reopened"
            )
        out.append("")

    # per-layer averages
    out.append("## 分层健康度\n" if lang_zh else "## Health by layer\n")
    out.append("| 分层 | 模块数 | 平均分 |" if lang_zh else "| Layer | Modules | Avg score |")
    out.append("|---|--:|--:|")
    for b in state.get("bands", []):
        if b.get("wire"):
            continue
        grp = [m for m in mods if m["band"] == b["id"]]
        if not grp:
            continue
        avg = round(sum(m["score"] for m in grp) / len(grp))
        out.append(f"| {b.get('t', b['id'])} | {len(grp)} | {avg} |")
    out.append("")

    # per-module LoC + score, grouped by band, sorted by loc desc
    if lang_zh:
        out.append("## 模块代码行数与评分明细\n")
        out.append("_注：各模块按声明路径统计源码行数；目录级模块若存在路径重叠不直接相加。_\n")
    else:
        out.append("## Per-module lines of code & score\n")
        out.append("_LoC is the representative file/folder per module; folder-level modules overlap "
                   "and are not additive._\n")
    for b in state.get("bands", []):
        if b.get("wire"):
            continue
        grp = sorted([m for m in mods if m["band"] == b["id"]],
                     key=lambda m: -(m.get("loc") or 0))
        if not grp:
            continue
        out.append(f"### {b.get('t', b['id'])}\n")
        out.append("| 模块 | 源码行数 | 评分 | 问题标签 |" if lang_zh else "| Module | LoC | Score | Tags |")
        out.append("|---|--:|:--|:--|")
        for m in grp:
            tags = ", ".join(t for t in (m.get("tags") or []) if t != "clean") or "—"
            loc = f"{m.get('loc',0):,}"
            out.append(f"| {m['label']} | {loc} | {m['score']} {m['grade']} | {tags} |")
        out.append("")

    # worst offenders
    out.append("## 重点关注模块\n" if lang_zh else "## Worst offenders\n")
    worst = sorted(mods, key=lambda m: m["score"])[:10]
    for m in worst:
        fnd = m.get("findings") or []
        top = next((f for f in fnd if f["sev"] == "HIGH"), fnd[0] if fnd else None)
        ev = f" — {top['loc']}: {top['text']}" if top else ""
        out.append(f"- **{m['label']} ({m['score']}/{m['grade']})**{ev}")
    out.append("")

    # all findings, by severity
    out.append("## 全部审计发现\n" if lang_zh else "## All findings\n")
    for sev in ("HIGH", "MED", "LOW"):
        rows = [(m, f) for m in mods for f in (m.get("findings") or []) if f["sev"] == sev]
        if not rows:
            continue
        out.append(f"### {sev} ({len(rows)})\n")
        for m, f in rows:
            fid = f" [{f['id']}]" if f.get("id") else ""
            out.append(f"- **{m['label']}**{fid} · `{f['loc']}` — {f['text']}")
        out.append("")

    # cross-cutting themes (legacy per-module Review coverage notes stripped for clarity)
    clean_themes, _ = split_report_themes(state.get("reportThemes", []))
    if clean_themes:
        out.append("## 跨模块共性主题\n" if lang_zh else "## Cross-cutting themes\n")
        for h, body in clean_themes:
            sep = "：" if lang_zh else ". "
            out.append(f"- **{h}**{sep}{body}" if lang_zh else f"- **{h}.** {body}")
        out.append("")

    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True)
    ap.add_argument("--template", default=Path(__file__).resolve().parents[1] / "assets" / "template.html")
    ap.add_argument("--out-html")
    ap.add_argument("--out-md", required=True)
    ap.add_argument("--standard", help="path to a custom standard.json (else project override → skill default)")
    args = ap.parse_args()

    state = json.load(open(args.state, encoding="utf-8"))
    template = open(args.template, encoding="utf-8").read()
    standard = load_standard(args.state, args.standard)

    if args.out_html:
        html = render_html(state, template, standard, state_path=args.state)
        Path(args.out_html).write_text(html, encoding="utf-8")
    open(args.out_md, "w", encoding="utf-8").write(render_md(state, state_path=args.state))
    n = len(state.get("modules", []))
    scored = sum(1 for m in state.get("modules", []) if m.get("score") is not None)
    print(f"rendered {n} modules ({scored} scored) -> " + " + ".join(filter(None, [args.out_html, args.out_md])))


if __name__ == "__main__":
    main()
