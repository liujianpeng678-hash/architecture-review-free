"""隔离工程演练实跑、复审、风险与发布后中断恢复。"""
import json
from pathlib import Path
from test_withdraw import ISSUE, RepairFixture, SOURCE
from repair_gate import risk_delta

NEXT = "finding-id:flow:other"


class TestProof(RepairFixture):
    def create_modules(self):
        (self.root / "flow.py").write_text("from relic import acquire\n")
        return [{"id": mid, "label": mid, "paths": [mid + ".py"],
                 "deps": ["relic"] if mid == "flow" else [],
                 "findings": [{"id": fid, "sev": sev, "loc": mid + ".py:1", "text": fid + " risk"}]}
                for mid, fid, sev in (("relic", "observer", "HIGH"), ("flow", "other", "MED"))]

    def review(self, include_flow=True, post=None):
        super().review(include_flow, post)

    def prepare(self):
        frozen = self.freeze()
        self.source.write_text(SOURCE.replace("'observer'", "'local'"))
        self.scan()
        fp = self.cmd("version.py", "status", "--root", self.root, "--no-cache")["sourceFingerprint"]
        self.review(post={**frozen, "fingerprint": fp})
        return frozen["token"]

    def publish(self, reject=None):
        return self.cmd("version.py", "publish", "--root", self.root, "--repair-evidence",
                        self.proof, reject=reject)

    def test_report_restart_and_closure(self):
        token = self.prepare()
        self.attach_review(self.capture_run(token))
        self.assertEqual(self.publish()["version"], "audit-v0002")
        self.assertEqual(self.publish()["status"], "ALREADY_PUBLISHED")
        args = ["--root", self.root, "--state", self.state]
        plan = ["repair_gate.py", "plan", *args, "--authorize", NEXT]
        claim = ["repair_gate.py", "freeze", *args, "--issue", NEXT, "--authorize", NEXT,
                 "--root-cause", "other risk"]
        pending = self.cmd(*plan)
        self.assertEqual(pending["eligible"], [])
        self.assertEqual(pending["pendingReport"]["repairToken"], token)
        self.cmd(*claim, reject="汇报")
        self.cmd("version.py", "publish", "--root", self.root, reject="汇报")
        self.cmd("version.py", "rollback", "--root", self.root, "--to", "audit-v0001", "--reason", "test", reject="汇报")
        text = "audit-v0002 已移除全局写入，局部获取回归通过"
        evidence = json.loads(self.proof.read_bytes())
        evidence[ISSUE]["progressReport"] = text
        self.proof.write_text(json.dumps(evidence))
        check = ["repair_gate.py", "check", *args, "--before",
                 self.codemap / "versions/audit-v0001/modules.json", "--authorize", ISSUE,
                 "--evidence", self.proof]
        self.cmd(*check, reject="pendingReport")
        report = ["repair_gate.py", "report", *args, "--expected-token", token,
                  "--message-ref", "thread:msg-321", "--text", text, "--version"]
        self.cmd(*report, "audit-v0001", reject="当前修复版")
        receipt = self.cmd(*report, "audit-v0002")
        self.assertEqual(receipt, self.cmd(*report, "audit-v0002"))
        self.assertEqual(self.cmd(*check)["unscopedRisks"], [NEXT])
        evidence[ISSUE]["progressReport"] += "补填"
        self.proof.write_text(json.dumps(evidence))
        self.cmd(*check, reject="pendingVersions")
        self.assertEqual(self.cmd(*plan)["eligible"], [NEXT])
        index = json.loads(self.index.read_bytes())
        original = self.index.read_bytes()
        index["versions"][-1]["report"]["text"] += "tamper"
        self.index.write_text(json.dumps(index))
        self.cmd("version.py", "verify", "--root", self.root, reject="汇报")
        self.index.write_bytes(original)
        self.assertEqual(self.cmd(*claim)["status"], "FROZEN")

    def test_reject_unbound_failed_self_and_tampered(self):
        token = self.prepare()
        self.acceptance()
        self.publish("须绑定")
        self.capture_run(token, "raise SystemExit(7)", reject="7")
        run = json.loads(self.pending.read_bytes())["run"]
        folder = self.codemap / "repair-runs" / run["runId"]
        failed = json.loads((folder / "run.json").read_bytes())
        self.assertEqual(failed["exitCode"], 7)
        self.attach_review({**{k: failed[k] for k in ("baseline", "issues", "repairToken", "sourceFingerprint")},
                            **run, "folder": folder})
        self.publish("退出码")
        self.attach_review(self.capture_run(token, "print('ok')"))
        self.publish("通过用例")
        run = self.capture_run(token)
        self.attach_review(run, reviewer="ＤＥＶ")
        self.publish("独立性")
        self.attach_review(run, mode="self")
        self.publish("独立性")
        self.attach_review(run, baseline="audit-v9999")
        self.publish("当前测试")
        path = self.attach_review(run)
        review = json.loads(path.read_bytes())
        review["reference"] += "-changed"
        path.write_text(json.dumps(review))
        self.publish("不一致")
        self.attach_review(run)
        output = path.with_name("run.json")
        run_doc = json.loads(output.read_bytes())
        run_doc["stderr"] += "tampered"
        output.write_text(json.dumps(run_doc))
        self.publish("产物已变化")
        self.assertEqual(json.loads(self.index.read_bytes())["latestVersion"], "audit-v0001")

    def test_consumer_delta_even_after_edge_removed(self):
        token = self.prepare()
        self.attach_review(self.capture_run(token))
        original = self.load()
        for action, expected in [("remove", "未授权"), ("raise", "escalated"), ("new", "new="),
                                 ("edge", "复评：flow")]:
            state = json.loads(json.dumps(original))
            flow = state["modules"][1]
            if action == "remove":
                flow["findings"] = flow["tags"] = []
            elif action == "raise":
                flow["findings"][0]["sev"] = "HIGH"
            elif action == "new":
                flow["findings"].append({"id": "extra", "text": "new risk", "sev": "MED", "loc": "flow.py:1"})
            else:
                flow["deps"] = flow["reviewMeta"]["dependsOn"] = []
                flow["auditedDepsHash"] = ""
                flow["reviewMeta"]["scoreBasis"]["repairToken"] = "old"
            self.save(state)
            self.publish(expected)

    def test_same_metadata_does_not_reuse_snapshot(self):
        import os
        original = self.source.stat()
        self.source.write_text(SOURCE.replace("observer", "modified"))
        os.utime(self.source, ns=(original.st_atime_ns, original.st_mtime_ns))
        self.cmd("repair_gate.py", "freeze", "--root", self.root, "--issue", ISSUE,
                 "--authorize", ISSUE, "--root-cause", "changed", reject="来源一致")

    def test_reopened_history(self):
        old = self.load()
        before = self.load()
        before["modules"][1]["findings"] = []
        from ledger import issue_records
        ctx = {"versionsRoot": self.index.parent, "previousState": before,
               "index": json.loads(self.index.read_bytes())}
        with self.assertRaisesRegex(ValueError, "reopened=" + NEXT):
            risk_delta(ctx, {"risks": issue_records(before)}, issue_records(old))
