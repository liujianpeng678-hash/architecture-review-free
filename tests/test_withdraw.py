"""Exercise withdrawal and recovery through the published audit entry points."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from test_scripts import Base, complete_architecture, run

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from audit_contract import AuditContract, stable_json_hash
from apply_audit import effective_standard_path
from repair_gate import withdraw_repair

ISSUE = "finding-id:relic:observer"
SOURCE = "def collection_history(): return []\ndef acquire(): return 'observer'\n"


class RepairFixture(Base):
    def setUp(self):
        super().setUp()
        self.root = Path(self.d)
        self.codemap = self.root / ".codemap"
        self.codemap.mkdir()
        self.state = self.codemap / "modules.json"
        self.source = self.root / "relic.py"
        self.pending = self.codemap / "repair-pending.json"
        self.index = self.codemap / "versions/index.json"
        self.proof = self.codemap / "proof.json"
        self.source.write_text(SOURCE, encoding="utf-8")
        (self.root / "package.json").write_text('{"dependencies":{"react":"1"}}')
        dims, lenses = complete_architecture("relic")
        self.save({"meta": {"project": "withdrawal regression"},
                   "architectureDimensions": dims, "architectureLenses": lenses,
                   "modules": self.create_modules()})
        self.scan()
        self.review()
        self.cmd("version.py", "publish", "--root", self.root)

    def create_modules(self):
        names = ["relic", "flow"] + [f"consumer_{n}" for n in range(76)]
        for mid in names[1:]:
            (self.root / (mid+".py")).write_text("from relic import collection_history\n")
        return [{"id": mid, "label": mid, "paths": [mid+".py"],
                 "deps": ["relic", "flow"] if mid.startswith("consumer") else [],
                 "findings": [{"id": "observer", "sev": "MED", "loc": "relic.py:2",
                               "text": "global observer"}] if mid == "relic" else []}
                for mid in names]

    def cmd(self, script, *args, reject=None):
        result = run(script, *map(str, args))
        if reject:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn(reject, result.stdout + result.stderr)
            return None
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout) if result.stdout.lstrip().startswith("{") else result.stdout

    def scan(self):
        self.cmd("scan.py", "--root", self.root, "--state", self.state, "--write")

    def review(self, include_flow=False, post=None):
        docs = {}
        for module in self.load()["modules"]:
            mid = module["id"]
            findings = [] if post and mid == "relic" else module["findings"]
            meta = {"coverage": "scenario-reviewed", "dependsOn": module["deps"]}
            if mid != "flow" or include_flow:
                basis = {"rubric": "module-health-v1", "contentHash": module["contentHash"],
                         "anchor": "B middle", "evidence": mid + ".py:1",
                         "reason": "reviewed contract and current behavior"}
                if post:
                    basis.update(repairToken=post["token"], sourceFingerprint=post["fingerprint"],
                                 regression="collection count")
                meta["scoreBasis"] = basis
            docs[mid] = {"score": 81, "grade": "B", "findings": findings,
                         "tags": ["legacy"] if findings else [], "reviewMeta": meta}
        batch = self.codemap / "review.json"
        batch.write_text(json.dumps({"modules": docs}), encoding="utf-8")
        self.cmd("apply_audit.py", "--state", self.state, "--batch-file", batch)

    def freeze(self, *more):
        return self.cmd("repair_gate.py", "freeze", "--root", self.root,
                        "--issue", ISSUE, "--authorize", ISSUE, "--root-cause", "global observer",
                        *more)

    def withdraw(self, token, reject=None, actor="author"):
        return self.cmd("repair_gate.py", "withdraw", "--root", self.root,
                        "--expected-token", token, "--actor", actor,
                        "--reason", "approved review scope correction", reject=reject)

    def acceptance(self, **fields):
        self.proof.write_text(json.dumps({ISSUE: {"fixAuthor": "dev", "reviewer": "reviewer",
            "resolution": "removed observer", "independentReview": "inspected",
            "regression": "tested collection", "regressionStatus": "pass", "reviewStatus": "pass",
            **fields}}), encoding="utf-8")

    def capture_run(self, token, command=None, reject=None):
        return self.cmd("repair_gate.py", "run", "--root", self.root,
                        "--expected-token", token, "--author", "dev", "--", sys.executable, "-B", "-c",
                        command or ("from relic import acquire; assert acquire() == 'local'; "
                                    "print('test_acquire_local PASSED')"), reject=reject)

    def attach_review(self, run, **changes):
        check = {"location": "relic.py:2", "resolution": "removed global observer",
                 "observation": "acquire returned local without global writes",
                 "test": "test_acquire_local", "verdict": "pass"}
        doc = {k: v for k, v in run.items() if k not in ("folder", "status", "exitCode")}
        doc.update(mode="independent", reviewer="reviewer", reference="session:review-123",
                   verdict="pass", checks={ISSUE: check})
        doc.update(changes)
        path = Path(run["folder"]) / "review.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        self.acceptance(**{k: run[k] for k in ("repairToken", "sourceFingerprint", "runId", "runSha256")},
                        reviewSha256=stable_json_hash(doc), reviewer=doc["reviewer"],
                        resolution=check["resolution"], independentReview=check["observation"],
                        regression=check["test"])
        return path


class TestWithdraw(RepairFixture):
    def test_withdraw_correct_graph_refreeze_78_and_replay(self):
        before = self.freeze()
        raw = self.pending.read_bytes()
        index_before = self.index.read_bytes()
        v1 = self.codemap / "versions/audit-v0001"
        original = {path.name: path.read_bytes() for path in v1.iterdir()}
        self.assertEqual(sum(bool(row["basis"]) for row in json.loads(raw)["modules"].values()), 77)
        archive = Path(self.withdraw(before["token"])["archive"])
        self.assertFalse(self.pending.exists())
        self.assertEqual((archive / "freeze.json").read_bytes(), raw)
        receipt = json.loads((archive / "receipt.json").read_bytes())
        self.assertEqual(receipt["freezeSha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(receipt["actor"], "author")
        self.assertTrue(receipt["recordedAt"])
        self.assertEqual(self.index.read_bytes(), index_before)
        self.withdraw(before["token"], reject="已撤回")

        state = self.load()
        state["modules"][1]["deps"] = ["relic"]
        self.save(state)
        self.scan()
        self.review(include_flow=True)
        graph = self.cmd("version.py", "publish", "--root", self.root, "--mode", "incremental",
                         "--expected-baseline", "audit-v0001", "--trigger", "architecture_graph_correction")
        self.assertEqual(graph["version"], "audit-v0002")
        self.assertEqual(graph["sourceDeltaCounts"]["modified"], 0)
        fresh = self.freeze()
        self.assertNotEqual(fresh["token"], before["token"])
        frozen = json.loads(self.pending.read_bytes())
        self.assertEqual(frozen["withdrawnPredecessors"], [before["token"]])
        self.assertEqual(sum(bool(row["basis"]) for row in frozen["modules"].values()), 78)
        self.source.write_text(SOURCE.replace("'observer'", "'local'"), encoding="utf-8")
        self.scan()
        fp = self.cmd("version.py", "status", "--root", self.root, "--no-cache")["sourceFingerprint"]
        self.review(include_flow=True, post={**fresh, "fingerprint": fp})
        self.acceptance(repairToken=before["token"], sourceFingerprint=fp)
        self.cmd("version.py", "publish", "--root", self.root, "--repair-evidence", self.proof,
                 reject="须绑定新令牌")
        self.attach_review(self.capture_run(fresh["token"]))
        out = self.cmd("version.py", "publish", "--root", self.root, "--repair-evidence", self.proof)
        self.assertEqual(out["version"], "audit-v0003")
        self.assertEqual(len(self.load()["repairReview"]["modules"]), 78)
        self.assertEqual({path.name: path.read_bytes() for path in v1.iterdir()}, original)
        self.withdraw(fresh["token"], reject="已发布")
        result = self.cmd("version.py", "verify", "--root", self.root)
        self.assertTrue(result["integrityValid"])
        self.assertTrue(result["semanticValid"])

    def test_wrong_token_baseline_and_same_mtime_source_drift(self):
        frozen = self.freeze()
        raw = self.pending.read_bytes()
        self.withdraw("0"*32, reject="令牌不匹配")
        original = self.index.read_bytes()
        index = json.loads(original)
        for field in ("latestVersion", "activeVersion"):
            self.index.write_text(json.dumps({**index, field: "audit-v9999"}))
            self.withdraw(frozen["token"], reject="已漂移")
            self.index.write_bytes(original)
        stamp = self.source.stat()
        self.source.write_text(SOURCE.replace("observer", "changed!"), encoding="utf-8")
        os.utime(self.source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.withdraw(frozen["token"], reject="源码尚未完整恢复")
        self.assertEqual(self.pending.read_bytes(), raw)
        self.assertFalse((self.codemap / "repair-withdrawals").exists())

    def test_withdraw_defers_to_either_writer_lock(self):
        frozen = self.freeze()
        raw = self.pending.read_bytes()
        version_lock = self.codemap / "version.lock"
        state_lock = self.state.with_name(self.state.name + ".audit-state.lock")
        for path, expected in ((version_lock, "version writer holds"),
                               (state_lock, "STATE_WRITER_LOCKED")):
            with self.subTest(lock=path.name):
                path.write_bytes(b'{"token":"another-writer","pid":1}')
                try:
                    self.withdraw(frozen["token"], reject=expected)
                    self.assertEqual(path.read_bytes(), b'{"token":"another-writer","pid":1}')
                    self.assertEqual(self.pending.read_bytes(), raw)
                finally:
                    path.unlink()

    def test_resume_after_receipt_is_written_and_before_atomic_move(self):
        frozen = self.freeze()
        args = argparse.Namespace(root=str(self.root), state=str(self.state),
                                  expected_token=frozen["token"], actor="author",
                                  reason="approved review scope correction")
        contract = AuditContract.from_path(effective_standard_path(self.state))
        raw = self.pending.read_bytes()
        with patch.object(Path, "rename", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                withdraw_repair(args, contract)
        self.assertEqual(self.pending.read_bytes(), raw)
        self.cmd("version.py", "publish", "--root", self.root, reject="active repair")
        self.withdraw(frozen["token"], reject="使用原操作者", actor="other")
        archive = Path(self.withdraw(frozen["token"])["archive"])
        self.assertEqual((archive / "freeze.json").read_bytes(), raw)

    def test_withdrawn_aggregate_protects_following_ordinary_publish(self):
        state = self.load()
        boundary = next(row for row in state["architectureDimensions"] if row["id"] == "boundary")
        boundary.update(status="risk", evidence=[{"id": "ev", "moduleId": "relic",
                        "file": "relic.py", "line": 2, "description": "observer"}])
        self.save(state)
        self.cmd("version.py", "publish", "--root", self.root)
        plan = self.codemap / "aggregate.json"
        plan.write_text(json.dumps({"parent": "dimension:boundary", "children": {
            ISSUE: {"parentEvidence": "ev", "location": "relic.py:2", "reason": "observer hazard"}}}))
        frozen = self.freeze("--aggregate-plan", plan)
        risky = self.load()
        boundary.update(status="good")
        self.save(state)
        self.withdraw(frozen["token"], reject="须保留高风险")
        self.save(risky)
        self.withdraw(frozen["token"])
        self.save(state)
        self.cmd("version.py", "publish", "--root", self.root, reject="须保留高风险")
        self.save(risky)
        self.cmd("repair_gate.py", "freeze", "--root", self.root, "--issue", ISSUE,
                 "--authorize", ISSUE, "--root-cause", "observer", reject="须使用原聚合计划")
