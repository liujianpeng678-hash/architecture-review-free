# 聚合子根因和整体复验

当一个高风险架构维度汇总多个独立根因时，使用项目内自行维护的聚合计划。每轮只冻结一项已经明确授权的根因。母项的文字概述用于核对覆盖范围。只有维度当前结构化证据的模块、文件和行号能匹配模块问题时，该根因才继承高优先级。只有概述提及或另一个维度有证据时，先复核并补录母项证据后再登记。现有未登记历史继续按原规则校验。

计划至少登记一项有证据的根因。以后发现新证据可追加登记，既有条目须原样保留。另列独立根因，不通过同根关系合版。同一修复消除同一根因的多条模块记录时，将其他记录显式列在 `sameRoot`，逐条写定位和共因；记录引用同一源文件内的共因证据。若当前问题定位只指向外部症状，先用审计证据定位到共享根因。所有同根记录均须获得授权，并随主记录一起独立验收。

```json
{
  "parent": "dimension:boundary",
  "children": {
    "finding-id:owner:timing-ownership": {
      "parentEvidence": "boundary-17",
      "location": "src/timing_adapter.py:27",
      "reason": "适配器直接改写运行时的计时状态",
      "sameRoot": {
        "finding-id:consumer:timing-boundary": {
          "location": "src/timing_adapter.py:9",
          "reason": "另一模块审查引用同一个适配器写入点"
        }
      }
    }
  }
}
```

1. 用 `repair_gate.py plan --root <项目> --state <状态> --aggregate-plan <计划> --authorize <主ID> --authorize <同根ID>` 查看可领取项。两条授权都齐全时该主项才可领取。已有版本的进度可通过不传计划的 `plan --root` 查看。
2. 以真实留版和源指纹为基线，按常规流程补齐受影响模块的同量表修前依据。用 `repair_gate.py freeze --root <项目> --issue <主ID> --authorize <主ID> --authorize <同根ID> --same-root <同根ID> --aggregate-plan <计划> --root-cause "<根因>"`。没有同根记录则省略相应参数。
3. 修复后扫描、逐模块复评。把维度保持为 `risk`，更新其当前证据、剩余范围和 `sourceRevision: "sha256:<修后全局源指纹>"`。每条问题回执都录入 `repairToken`、`sourceFingerprint` 及独立的通过验收。不同根因使用各自的回归和独立验收记录。同根问题可指向同一次复核，报告应覆盖各记录所述的行为。
4. 使用 `version.py publish --root <项目> --expected-baseline <冻结版本> --repair-evidence <逐项验收>`，然后用 `version.py verify`。子项与母项各自按[逐版取证与汇报](REPAIR_PROOF.md)实跑、复审并登记汇报后再继续。同根问题的主记录和其他记录进入同一份验收，单版只推进一个主根因。
5. 登记的子项均已留版后，母项仍是高风险。复核其原始范围、各子根因和后续发现项。仍有风险就继续登记和修复。整体独立复验通过并得到母项授权后，用 `freeze --issue <母项ID> --authorize <母项ID> --aggregate-plan <同一计划> --root-cause "聚合维度整体复验"`，只更新母项审查及必要汇总。母项改为 `good`，保留当前证据和当前全局源指纹。单独以同一个 `publish` 入口留存整体复验版。母项回执还须有 `childVersions`（主根因 ID 到留存版本的完整映射）与 `wholeScope`（整体覆盖与复验依据）。复验版源码须与最新子项版完全一致。
6. `repair_gate.py check` 仍检查整轮证据和留版。把母项、子项和同根记录的授权 ID 全部纳入结案清单。母项打开时，授权子项的完成只计子项进展。

在途改动已落盘时，先保存己方补丁、精确原件和修后证据。真实修前源指纹未恢复时不能补做冻结。用隔离根目录核对重放，再由项目工位在已确认安全的原根保留当前状态并恢复真实基线。每个版本经当前根目录正式发布，版本索引随该目录更新。已有历史保持只读。
