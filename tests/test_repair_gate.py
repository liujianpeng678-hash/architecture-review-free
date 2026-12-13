import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
ISSUE = "finding-id:core:bad-write"


class TestRepairGate(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "core.py"
        self.source.write_text("value = 1\n", encoding="utf-8")
        codemap = self.root / ".codemap"
        codemap.mkdir()
        self.state = codemap / "modules.json"
        self.before = codemap / "before.json"
        self.evidence = codemap / "evidence.json"
        self.write(self.state, {"modules": [{"id": "core", "label": "Core",
                                           "paths": ["core.py"], "deps": []}]})
        self.audit([{"id": "bad-write", "sev": "HIGH", "loc": "core.py:1",
                     "text": "竞争写入可能丢失数据"}])
        shutil.copyfile(self.state, self.before)
        self.proof = {
            "fixAuthor": "implementation",
            "resolution": "本机复现已消除",
            "regression": "并发写入回归通过",
            "regressionStatus": "pass",
            "reviewer": "independent-reviewer",
            "independentReview": "独立复核报告",
            "reviewStatus": "pass",
            "progressReport": "已发送第 1 项进度",
        }

    def command(self, script, *args, code=0):
        result = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / script),
                                 *map(str, args)], capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout

    def write(self, path, document):
        path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")

    def audit(self, findings):
        self.command("scan.py", "--root", self.root, "--state", self.state, "--write")
        payload = self.root / ".codemap/audit.json"
        self.write(payload, {"score": 92, "grade": "A", "tags": [], "findings": findings})
        self.command("apply_audit.py", "--state", self.state, "--id", "core",
                     "--json-file", payload)

    def check(self, code, *additional_baselines, records=None):
        self.write(self.evidence, {ISSUE: self.proof} if records is None else records)
        more = [value for path in additional_baselines for value in ("--before", path)]
        return json.loads(self.command("repair_gate.py", "check", "--before", self.before,
                                      *more, "--root", self.root, "--state", self.state,
                                      "--evidence", self.evidence, code=code))

    def test_plans_confirmed_high_and_blocks_open_findings(self):
        planned = json.loads(self.command("repair_gate.py", "plan", "--state", self.before))
        self.assertEqual(list(planned["risks"]), [ISSUE])
        self.assertIn(ISSUE, self.check(1)["remaining"])

    def test_resolved_with_evidence_passes(self):
        self.source.write_text("value = 2\n", encoding="utf-8")
        self.audit([])
        self.assertEqual(self.check(0)["status"], "pass")

    def test_missing_progress_or_independent_review_blocks(self):
        self.audit([])
        for missing in ("progressReport", "independentReview"):
            with self.subTest(missing=missing):
                incomplete = {key: value for key, value in self.proof.items() if key != missing}
                self.assertEqual(self.check(1, records={ISSUE: incomplete})["pendingEvidence"], [ISSUE])
        self.proof["reviewer"] = self.proof["fixAuthor"]
        self.assertEqual(self.check(1)["pendingEvidence"], [ISSUE])

    def test_failed_regression_and_audit_drift_block(self):
        self.audit([])
        self.proof["regressionStatus"] = "fail"
        self.assertEqual(self.check(1)["pendingEvidence"], [ISSUE])
        self.proof["regressionStatus"] = "pass"
        self.source.write_text("value = 3\n", encoding="utf-8")
        self.assertEqual(self.check(1)["unreviewedModules"], ["core"])

    def test_new_or_downgraded_findings_block(self):
        for finding_id, severity in (("new-problem", "HIGH"), ("bad-write", "MED")):
            with self.subTest(finding_id=finding_id):
                self.audit([{"id": finding_id, "sev": severity, "loc": "core.py:1",
                             "text": "仍有风险"}])
                result = self.check(1)
                self.assertIn("finding-id:core:" + finding_id, result["remaining"])

    def test_newly_discovered_risk_needs_its_own_receipt(self):
        self.audit([{"id": "later", "sev": "HIGH", "loc": "core.py:1",
                     "text": "修复期间发现的风险"}])
        later = self.root / ".codemap/later.json"
        shutil.copyfile(self.state, later)
        self.audit([])
        self.assertEqual(self.check(1, later)["pendingEvidence"], ["finding-id:core:later"])

    def test_medium_cannot_precede_an_unclosed_high_risk(self):
        medium = "finding-id:core:migration"
        self.audit([
            {"id": "migration", "sev": "MED", "loc": "core.py:1", "text": "Migration is brittle"},
            {"id": "bad-write", "sev": "HIGH", "loc": "core.py:1", "text": "Writes race"},
        ])
        planned = json.loads(self.command("repair_gate.py", "plan", "--state", self.state,
                                          "--authorize", medium))
        self.assertEqual(list(planned["risks"]), [ISSUE, medium])
        self.assertEqual(planned["eligible"], [])

    def test_authorized_closure_requires_a_retained_repair(self):
        self.audit([])
        self.write(self.evidence, {ISSUE: self.proof})
        checked = json.loads(self.command(
            "repair_gate.py", "check", "--root", self.root, "--state", self.state,
            "--before", self.before, "--evidence", self.evidence, "--authorize", ISSUE, code=1))
        self.assertEqual(checked["pendingEvidence"], [])
        self.assertEqual(checked["pendingVersions"], [ISSUE])

    def test_architecture_dimension_risk_is_tracked(self):
        current = json.loads(self.state.read_text(encoding="utf-8"))
        current["architectureDimensions"] = [{"id": "contracts", "status": "risk",
                                               "summary": "边界变更影响调用方"}]
        self.write(self.state, current)
        result = self.check(1)
        self.assertIn("dimension:contracts", result["remaining"])


if __name__ == "__main__":
    unittest.main()
