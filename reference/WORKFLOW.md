# 命令操作规程与工程细则（Workflow Reference）

本文件承接 `architecture-review` 六大命令（`init`、`check`、`update`、`version`、`test`、`fix`）的完整步骤、`query.py` 检索参数、平台降级策略与混合工程快照规范。执行前须同时遵守 `SKILL.md` 硬约束与 [MAINTAINABILITY.md](MAINTAINABILITY.md)、[STANDARDS.md](STANDARDS.md)。

## 1. 默认目录与语言约定

所有状态与版本默认保存在 `<project>/.codemap/`（不写入 `.claude/`）：

- `config.json`：项目偏好（默认 `lang="zh"`、输出目录 `.codemap`、标题与副标题）。若用户希望将报告纳入文档目录展示，可指向 `docs/` 并同步设置 `meta.htmlPath` / `meta.mdPath`（两份投影须位于同一目录以保证互链有效）。
- `modules.json`：唯一可变事实源。
- `standard.json`：可选项目级自定义标签/标准覆盖；存在时 `render.py`、`scan.py`、`apply_audit.py`、`version.py` 均优先读取它。
- `codemap.html` + `codemap.md`：由 `render.py` 生成的投影文件。
- `.scan-cache.json` / `.snapshot-cache.json`：`scan.py` 与 `version.py status` 按 `size + mtimeNs` 建立的本地加速缓存（自动排除于审计与源码快照之外；`--no-cache` 可强制全读）。
- `versions/audit-vNNNN/` + `versions/index.json`：哈希链绑定的不可变审计版本快照，严禁手工编辑或覆盖已发布版本；`version.py` 默认排除 `.task-trash/` 与 `*.bak` / `*.bak-*` 等本机过程备份。

默认 `config.json` 示例：

```json
{
  "lang": "zh",
  "project": "项目名称",
  "subtitle": "一句话定位说明",
  "outputDir": ".codemap",
  "htmlFile": "codemap.html",
  "mdFile": "codemap.md"
}
```

> 模块 `id` 与 `label` 保持代码工程原名不翻译；`desc`、`reportThemes`、问题证据与维度摘要按 `meta.lang`（默认中文）撰写。

## 2. 低上下文定向检索（`query.py`）

`modules.json` 在中大型项目中体积较大，选定审查或修复目标时一律通过 `query.py` 提取所需子集：

```bash
# 提取 C 级及以下模块 ID（驱动审查或修复循环）
python SKILL_DIR/scripts/query.py --state <state> --max-grade C --format ids
# 查看携带特定坏味道标签的模块简表
python SKILL_DIR/scripts/query.py --state <state> --tag dual-format
# 仅提取 D/F 模块的源码 glob 列表（只读相关源码）
python SKILL_DIR/scripts/query.py --state <state> --max-grade D --format paths
# 导出某一标签的具体 findings 文本
python SKILL_DIR/scripts/query.py --state <state> --tag glue --format findings
# 列出待审查（stale + unaudited）模块 ID
python SKILL_DIR/scripts/query.py --state <state> --needs-audit --format ids
```

支持过滤器（AND 组合）：`--max-grade {A..F}`、`--min-score/--max-score`、`--tag T`（可重复，默认 ANY，`--match-all` 为全部满足）、`--sev HIGH|MED|LOW`、`--finding-id ID`、`--band`、`--coupling low|med|high|core`、`--needs-audit`、`--test-stale`、`--contract-stale`、`--include-indirect-stale`。输出格式 `--format`：`ids | paths | findings | table | json | count`。

### 日常架构边界护栏（`guard.py`）

日常修改后可用以下命令检查容量和依赖边界：

```bash
python SKILL_DIR/scripts/guard.py --root <proj> --if-present --files <changed_file1> <changed_file2>
```

- 静态解析 Python / JS·TS·MJS / GDScript·TSCN 真实导入边，拦截违反 `meta.boundaryRules` 或未在 `deps` 声明的逆向跨层引用（`LAYER_VIOLATION`）、超过 `5,000` 行硬红线，并对 `≥ 4,800` 行模块提前发出容量预警（`--strict-deps` 可将未声明顺向跨模块引用也设为阻断）。

## 3. 平台能力映射与 Token 效率

| 能力需求 | 支持子代理的宿主（Codex / Antigravity / Claude Code） | 无子代理或未获委托授权时的回退 |
| --- | --- | --- |
| **逐模块独立审查/修复** | 并行启动只读子代理（每模块或小模块组返回审计 JSON + 独立覆盖笔记） | 主线程逐模块审查并如实标注 `single-reviewer`；高风险修复保持 `pending` 待独立验收 |
| **批量原子落盘** | 主线程汇总所有子代理审计 JSON 与维度结论，1 次调用 `apply_audit.py --batch-file` 原子校验写入（避免多代理并发写撞 `.audit-state.lock`） | 单模块也可调用 `apply_audit.py --id <id> --json-file <file>` |
| **首次偏好确认** | 按需询问输出位置与标题，或直接采用默认（`lang="zh"`、`.codemap/`、仓库目录名）并告知修改方式 | 直接采用默认并在交付说明提示 `.codemap/config.json` |

**Token 控制杠杆**（按收益排序）：
1. **保证模型能力**：遵循用户当前模型设置；JSON 结构校验无法识别看似合理但判断错误的架构诊断。
2. **按维护场景定向读码**：先搜索定位，再追踪公共接口、状态写入者、调用者、失败路径与现有测试；按[标准](STANDARDS.md#关键链路性能与防护判定)检查真实关键链路及防护价值。仅搜关键字标记只能做不打分的 `triage`。
3. **小模块合理摊销**：获准时相近低风险小模块可共享读取上下文，但必须各自保留独立的覆盖记录、理由与 findings。
4. **增量包含结论依赖**：即使源码 `contentHash` 未变，只要上游契约、测试、配置、标准或维护场景改变，仍须重检受影响消费者与维度。
5. **超大仓探索性首轮（仅限非留版探索）**：首次摸底超大陌生仓库可先跑 `structure-only`（仅拆模块 + `scan.py --write` + `render.py`，暂不打分），后续用 `update` 分批补齐；**网站/游戏的正式留版首审严禁使用此捷径**。

---

## 4. 命令全流程细则

### Command: `init`（首次建立架构图与审计，别名 `generate`）

用于项目尚无 `.codemap/modules.json` 时：

1. **写入偏好配置**：读取已有 `.codemap/config.json`，不存在则按用户指定或默认值（`lang: "zh"`，`outputDir: ".codemap"`）创建，并同步到 `meta`（`project, lang, subtitle, htmlPath, mdPath, spineDesc`）。
2. **拆解功能模块与分层**：按业务能力（store、handler 组、领域目录、插件等）而非单个文件建立模块，按数据流顺序组织 `bands`（如 UI → 状态 → 传输 → `│wire│` → 应用编排 → 领域核心 → 持久化）与关键路径 `spine`。为每个模块填写 `id, label, band, path, paths (globs), coupling (low/med/high/core), deps, desc` 写入 `modules.json`（暂不填分数）。
3. **扫描源码行数与哈希**：运行 `python SKILL_DIR/scripts/scan.py --root <proj> --state <state> --write`。检查 `module_size.warnings`（`4,000–5,000` 行）与 `module_size.violations`（`> 5,000` 行，须按职责继续拆分并复跑扫描）；若行数异常偏高，先按 [DATA_MODEL.md 的 LoC verification](DATA_MODEL.md#loc-verification) 排查。
4. **逐模块证据审查与原子写回**：对 `needs_audit` 中的模块按 [STANDARDS.md](STANDARDS.md) 审计提示词与 [MAINTAINABILITY.md](MAINTAINABILITY.md) 覆盖度协议执行审查。在 `reviewMeta` 记录覆盖度、审查模式、评分依据与结论依赖，通过批量文件一次性原子提交模块评分、主题与八维度/四透镜结论：
   ```bash
   python SKILL_DIR/scripts/apply_audit.py --state <state> --batch-file <batch.json> [--rev <git_rev>]
   ```
   （其中 `<batch.json>` 可包含 `{"modules": {"mod_id": {...}}, "reportThemes": [...], "architectureDimensions": [...], "architectureLenses": [...]}`；单模块更新仍可用 `--id <id> --json-file <f>`。）
5. **生成四段报告**：按 [READER.md](READER.md) 读取目标与规划、核对所有模块拆卸判断及全量未解决项方案，提交后渲染并记录基线。
   ```bash
   python SKILL_DIR/scripts/render.py --state <state> --template SKILL_DIR/assets/template.html --out-html <htmlPath> --out-md <mdPath>
   python SKILL_DIR/scripts/scan.py --root <proj> --state <state> --stamp-rev
   ```
6. **发布首个留存版本（网站/游戏触发审查必做）**：
   ```bash
   python SKILL_DIR/scripts/version.py publish --root <proj> --mode full --expected-baseline none --trigger <reason>
   python SKILL_DIR/scripts/version.py verify --root <proj>
   ```
   交付版本网站入口、首次基线与首要风险，专业明细按需查阅。

### Command: `check`（只读检查架构图新鲜度）

当用户询问“架构图还是最新的吗 / 哪些模块变了”时执行，**严禁改写任何文件**：

1. 网站/游戏先跑 `python SKILL_DIR/scripts/version.py status --root <proj>`，查看最新保留版本、源码增删改（含非 Git 外部修改）、受影响消费者与未映射变更文件。
2. 运行 `python SKILL_DIR/scripts/scan.py --root <proj> --state <state>`（不加 `--write`）。
3. 区分汇报：`up_to_date`、`stale`（源码或资源哈希变化）、`unaudited`（未评分模块）、`empty`（路径已无匹配文件），以及 `test_stale`、`contract_stale` 与独立的 `module_size.warnings`、`module_size.violations`、`loc_mismatches` 与 `git` 提交摘要。
4. 快速核查顶层目录与新增大文件是否有尚未纳入 `modules.json` 的新功能模块，并询问是否需要执行 `update`。

### Command: `update`（增量刷新与继任版本发布）

用于代码演进后或 `check` 发现漂移时：

1. **先对齐模块结构**：若有新增/删除/重命名能力模块，先在 `modules.json` 增删模块或修正 `paths`/`deps`（移除 `empty` 失效模块）。
2. **刷新扫描与确定扩展范围**：运行 `python SKILL_DIR/scripts/scan.py --root <proj> --state <state> --write` 与 `version.py status --root <proj>`。以 `extended_needs_audit`（含测试和上游契约失效）为复审起点，按公共契约、状态归属、配置与标准变化补充受影响模块；同时逐一核查 `unmappedChangedFiles`。
3. **重审受影响模块与维度**：对扩展范围内的模块重新取证审查（未受影响的新鲜模块保留原缓存评分）；仅重检受本次增量波及的 `architectureDimensions`，未变维度设置 `inheritedFrom` 继承上一版结论，更新 `architectureLenses` 与实质变化的 `reportThemes`，经 `apply_audit.py --batch-file` 原子写回。
4. **重渲染与更新 Git 基线**：再次确认 `scan.py --write` 无 `loc_mismatches`，按 [READER.md](READER.md) 更新报告、复核基线及变动依据。涉及架构调整或性能修复时，用[原工作负载复测](RUNTIME_PERFORMANCE.md)并原子提交本次结论，再运行 `render.py` 与 `scan.py --stamp-rev`。
5. **发布增量版本并校验**：
   ```bash
   python SKILL_DIR/scripts/version.py publish --root <proj> --mode incremental --expected-baseline <latest>
   python SKILL_DIR/scripts/version.py verify --root <proj>
   ```
   （广泛公共契约变更用 `--mode expanded_incremental`；若返回 `NO_DELTA` 如实报告，不制造空版本。）

### 审查工具性能复核

修改审查工具时，在隔离项目样本拆开计时。按受影响入口分别观察状态载入与校验、文件枚举及内容分析、Git 差异、缓存读写、快照或留版验证。以代表性规模跑冷缓存、热缓存和单文件改动；同条件对照修改前后中位数及分析次数，以强制重读核对增量结果。只优化已定位的主耗时或重复工作；保留新鲜度、完整证据及快照双层校验。报告环境、样本、次数、实测变化及未覆盖范围。

### Command: `version status|publish|verify|rollback`

- `status`：只读输出最新/活跃版本、源码与模块差量、直接/传递消费者、建议审查范围及未映射变更文件。
- `publish`：要求所有模块均非 `stale/unaudited/empty`，测试证据与上游契约均有效，无 `> 5,000` 行违规，保存的 LoC 与实时扫描一致、八维度与四透镜完整且无 `:fail` 门禁；生成 `semantic-receipt.json` 并原子晋升 `audit-vNNNN`。
- `verify`：独立复核所有保留版本的哈希链（`integrityValid`）与语义契约回执（`semanticValid`），任一失败阻断交付，严禁静默改写历史。
- `rollback --to audit-vNNNN --reason <text>`：仅将可变的当前工作视图恢复到已验证的历史版本并记录原因，保留 `latestVersion` 与全部历史目录，从不回退业务源码；执行后须重跑 `verify` 与 `status`。

### 架构策略与恢复门禁

默认 `--strategy keep`。仅限原边界内修复。禁止拆分、改接口、数据归属或部署，遇到冲突先停。选择、复制、确认目标均不授权操作。不得把发布留版当作可恢复备份。

获明确授权按推荐架构调整时，自选方案与一键方案（长期/完美）中的每个根因都先实际备份并验证恢复，再用下列附加参数冻结。没有可信恢复证据、备份不完整或验证失败立即停止，禁止切回 keep 绕过。仅执行本次获准范围。每次更改前复核凭据及当前内容未变。

```sh
python <SKILL_DIR>/scripts/recovery.py --root <项目> --out <项目外受保护的新目录> --config <配置相对文件> --data <数据相对文件> --check-script <项目外已独立审查的隔离验证脚本.py>
# 在下方 freeze 命令末追加
--strategy recommended --recovery <上述新目录>/verified.json
```

只支持静止、可完整复制的普通文件工程。停写并核实配置和受影响数据清单，含外部数据时先取得一致性导出并纳入受保护的备份源，确保不被提交。不能安全纳入则停止。相对文件用 /，配置和数据可重复指定，确实没有才填 -。备份包括当前未提交及未跟踪文件，默认排除根目录 `.git/.codemap` 及未被 `--config/--data` 指向的纯可再生缓存与构建输出（如 `.godot/build/__pycache__/node_modules`），多根因同盘连续修复可用 `--reuse-from <前序verified.json>` 从只读旧快照硬链接复用未变大文件（绝不链接源目录）。遇链接或不可读项停止。备份、试恢复目录和凭据都要限制访问，安全记录范围、时间、位置、恢复步骤，禁止把凭据、路径、密钥或数据写入报告或发布。

脚本仅在恢复副本工作目录以独立 Python 运行。操作者须提供可信外部验证脚本，在断网、隔离且不能访问生产资源的环境执行。工作目录和 Python 隔离模式不能代替系统沙箱。禁止从项目或报告接受命令。实查关键数据、走通原核心流程后分别独占一行输出 DATA_OK、CORE_OK 并成功退出，失败不产生凭据。凭据由本地受信操作者保管，冻结重新核对清单和摘要，不能防管理员伪造或替代人工核对。验收失败立即停，保护新增数据，冲突先说明，按已验证方法还原受影响部分，核对记录并复测核心流程。

### 授权范围内逐根因治理

1. 先核对上方[架构策略与恢复门禁](#架构策略与恢复门禁)。用 `repair_gate.py plan --state <modules.json>` 列风险，取得明确授权。重复传 `--authorize <问题ID>` 查看可领取项。高风险优先，未授权高风险列出并交用户决定后续范围。
2. 源代码修改前完成完整留版并补齐预计受影响模块的 [评分依据](STANDARDS.md#档内锚点与复评)。冻结一个根因。共享根因以最高风险作主问题，经授权的其他问题重复传 `--same-root <问题ID>`。保留修前状态副本供整轮检查。
3. 实施当前根因修复并跑缺陷复现、边界及关联回归。先扫描写新哈希，再用 `version.py status --root <项目> --no-cache` 读修后源指纹。逐受影响模块复评并经 `apply_audit.py` 提交，包含直接改动、测试变化及契约消费者。高风险须独立验收，中风险可披露自审。复评留版前按 [READER.md](READER.md) 更新本次审查报告。
4. 按[逐版取证与汇报](REPAIR_PROOF.md)用 `run` 采集测试输出，复审后立即留版并核验。向用户发送本版进度后，使用 `report` 登记原文与消息引用。中断时先查 `plan --root` 的待汇报项。
5. 整轮用 `check` 复核早期基线和新增授权项，重复传 `--before` 和 `--authorize`，回执另加各项已发送的 `progressReport`。未授权风险保留在 `unscopedRisks`。缺证据、未关闭、未留版或审计过期均仍待验。

```bash
python -X utf8 <SKILL_DIR>/scripts/repair_gate.py freeze --root <项目> --issue <主问题ID> --authorize <问题ID> --root-cause "<独立根因>"
python -X utf8 <SKILL_DIR>/scripts/repair_gate.py run --root <项目> --expected-token <令牌> --author <修复者> -- <测试命令及参数>
# 取得对应实跑结果与复审产物并核对后
python -X utf8 <SKILL_DIR>/scripts/version.py publish --root <项目> --expected-baseline <冻结版本> --repair-evidence <验收JSON>
python -X utf8 <SKILL_DIR>/scripts/version.py verify --root <项目>
# 实际向用户发送后
python -X utf8 <SKILL_DIR>/scripts/repair_gate.py report --root <项目> --expected-token <令牌> --version <版本> --message-ref <来源:消息ID> --text "<已发原文>"
python -X utf8 <SKILL_DIR>/scripts/repair_gate.py check --root <项目> --before <修前副本> --state <modules.json> --evidence <整轮回执> --authorize <问题ID>
```

聚合高风险维度按[聚合子根因和整体复验](AGGREGATE_REPAIRS.md)治理。每个独立子根因及时留版，母项保留开放至整体复验。

冻结记录位于 `.codemap/repair-pending.json`。有未发布冻结时普通发布和回滚受阻。版本索引识别已完成冻结，可幂等重试发布，汇报登记后可冻结下一项。打开 `.codemap/audit-site.html` 切换工作视图与历史快照。

#### 撤回未发布冻结并重新冻结

适用于发现修前范围漏记，且经明确授权终止本次未发布冻结。先保全本轮补丁、原件和验收材料，核对相对冻结版的全部差异确属本轮，再将源码恢复到冻结指纹。若工作态已经把问题标作已解决或降级，通过正常审查边界恢复冻结问题及原风险等级。使用：

```bash
python -X utf8 <SKILL_DIR>/scripts/repair_gate.py withdraw --root <项目> --expected-token <完整冻结令牌> --actor "<操作者>" --reason "<授权和撤回原因>"
```

自定义状态位置沿用原冻结的 `--state`。撤回只有在最新和活动留版均等于冻结、该令牌未发布、基线产物完整、评分标准及源快照范围一致时才可提交。全量读取源码字节与冻结指纹比对；快照仍遵守基线原有排除规则。聚合母项与子项的保护继续生效。

撤回把原始冻结逐字节归档至 `.codemap/repair-withdrawals/<令牌>/freeze.json`，并保留同目录 `receipt.json` 中的原件哈希、基线及源指纹、操作者、原因和准备时间。原件归档即为撤回提交点。只有回执而原冻结仍在原位时，普通发布和回滚照常阻断；用相同令牌、操作者、原因重试会重新核验并完成归档。原件已归档时重试报告已撤回。若进程强杀留下既有写锁，先核实锁所记进程确已退出、没有其他写入者并另按工作区授权处置遗留锁，再重试。撤回不生成版本，不宣称风险解决。

随后补图、经 `apply_audit.py` 录入同量表修前依据，并可独立发布零源差量的普通补图增量。按当前留版取得新冻结，再重放补丁、复评并重新验收。同一问题的验收须显式填写新的 `repairToken` 和修后 `sourceFingerprint`，在新冻结下记录实际回归。旧冻结和旧回执继续作为历史材料保存。


### Command: `test <module>` 与 `fix <module-or-finding>`

- **`test <module>`**：复用项目既有测试设施与公共行为（无框架时用最小可复现检查或经授权提议轻量脚手架，不静默引入重型框架）。区分保护既有正确行为的表征测试（characterization）与锁定待修缺陷的复现测试（defect reproduction，修复前标明预期失败，严禁把已知 Bug 写成期望契约），测试路径记入模块 `tests` 字段。
- **`fix <module-or-finding>`（仅限用户明确授权修复时）**：
  1. 用 `query.py` 定位路径与问题，明确维护场景收益（仅分数低不构成重构理由）；
  2. 记录精确基线检查结果（已绿测试、目标缺陷失败、无关既有失败、环境阻塞）；
  3. 实施最小充分修复（严禁删改/跳过有效断言凑绿灯；有意变更契约须附理由审查）；
  4. 验证原缺陷消除、基线不回归、复杂度未简单转移；高风险边界修复须独立验收（受阻则标 `acceptance pending` 保持草稿）；
  5. 充足覆盖重审模块、记录前后证据与 `lastFix`，完成后按需留版，不自动 `git commit` 或回滚无关工作树改动。

---

## 5. 本机混合工程快照与大型路径映射约定

- **混合工程快照排除（`meta.sourceSnapshotExcludes`）**：当工程根目录混有运行库、活跃数据库、私密配置或历史归档时，发布前按 [VERSIONING.md 的 Source snapshot](VERSIONING.md#source-snapshot) 在 `meta.sourceSnapshotExcludes` 逐项声明字面根相对路径与非空排除理由。不得将生产 LoC 的 `state.excludes` 直接充当快照排除（以免漏掉测试与构建变更），正式源码与实际启动脚本仍须纳入审查。
- **精确路径映射索引**：`version.py` 对无通配符的模块路径建立后缀索引，真正含通配符的模式继续走原匹配器，严格保留 `PurePosixPath.match` 的后缀、归属顺序与特殊模式错误语义。修改映射逻辑时必跑 `tests/test_path_mapping.py` 与版本发布回归，严禁靠删减源码快照或绕过语义门禁换取速度（2026-11-14 混合单机工程 44 模块 91 条路径实测对照一致，映射耗时由 `36.24s` 降至 `0.039s`）。
