# 逐版取证与汇报

适用于[授权修复](WORKFLOW.md#授权范围内逐根因治理)，包括同根记录、聚合子项和母项。旧留版保持只读。已有未发布冻结也须按新流程实跑。普通非修复审查不要求修复证据。

## 实跑与复审

1. 修后扫描并复评。用项目已授权的测试命令调用 `repair_gate.py run --root <项目> --expected-token <冻结令牌> --author <稳定修复者ID> -- python -m unittest discover -v`，工作目录为项目根。按项目替换末尾命令。多组测试用可信的项目测试入口汇总，任一失败返回非零。选有逐例名称、明确通过标志的详细输出，执行前确认日志和参数不泄露密钥或用户数据。
2. 查看返回目录中的 `run.json` 的命令、退出码与输出。只采信最近一次运行，重新运行使旧证据失效。非零退出、源码发生变化或用例未执行须先排查。每条引用用例须在输出同一行有名称和独立的 ok、PASS、PASSED、SUCCESS 或通过标志。命令仅输出“成功”、摘要或零用例均不足。必要时用可信测试适配器从真实结果逐例输出。
3. 将实际修补、修前复现、运行记录和影响范围交给获准的复审者。复审者核对断言、保留行为、维护收益与缺口，在同目录提供独立的 `review.json`。从实跑返回复制下例前六个字段。来源填可回查的真实复审消息或报告引用，每版唯一。高风险及聚合强制 independent，普通中风险可如实用 self 并保持同一身份。没有所需独立来源则保持待验。

```json
{
  "repairToken": "<令牌>", "baseline": "audit-v0001",
  "sourceFingerprint": "<修后指纹>", "issues": ["finding-id:relic:observer"],
  "runId": "<运行标识>", "runSha256": "<实跑摘要>",
  "mode": "independent", "reviewer": "<稳定复审者ID>",
  "reference": "session:<复审消息ID>", "verdict": "pass",
  "checks": {
    "finding-id:relic:observer": {
      "location": "relic.py:2", "test": "test_acquire_local",
      "resolution": "获取逻辑改为只更新当前实例",
      "observation": "两实例交替获取时彼此的计数保持不变",
      "verdict": "pass"
    }
  }
}
```

4. 按以下示例生成发布验收映射。摘要使用规范 JSON 的 SHA-256，忽略排版。聚合母项另补 [整体复验字段](AGGREGATE_REPAIRS.md)。不可提前填写进度。

```python
import hashlib, json
from pathlib import Path

folder = Path("<run 返回目录>")
run = json.loads((folder / "run.json").read_text(encoding="utf-8"))
review = json.loads((folder / "review.json").read_text(encoding="utf-8"))
raw = json.dumps(review, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
proof = {}
for issue, check in review["checks"].items():
    proof[issue] = {
        **{k: review[k] for k in ("repairToken", "sourceFingerprint", "runId", "runSha256")},
        "reviewSha256": hashlib.sha256(raw.encode()).hexdigest(),
        "fixAuthor": run["fixAuthor"], "reviewer": review["reviewer"],
        "resolution": check["resolution"], "independentReview": check["observation"],
        "regression": check["test"], "regressionStatus": "pass", "reviewStatus": review["verdict"]
    }
(folder / "acceptance.json").write_text(json.dumps(proof), encoding="utf-8")
```

## 留版与中断恢复

- 用 `version.py publish --repair-evidence <acceptance.json>` 配合项目和预期基线参数。复评覆盖改动、测试、依赖变化和修前修后两图的直接及传递消费者。按稳定问题 ID 比较全部冻结问题、现状和留版历史，新增、升级、复发的中高风险阻断，新增低风险记入差异。独立或未授权中高风险不得顺手关闭或降级。未授权范围留待用户决定。旧问题缺少显式 ID 时，文本或严重性变化可能表现为新问题，须人工核对。
- 发布后 `version.py verify` 核验归档的测试与复审内容。立即向用户说明版本、根因、修复、回归、复审与剩余范围。随后按工作流执行 `report`，提交实际原文和唯一消息引用。索引原子记入版本、清单摘要、冻结令牌、修后指纹、时间和回执。结案将同一原文填入该版每条验收的 `progressReport`，逐项传授权清单。最后一版也须登记。
- 中断后执行 `repair_gate.py plan --root <项目> --state <状态>`。有 `pendingReport` 时先查会话记录，已发送则复用真实原文与引用，未发送则先发。缺少可追溯引用时保持待报。相同登记可重试，冲突登记拒绝。已留版的原验收可重试发布，不会分配新版本。汇报之前不得继续冻结、普通发布、回滚或结案。未留版仍按原冻结继续或按授权撤回。

## 信任边界

脚本在本机直接运行给定命令，检查进程结果、逐例输出、源码定位、复审者与修复者的规范化身份、引用、范围和内容摘要。保留的证据随版本受完整性与语义校验保护。项目测试入口、操作者和复审来源仍须可信。脚本不登录消息平台、不代发、不验证真人身份或送达，无法识别同人换账号、伪造输出、未披露的风险或有权重写全套本地记录的行为。需人工回查消息、复审原件、测试断言与覆盖范围。
