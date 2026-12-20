---
name: architecture-review-report-only
description: "生成并维护代码库模块架构图与质量评分（耦合/坏味道/依赖）。支持经授权逐根因修复中高风险、复评与留版。仅架构审查、里程碑或高风险边界核查触发。"
---

# 架构审查 Skill（Architecture Review）

围绕真实维护场景（改动成本、故障隔离与恢复能力）评估代码库，维护三项同源产物与不可变审计版本链：

1. **`.codemap/modules.json`**：唯一可变事实源（功能模块划分、路径、依赖、LoC、内容哈希、评分、坏味道与八维度结论）。
2. **`.codemap/codemap.html`**：总览、核心架构、推荐架构、重要问题、解决方案。页头可进入和返回专业模式。完整留版后从 `.codemap/audit-site.html` 切换各次报告。
3. **`.codemap/codemap.md`**：配套专业证据与汇总，默认中文，`meta.lang="en"` 输出英文。

**每次正式审查与复评必读** [四段报告生成协议](reference/READER.md)。先提交原审计，再运行 `reader.py`，按输出的内置目标和规划指引评估，按六项证据评估阶段匹配，核对全量拆卸关系、优先问题和所有未解决项的方案，按协议提交后渲染。默认保留架构，冲突即停。按推荐架构调整必须先按治理流程备份并验证恢复。复制和勾选均不授权修复。

HTML 与 MD 一律由 `render.py` 从 `modules.json` 重新生成，禁止手改。审查后核对中高风险的明确授权。按高风险优先逐根因冻结、修复、复评、验收并即时留版。详见 [授权治理流程](reference/WORKFLOW.md#授权范围内逐根因治理)。

## 触发边界

- **何时触发**：① 用户明确要求架构审查、模块图、耦合/质量评分或新鲜度核查；② 到达里程碑或发布前验收；③ 公共契约/核心、数据归属、持久化迁移、权限、引擎/框架大版本或构建发布链发生高风险边界变更，局部检查不足以安全覆盖。
- **何时不触发**：日常原型迭代、局部修错、小功能开发、纯讨论或无实际代码增量（走对应技术栈的构建、冒烟与受影响回归检查，并可用 0.1s 确定性 `scripts/guard.py` 做日常边界与容量防破窗，旧审计允许暂留过期直至下次触发）。

## 八条硬性约束

1. **证据支撑与审查身份**：每个计分模块须有独立代码证据；获准且可用时优先独立子代理（`independent`），否则如实标明 `single-reviewer`（同审查者顺序多轮不视为独立）。粗筛（`triage`）不打分，严禁跨模块抄分数。
2. **确定性脚本边界**：行数统计、哈希、契约校验、渲染与留版一律调用 `scripts/*.py`（跨端统一用 `python`，禁用本机无效别名 `python3`）。
3. **受控原子写入**：仅允许手改模块结构字段（`id/label/band/path/paths/deps/coupling/desc/excludes`）；审计结果与维度结论须经 `apply_audit.py`（支持 `--id` 单条或 `--batch-file` 批量原子提交），行数与哈希须在每次渲染/发布前经 `scan.py --write` 刷新。
4. **功能模块与规模上限**：按职责能力（而非单文件）划分模块，单模块源码 `4,000` 行提示、`4,800` 行日常护栏预警、`> 5,000` 行阻断留版并须按职责拆分（静态资源计入 `contentHash` 以触发过期，但不计入源码行数）。
5. **风险相称验收**：`fix` 仅在用户明确授权下执行；契约、状态归属、持久化、权限、发布恢复等高风险修复须独立验收，未完成前保持草稿（`pending`），严禁削弱测试换绿灯。每版须[实跑取证、复审并登记已发汇报](reference/REPAIR_PROOF.md)，方可领取下一项。整轮授权修复须通过 `repair_gate.py check` 才能结案。
6. **网站与游戏触发留版**：首次留版须为完整审查（禁止 `structure-only`），后续触发审查纳入累积漂移与受影响消费者并发布不可变 `versions/audit-vNNNN/`；无实质变化返回 `NO_DELTA`，`.codemap/**` 永不自我触发。
7. **专业评估不掩盖未知**：`architectureDimensions` 固定八项专业维度，`architectureLenses` 仅作四路汇总；`warning/risk` 必附当前证据，缺证据标 `unknown`（`score: null`），禁止按问题条数折算维度分。
8. **双层校验与 Schema v2 兼容**：`apply_audit.py` 与 `version.py publish/verify` 共用 `AuditContract`；支持结构化 `reviewMeta`、`finding.id` 跨版老化追踪、`testsHash` 与上游契约失效传导（旧 v1 历史链与无回执快照保持只读 100% 兼容）。交付前 `version.py verify` 须同时通过 `integrityValid` 与 `semanticValid`。

关键链路性能按[运行性能对照](reference/RUNTIME_PERFORMANCE.md)留证。逐项记录有证据的问题的[发生概率和防御决定](reference/OCCURRENCE.md)。报告只展示可核对的实测对照，保留负贡献、不可比项和缺测。

## 核心脚本速查（`SKILL_DIR` 为本技能目录）

```bash
# 0. 日常改码 0.1s 架构边界与 4800 行容量护栏（0 Token，可用于日常边界检查）
python SKILL_DIR/scripts/guard.py --root <proj> --if-present [--files <changed...>]

# 1. 检查保留版本漂移、缓存状态与跨版老化账本（--no-cache 可强制全读）
python SKILL_DIR/scripts/version.py status --root <proj>
python SKILL_DIR/scripts/scan.py --root <proj> --state <state> [--write] [--stamp-rev]

# 2. 低上下文定向筛选模块或问题（含 --include-indirect-stale 捕获测试/契约失效）
python SKILL_DIR/scripts/query.py --state <state> --needs-audit --include-indirect-stale --format ids
python SKILL_DIR/scripts/query.py --state <state> --max-grade C --format paths

# 3. 原子提交批量/单条审计结果（支持 reviewMeta 与稳定 finding.id），随后重渲染 HTML 与 MD
python SKILL_DIR/scripts/apply_audit.py --state <state> --batch-file <audits.json> [--rev <head>]
python SKILL_DIR/scripts/reader.py --state <state>
python SKILL_DIR/scripts/apply_audit.py --state <state> --batch-file <packet.json>
python SKILL_DIR/scripts/render.py --state <state> --template SKILL_DIR/assets/template.html --out-html <html> --out-md <md>

# 4. 发布不可变审计版本并执行完整性 + 语义双层校验
python SKILL_DIR/scripts/version.py publish --root <proj> --mode full|incremental|expanded_incremental --expected-baseline <ver|none>
python SKILL_DIR/scripts/version.py verify --root <proj>
```

## 按需加载参考（`reference/`）

- **审查与修复前必读**：[reference/MAINTAINABILITY.md](reference/MAINTAINABILITY.md)（维护场景选定、覆盖度声明、五要素问题证据与修复验收协议）。
- **打分细则与子代理模板**：[reference/STANDARDS.md](reference/STANDARDS.md) 与 `reference/standard.json`（评分档位、坏味道分类、八维度判据及标准子代理 Prompt；存在 `<proj>/.codemap/standard.json` 时优先采用项目标签集）。
- **六大子命令全流程规程**：[reference/WORKFLOW.md](reference/WORKFLOW.md)（`init / check / update / version / test / fix` 逐步规程、`query.py` 过滤器、能力降级与混合工程 `sourceSnapshotExcludes`）。
- **状态结构与版本规则**：[reference/DATA_MODEL.md](reference/DATA_MODEL.md)（字段归属与 LoC 核验）、[reference/VERSIONING.md](reference/VERSIONING.md)（网站/游戏专项检查、快照与回滚）。
- **跨文件调用图检索**：项目已建 CodeGraph 索引且需跨文件定位时读 [reference/CODEGRAPH.md](reference/CODEGRAPH.md)，候选边须核对作用域。
- **系统性架构降熵治理**：获准对代码库开展系统性规范化归一、解耦、删旧与防回归治理时，必读 [reference/ENTROPY_GOVERNANCE.md](reference/ENTROPY_GOVERNANCE.md)（七大工程属性、Deletion Test、单批闭环与游戏/网站隐性契约红线）。
