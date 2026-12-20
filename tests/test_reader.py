"""五栏视图必须保持全量证据、原评分和跨版隔离。"""
import copy
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from audit_contract import stable_json_hash
from reader import performance, project, report_performance, skills, source, validate
from render import render_html
from ledger import issue_records
from occurrence import project as occurrence
from test_scripts import Base, run
from test_runtime_performance import workload


def sample(counts=(1000, 400, 300, 12)):
    return dict(event="重复发奖", trigger="超时 → 重试 → 核对首次到账 → 再次到账",
                protections="隔离样本中的账本去重", source="模拟流水聚合，仅供测试",
                scope=dict(version="fixture-v1", window="隔离测试轮次",
                           population="模拟结算", unit="结算编号"),
                kind="sample", confidence="仅用于验证计算", limits="禁止外推到业务",
                collect="按结算编号重做同口径流水聚合", total=100000,
                paths=[dict(name="重试", source="模拟查询",
                            steps=[dict(condition=name, count=value) for name, value in
                                   zip(("首次超时", "超时后重试", "首次已到账", "重复到账"), counts)])],
                decision=dict(action="defend", essential=True, reason="已证实单次可能造成大额重复支付",
                              loss="模拟单次支付额", goal="同一结算只生效一次",
                              performance="增加一次索引检查", maintenance="维护唯一约束"))


class OccurrenceTests(unittest.TestCase):
    def test_conditional_counts_and_overlap(self):
        data = sample()
        result = occurrence(data)
        self.assertEqual(result["result"], "实测样本发生率 0.012%")
        self.assertTrue(any("400 / 1000 = 40%" in line for line in result["details"]))
        self.assertTrue(any("300 / 400 = 75%" in line for line in result["details"]))
        self.assertTrue(any("12 / 300 = 4%" in line for line in result["details"]))
        data["paths"].append(dict(name="恢复", source="模拟恢复查询",
                                  steps=[dict(condition="恢复后重复", count=7)]))
        self.assertIn("未知", occurrence(data)["result"])
        data["union"] = dict(method="intersection", count=4, source="模拟交集聚合")
        self.assertEqual(occurrence(data)["result"], "实测样本发生率 0.015%")
        data["union"] = dict(method="deduplicated", count=15, key="结算编号", source="模拟去重聚合")
        self.assertEqual(occurrence(data)["result"], "实测样本发生率 0.015%")
        data["union"]["count"] = 20
        self.assertIn("未知", occurrence(data)["result"])

    def test_zero_missing_and_contradictory_data(self):
        self.assertEqual(occurrence(sample((1000, 400, 300, 0)))["result"], "实测样本发生率 0%")
        partial = occurrence(sample((1000, None, 300, 12)))
        self.assertIn("0.012%", partial["result"])
        self.assertTrue(any("最小取证" in line for line in partial["details"]))
        empty = sample((0, 0, 0, 0))
        empty["total"] = 0
        wrong_scope = sample()
        wrong_scope["paths"][0]["scope"] = dict(wrong_scope["scope"], version="other")
        for data in (empty, wrong_scope, sample((1000, 400, 401, 12)),
                     sample((1000, 400, 300, None)), sample((1000, 400, 300, -1))):
            self.assertIn("未知", occurrence(data)["result"])

    def test_theory_and_rate_labels_and_necessary_protection(self):
        data = sample()
        result = occurrence(data)
        self.assertEqual(result["action"], "defend")
        self.assertIn("保留并复验必要保护", result["verdict"])
        data["decision"]["action"] = "no-defense"
        with self.assertRaises(ValueError):
            occurrence(data)
        data.update(kind="theory", assumptions="四种等可能结果", derivation="四种中恰一种失败",
                    favorable=1, possible=4)
        data["decision"]["action"] = "retain"
        self.assertEqual(occurrence(data)["result"], "理论概率 25%")
        self.assertEqual(occurrence(data)["action"], "retain")
        data["kind"] = "test"
        self.assertEqual(occurrence(data)["result"], "测试复现率 0.012%")


class ReaderTests(Base):
    def packet(self):
        mods = [{"id": k, "label": k, "band": "core", "deps": ["b"] if k == "a" else [],
                 "contentHash": k, "paths": [k + ".py"]} for k in "abc"]
        state = {"modules": mods, "bands": [{"id": "core"}]}
        marks = {k: dict(status="unknown", peers=[], reason="未核实", evidence="未见测试",
                         test="移除再恢复", impact="待验证") for k in "abc"}
        marks["a"].update(status="joint", peers=["c"], evidence="a.py:1", reason="共用状态")
        return state, dict(source=source(state), skills=stable_json_hash(skills()),
                           summary="输入", goal="输出", flows=[], plans={}, detach=marks)

    def test_atomic_coverage_even_for_unscored_modules(self):
        state, packet = self.packet()
        self.save(state)
        before = Path(self.state).read_bytes()
        for peers in [["a"], ["c", "c"], ["x"], []]:
            bad = copy.deepcopy(packet)
            bad["detach"]["a"]["peers"] = peers
            result = run("apply_audit.py", "--state", self.state, "--batch-json",
                         json.dumps({"modules": {}, "reader": bad}))
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(before, Path(self.state).read_bytes())
        with self.assertRaises(ValueError):
            validate(state, packet, writing=True)
        packet["fit"] = dict(basis="unknown", extent="待验证", action="核实入口", cost="待评估",
                             confidence="缺部署证据", reason="证据不足", acceptance="复核入口",
                             choices=[], signals={k: dict(value="unknown", evidence="尚未核实")
                             for k in "simple domains replace extend scale ops".split()})
        validate(state, packet, writing=True)
        state["reader"] = packet
        view = project(state, None)
        self.assertEqual(len(view["marks"]), 3)
        self.assertEqual(view["marks"]["a"]["association"], "c")
        self.assertEqual(view["marks"]["b"]["association"], "待验证")
        del packet["detach"]["b"]
        with self.assertRaises(ValueError):
            validate(state, packet)

    def test_priority_is_independent_of_full_scope_and_module_score(self):
        state, packet = self.packet()
        m = state["modules"][0]
        m.update(auditedHash="a", score=51, grade="D", findings=[
            dict(sev=s, id=str(i), loc="a.py:2", text=str(i))
            for i, s in enumerate(["MED", "LOW", "HIGH", "MED", "LOW"])])
        state["architectureDimensions"] = [dict(id="contract", status="warning",
            evidence=["a.py:4"], summary="契约待核", relatedModules=["a"])]
        packet["source"] = source(state)
        for i, key in enumerate(issue_records(state)):
            packet["plans"][key] = dict(feature=str(i), problem="触发", impact="后果", proof="a.py:2",
                relevance=3 if i in (0, 3) else 1, harm=2, cost=1 if i==3 else 2,
                scene="起点", target="终点", tradeoff="额外读取", scope="a", rollback="撤销读取",
                stages=[dict(action=k, before="丢失", after="恢复", effect="完整") for k in ["读", "重试"]],
                steps=["读取"], checks=["数据完整"])
        state["reader"] = packet
        issues = project(state, None)["issues"]
        self.assertEqual(len(issues), 6)
        self.assertEqual(len([r for r in issues if r["severity"] != "LOW"]), 4)
        self.assertEqual([r["name"] for r in issues[:2]], ["3", "0"])
        m["contentHash"] = "changed"
        updated = project(state, None)
        self.assertTrue(all(r["gap"] for r in updated["issues"]))
        self.assertEqual(updated["marks"]["a"]["association"], "待验证")
        self.assertEqual(updated["freshness"]["a"], "已过期")

    def test_rendered_overview_equal_width_flow_and_top3_multi_select(self):
        state, packet = self.packet()
        state["meta"] = {"project": "Demo3D"}
        m = state["modules"][0]
        m.update(auditedHash="a", score=58, grade="D", findings=[
            dict(sev=s, id=f"F{i}", loc=f"a.py:{i+1}", text=f"问题{i}")
            for i, s in enumerate(["HIGH", "HIGH", "MED", "MED", "LOW", "HIGH"])
        ], reviewMeta={"notes": "待取证：猜测预览会串行阻塞。排除：低概率低损失的图标额外兜底。"})
        packet["flows"] = [
            dict(name="流程一", note="主线一", evidence="a.py:1", nodes=[
                dict(name="入口", role="启动", modules=["a"]),
                dict(action="进入", name="分支A", role="处理A", modules=["b"]),
                dict(action="输出", name="终点A", role="落盘A", modules=["c"]),
            ]),
            dict(name="流程二", note="主线二", evidence="a.py:2", nodes=[
                dict(name="入口", role="启动", modules=["a"]),
                dict(action="进入", name="分支B", role="处理B", modules=["c"]),
            ]),
        ]
        packet["fit"] = dict(
            basis="inspected", current="模块化单体", extent="局部调整",
            action="隔离核心接口", cost="增加接口层", confidence="已核对入口",
            reason="降低耦合", acceptance="回归全绿", choices=["modules", "ports"],
            evidence=dict(entry="a.py:1", calls="b.py:1", data="c.py:1", deployment="单包"),
            signals={k: dict(value="yes" if k in ("domains", "replace") else "no", evidence="已核实")
                     for k in "simple domains replace extend scale ops".split()},
            flow=0,
            nodes=[
                dict(name="入口", role="启动", change="保留"),
                dict(action="经接口", edge="变化", name="分支A", role="处理A", change="变化"),
            ],
        )
        packet["source"] = source(state)
        for i, key in enumerate(issue_records(state)):
            packet["plans"][key] = dict(
                feature=f"问题项{i}", problem=f"触发{i}", impact=f"后果{i}", proof=f"a.py:{i+1}",
                relevance=3 if i < 3 else 1, harm=3 - min(i, 2), cost=1,
                scene="起点", target=f"目标{i}", tradeoff="可控代价", scope="a", rollback="回退",
                stages=[dict(action="步骤1", before="旧态", after="新态", effect="消除异常"),
                        dict(action="步骤2", before="失败", after="恢复", effect="保持稳定")],
                steps=[f"修复步骤{i}"], checks=[f"验收{i}"], keep="same",
                occurrence=sample(),
            )
        perf, data_guard, *_ = packet["plans"].values()
        perf.update(feature="批量预览重复读", proof="a.py:1，100 项基线 400 次读；待同条件复测",
                    target="复用批次内结果", checks=["100 项同条件复测并核对输出"])
        data_guard.update(feature="高损写入保护", proof="a.py:2，中断写入后重试可能覆盖原数据",
                          checks=["模拟写入异常后重试，保留原数据"])
        retained_key = list(packet["plans"])[-1]
        retained = sample((1000, 400, 300, 0))
        retained["decision"].update(action="retain", reason="模拟去重约束已覆盖重复入账")
        packet["plans"][retained_key] = dict(occurrence=retained, feature="已覆盖的重复入账")
        packet["performance"] = workload(issue=next(iter(packet["plans"])))
        self.save(state)
        batch = Path(self.d) / "reader-batch.json"
        batch.write_text(json.dumps({"modules": {}, "reader": packet}), encoding="utf-8")
        inputs = run("reader.py", "--state", self.state)
        self.assertEqual(inputs.returncode, 0, inputs.stderr)
        self.assertEqual(json.loads(inputs.stdout.splitlines()[-1])["source"], packet["source"])
        bad = copy.deepcopy(packet)
        del next(iter(bad["plans"].values()))["occurrence"]
        before = Path(self.state).read_bytes()
        rejected = run("apply_audit.py", "--state", self.state, "--batch-json",
                       json.dumps({"modules": {}, "reader": bad}))
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn(".occurrence", rejected.stderr)
        self.assertEqual(before, Path(self.state).read_bytes())
        bad["plans"] = packet["plans"]
        bad["performance"]["rows"][1]["beforeSpans"][0][0][0] = 2999
        rejected = run("apply_audit.py", "--state", self.state, "--batch-json",
                       json.dumps({"modules": {}, "reader": bad}))
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("关键路径区间重叠", rejected.stderr)
        self.assertEqual(before, Path(self.state).read_bytes())
        applied = run("apply_audit.py", "--state", self.state, "--batch-file", str(batch))
        self.assertEqual(applied.returncode, 0, applied.stderr)
        repair = run("repair_gate.py", "plan", "--state", self.state, "--authorize", retained_key)
        self.assertEqual(repair.returncode, 0, repair.stdout + repair.stderr)
        queue = json.loads(repair.stdout)
        self.assertIn(retained_key, queue["risks"])
        self.assertNotIn(retained_key, queue["eligible"])
        out_html = Path(self.d) / "codemap.html"
        out_md = Path(self.d) / "codemap.md"
        res = run("render.py", "--state", self.state, "--out-html", str(out_html), "--out-md", str(out_md))
        self.assertEqual(res.returncode, 0, res.stderr)
        html = out_html.read_text("utf-8")
        self.assertIn("0.012%", out_md.read_text("utf-8"))
        self.assertIn("保留现有保护", out_md.read_text("utf-8"))
        runtime = project(json.loads(Path(self.state).read_text("utf-8-sig")), Path(self.state))["performance"]
        self.assertEqual(runtime["reductionPct"], 20)
        self.assertTrue(runtime["lines"][0].startswith("合成演示"))
        for line in runtime["lines"]:
            self.assertNotIn("- " + line, out_md.read_text("utf-8"))
            self.assertNotIn(line, html)

        saved = json.loads(Path(self.state).read_text("utf-8-sig"))
        measured = copy.deepcopy(packet["performance"])
        measured["mode"] = "measured"
        projected = report_performance(performance({"performance": measured}), None)
        self.assertIsNone(projected["after"])
        self.assertIsNone(projected["reductionPct"])
        self.assertNotIn(measured["after"]["revision"], "\n".join(projected["lines"]))
        self.assertEqual(projected["before"]["mean"], runtime["before"]["mean"])

        saved["auditVersion"] = dict(version="audit-v0002", baseline="audit-v0001")
        template = Path(__file__).resolve().parents[1] / "assets" / "template.html"
        html = render_html(saved, template.read_text("utf-8"), state_path=Path(self.state),
                           demo_performance=packet["performance"])
        for line in runtime["lines"]:
            self.assertIn(line, html)
        # 1. 核心流程图等宽补偿与防溢出样式契约
        self.assertIn("calc(var(--depth) * var(--aw))", html)
        self.assertIn("min-width:116px", html)
        self.assertIn("overflow-x:auto", html)
        # 2. 自选方案（前 3 项多选）与一键方案入口契约
        self.assertIn('id="singlePick">自选方案<', html)
        self.assertIn('aria-label="自选一个或多个问题方案"', html)
        node = shutil.which("node")
        if not node:
            return
        # 3. 在 Node 轻量 DOM 沙盒中实跑 overview.js 校验 1 项/多项/0 项/一键方案行为
        data_m = re.search(r"const DATA = (JSON\.parse\(.+?\));\r?\n", html)
        self.assertIsNotNone(data_m, "embedded DATA payload not found")
        overview_js = (Path(__file__).resolve().parents[1] / "assets" / "overview.js").read_text("utf-8")
        harness = Path(self.d) / "verify_overview.mjs"
        harness.write_text(
            "const DATA = " + data_m.group(1) + ";\n"
            + """
class El {
  constructor(tag, id=""){
    this.tag=tag; this.id=id; this.className=""; this.textContent=""; this.value="";
    this.hidden=false; this.disabled=false; this.open=false; this.checked=false; this.type="";
    this.children=[]; this.attrs={}; this.dataset={}; this.props={};
    this.style={ setProperty:(k,v)=>{ this.props[k]=String(v); }, width:"" };
    this.classList={ toggle:()=>{} };
  }
  get firstChild(){ return this.children[0]||null; }
  setAttribute(k,v){ this.attrs[k]=String(v); }
  getAttribute(k){ return this.attrs[k]; }
  append(...items){
    for(const it of items){
      if(it instanceof El) this.children.push(it);
      else if(it!=null) this.textContent += String(it);
    }
  }
  replaceChildren(...items){ this.children=[]; this.append(...items); }
  querySelector(sel){
    if(sel.startsWith(".")){
      const cls=sel.slice(1);
      for(const c of this.children){
        if(c.className.split(" ").includes(cls)) return c;
        const found=c.querySelector(sel);
        if(found) return found;
      }
      return null;
    }
    for(const c of this.children){
      if(c.tag===sel) return c;
      const found=c.querySelector(sel);
      if(found) return found;
    }
    return null;
  }
  querySelectorAll(sel){
    const out=[];
    const walk=n=>{
      for(const c of n.children){
        if(c.tag===sel || (sel.startsWith(".")&&c.className.split(" ").includes(sel.slice(1)))) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }
  click(){ if(this.onclick) this.onclick({preventDefault(){}}); }
  focus(){}
  select(){}
  getBoundingClientRect(){ return {top:0,bottom:10}; }
  scrollIntoView(){}
}
const __h_ids = new Map();
function __h_reg(tag, id){ const e=new El(tag, id); __h_ids.set(id, e); return e; }
for(const id of [
  "title","currentType","fitTitle","facts","fitAction","future","whyFit","simulation",
  "runtimePerformance","runtimeMetrics","planPerformance","runtimeValue","runtimeTimes","runtimeSource",
  "runtimeEvidence","runtimeHighlights","overviewMetrics","fitCompare",
  "focusLabel","focusTitle","focusReason","focusAction",
  "simTitle","simButtons","simBefore","simAfter","summary","overview","professional",
  "readerStyle","expertStyle","professionalButton","returnSimple","panel","pt","grades",
  "map","help","close","delta","changeList","previous","deltaTitle","deltaSub","problems",
  "guard","undo","keep","adopt","advance","reset","intro","planTitle","phase","stepCount",
  "scene","cost","scope","rollback","steps","progress","criteria","batchIntro","batchTitle",
  "modeNote","batchList","sequence","safe","blocked","copyStatus","copyText","bulk",
  "singlePick","batchPick","plans","batchDetails","planBody","decision","priority","long",
  "full","longCount","fullCount","readMore","copyOne","takeaway","position",
  "stepNav","step1Label","stepBadgeChanges","stepBadgeFit","stepChanges","stepArch","fitView",
  "changeHero","changePrimaryList","changeReverify","archScopeNote","archCollapsedHint",
  "fitShiftBanner","issueRiskStrip","problemList","stepPrev","stepNext","stepProgress","backToArch"
]) __h_reg("div", id);
const __h_tabs=__h_reg("nav","tabs"); __h_tabs.append(new El("div"));
for(const side of ["before","after"]){
  const f=__h_reg("div", side);
  const mini=new El("span"); mini.className="mini";
  const cap=new El("div"); cap.className="caption";
  f.append(mini, new El("output"), cap);
}
let __h_copiedText="";
globalThis.window = { scrollTo(){}, scrollBy(){}, innerHeight:800, postMessage(){} };
globalThis.parent = globalThis.window;
globalThis.innerHeight = 800;
Object.defineProperty(globalThis, "navigator", { value: { clipboard: { writeText: async t => { __h_copiedText = t; } } }, configurable: true });
globalThis.document = {
  documentElement: { lang: "" },
  title: "",
  getElementById: id => __h_ids.get(id),
  createElement: tag => new El(tag),
  querySelectorAll: () => [],
  execCommand: () => false,
};
""" + overview_js + """
function __h_assert(cond, msg){ if(!cond) throw new Error(msg); }
// 5步单焦与默认缩略契约：首屏仅显示 stepChanges，核心架构默认收起 panel，点击下一步逐屏推进
__h_assert(!__h_ids.get("stepChanges").hidden && __h_ids.get("stepArch").hidden && __h_ids.get("fitView").hidden && __h_ids.get("problems").hidden && __h_ids.get("decision").hidden, "initial view should only show stepChanges");
__h_assert(__h_ids.get("panel").hidden, "core arch module panel should default collapsed");
__h_ids.get("stepNext").click();
__h_assert(__h_ids.get("stepChanges").hidden && !__h_ids.get("stepArch").hidden, "stepNext #1 should show stepArch");
__h_ids.get("stepNext").click();
__h_assert(!__h_ids.get("fitView").hidden && __h_ids.get("stepArch").hidden, "stepNext #2 should show fitView");
__h_ids.get("stepNext").click();
__h_assert(!__h_ids.get("problems").hidden && __h_ids.get("fitView").hidden, "stepNext #3 should show problems");
__h_assert(__h_ids.get("problemList").querySelectorAll("summary").some(
  item => item.textContent.includes("已覆盖的重复入账")), "retained protection must stay inspectable");
__h_ids.get("stepNext").click();
__h_assert(!__h_ids.get("decision").hidden && __h_ids.get("problems").hidden, "stepNext #4 should show decision");
// 流程图分支 depth 标记存在（供 calc(var(--depth) * var(--aw)) 等宽补偿）
const __h_depthBoxes = __h_ids.get("map").querySelectorAll(".children").filter(c => Number(c.props["--depth"]) >= 1);
__h_assert(__h_depthBoxes.length >= 1, "expected flow children --depth to be set");
// 初始处于一键方案（长期模式 4 项：2 HIGH + 2 MED）
__h_ids.get("long").click();
__h_assert(__h_ids.get("longCount").textContent.includes("4 项"), "long mode should include 4 HIGH/MED issues");
await __h_ids.get("copyOne").click();
__h_assert(__h_copiedText.includes("高损写入保护") && !__h_copiedText.includes("图标额外兜底"), "long repair scope must preserve only evidenced actionable issues");
__h_ids.get("full").click();
__h_assert(__h_ids.get("fullCount").textContent.includes("5 项"), "full mode should include all 5 issues");
await __h_ids.get("copyOne").click();
__h_assert(__h_copiedText.includes("基线 400 次读") && __h_copiedText.includes("待同条件复测"), "copy must preserve measured baseline and pending retest");
__h_assert(__h_copiedText.includes("高损写入保护") && __h_copiedText.includes("模拟写入异常后重试"), "copy must preserve necessary protection and failure checks");
__h_assert(__h_copiedText.includes("0.012%") && __h_copiedText.includes("400 / 1000 = 40%"), "copy must preserve calculated evidence");
__h_assert(__h_ids.get("runtimeValue").textContent.includes("20.00%"), "runtime comparison must appear in overview");
__h_assert(__h_copiedText.includes("-2.50 个百分点") && __h_copiedText.includes("未解释差额"), "copy must show contribution and retest scope");
__h_assert(__h_ids.get("runtimeSource").textContent.startsWith("合成演示") &&
  __h_copiedText.includes("合成演示 · 指定工作负载") && !__h_copiedText.includes("重复实测"), "simulation provenance must remain explicit");
__h_assert(!__h_copiedText.includes("已覆盖的重复入账"), "retained protection must not be dispatched");
__h_assert(!__h_copiedText.includes("猜测预览会串行阻塞") && !__h_copiedText.includes("图标额外兜底"), "review notes must stay outside the perfect repair scope");
// 切到自选方案：仅展示前 3 个重点问题
__h_ids.get("singlePick").click();
const __h_planBtns = __h_ids.get("plans").children;
__h_assert(__h_planBtns.length === 3, "custom mode should show at most 3 top issues, got " + __h_planBtns.length);
__h_assert(__h_ids.get("readMore").textContent.includes("展开方案详情"), "1 selected should use detail view");
__h_assert(__h_ids.get("copyOne").textContent.includes("1 项") && !__h_ids.get("copyOne").disabled, "1 selected should allow copy");
// 勾选第 2 项 -> 2 项组合清单
__h_planBtns[1].click();
__h_assert(__h_ids.get("readMore").textContent.includes("2 项"), "2 selected should switch to batch list label");
__h_assert(__h_ids.get("copyOne").textContent.includes("2 项"), "2 selected should show 2 items on copy");
__h_ids.get("readMore").click();
__h_assert(!__h_ids.get("batchDetails").hidden && __h_ids.get("batchList").children.length === 2, "batchDetails should list 2 items");
await __h_ids.get("copyOne").click();
__h_assert(__h_copiedText.includes("自选方案 · 共 2 项") && __h_copiedText.includes("批量预览重复读") && __h_copiedText.includes("高损写入保护") && !__h_copiedText.includes("问题项2"), "copied text should include exactly selected 2 items");
// 全部取消勾选 -> 0 项禁用复制与展开
__h_planBtns[0].click();
__h_planBtns[1].click();
__h_assert(__h_ids.get("copyOne").disabled && __h_ids.get("readMore").disabled, "0 selected should disable copy & readMore");
__h_assert(__h_ids.get("priority").textContent.includes("至少勾选 1 个"), "0 selected should prompt user");
console.log("OVERVIEW_INTERACTION_OK");
""",
            encoding="utf-8",
        )
        proc = subprocess.run([node, str(harness)], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("OVERVIEW_INTERACTION_OK", proc.stdout)

        # 复评用新样本替换前次记录，历史输入仍可从正常入口核对。
        inputs = run("reader.py", "--state", self.state)
        self.assertEqual(inputs.returncode, 0, inputs.stderr)
        self.assertEqual(json.loads(inputs.stdout.splitlines()[-1])["previousPerformance"],
                         packet["performance"])
        packet["performance"] = workload(100, issue=next(iter(packet["plans"])))
        batch.write_text(json.dumps({"modules": {}, "reader": packet}), encoding="utf-8")
        applied = run("apply_audit.py", "--state", self.state, "--batch-file", str(batch))
        self.assertEqual(applied.returncode, 0, applied.stderr)
        res = run("render.py", "--state", self.state, "--out-html", str(out_html), "--out-md", str(out_md))
        self.assertEqual(res.returncode, 0, res.stderr)
        regression = project(self.load(), Path(self.state))["performance"]
        self.assertEqual(regression["status"], "耗时增加")
        self.assertEqual(self.load()["modules"][0]["score"], 58)
        self.assertNotIn(regression["lines"][0], out_md.read_text("utf-8"))
        self.assertNotIn(regression["lines"][0], out_html.read_text("utf-8"))
