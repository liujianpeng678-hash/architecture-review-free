#!/usr/bin/env python3
"""Tests for long-term maintainability upgrades:
- guard.py static boundary, layer violation, cycle, and LoC budget checks
- Schema v2 reviewMeta / finding.id / triage-unscored / mixed v1+v2 verify
- scan.py & query.py test_stale / contract_stale indirect staleness
- ledger.py line-drift resistance, cross-version aging & reopen detection
- version.py snapshot cache & .task-trash/*.bak-* default exclusions
- render.py dict reportThemes compatibility & Review coverage lifting
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

SKILL_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPTS = os.path.join(SKILL_DIR, "scripts")
TEMPLATE = os.path.join(SKILL_DIR, "assets", "template.html")
sys.path.insert(0, SCRIPTS)


def run(script, *args):
    return subprocess.run(
        [sys.executable, os.path.join(SCRIPTS, script), *args],
        capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def complete_architecture(module_id="m_a"):
    dims = [
        {"id": dim_id, "status": "good", "score": None,
         "summary": f"{dim_id} ok", "evidence": [], "relatedModules": [module_id]}
        for dim_id in (
            "responsibility", "boundary", "contract", "dependency",
            "data_logic", "composition_state", "evolution", "safeguards",
        )
    ]
    lenses = [
        {"id": lid, "summary": f"{lid} summary"}
        for lid in ("split", "connect", "change", "protect")
    ]
    return {"architectureDimensions": dims, "architectureLenses": lenses}


class BaseTempProject(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="codemap-ltm-")
        self.state = os.path.join(self.d, ".codemap", "modules.json")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def save(self, obj):
        write(self.state, json.dumps(obj, ensure_ascii=False, indent=2))

    def load(self):
        with open(self.state, encoding="utf-8") as handle:
            return json.load(handle)


class TestGuard(BaseTempProject):
    def test_if_present_skips_when_no_codemap(self):
        res = run("guard.py", "--root", self.d, "--if-present", "--format", "json")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data["status"], "SKIPPED_NO_CODEMAP")
        self.assertFalse(data["blocking"])

    def test_blocks_undeclared_reverse_layer_and_explicit_boundary_rule(self):
        write(os.path.join(self.d, "ui/page.js"), "import { save } from '../storage/db.js';\n")
        write(os.path.join(self.d, "service/api.js"), "export function callApi() {}\n")
        write(os.path.join(self.d, "storage/db.js"), "import { callApi } from '../service/api.js';\nexport function save() {}\n")
        self.save({
            "meta": {
                "project": "web",
                "boundaryRules": [
                    {"from": "ui", "forbid": ["storage"], "reason": "UI must not import storage directly"}
                ],
            },
            "bands": [
                {"id": "ui", "tier": "fe", "t": "UI"},
                {"id": "service", "tier": "be", "t": "Service"},
                {"id": "storage", "tier": "be", "t": "Storage"},
            ],
            "modules": [
                {"id": "m_ui", "label": "UI", "band": "ui", "paths": ["ui/**"], "deps": ["m_svc"], "coupling": "med"},
                {"id": "m_svc", "label": "Service", "band": "service", "paths": ["service/**"], "deps": ["m_db"], "coupling": "core"},
                {"id": "m_db", "label": "DB", "band": "storage", "paths": ["storage/**"], "deps": [], "coupling": "low"},
            ],
        })
        res = run("guard.py", "--root", self.d, "--format", "json")
        self.assertNotEqual(res.returncode, 0)
        data = json.loads(res.stdout)
        self.assertTrue(data["blocking"])
        self.assertEqual(len(data["boundaryViolations"]), 1)
        self.assertEqual(data["boundaryViolations"][0]["fromModule"], "m_ui")
        self.assertEqual(len(data["layerViolations"]), 1)
        self.assertEqual(data["layerViolations"][0]["fromModule"], "m_db")
        self.assertEqual(data["layerViolations"][0]["toModule"], "m_svc")

    def test_gdscript_res_and_class_name_plus_loc_budget(self):
        write(os.path.join(self.d, "project.godot"), "[application]\nconfig/name=\"Demo\"\n")
        write(os.path.join(self.d, "scripts/main.gd"), "extends Node\n" + "\n".join(f"var x_{i} = {i}" for i in range(4850)) + "\n")
        write(os.path.join(self.d, "scripts/save_store.gd"), "class_name SaveStore\nconst M = preload(\"res://scripts/main.gd\")\n")
        self.save({
            "meta": {"project": "game"},
            "bands": [
                {"id": "orchestration", "tier": "be", "t": "Flow"},
                {"id": "persistence", "tier": "be", "t": "Save"},
            ],
            "modules": [
                {"id": "main_flow", "label": "Main", "band": "orchestration", "paths": ["scripts/main.gd"], "deps": ["save_store"], "coupling": "core"},
                {"id": "save_store", "label": "Save", "band": "persistence", "paths": ["scripts/save_store.gd"], "deps": [], "coupling": "high"},
            ],
        })
        res = run("guard.py", "--root", self.d, "--format", "json")
        self.assertNotEqual(res.returncode, 0)
        data = json.loads(res.stdout)
        self.assertEqual(len(data["layerViolations"]), 1)
        self.assertEqual(data["layerViolations"][0]["fromModule"], "save_store")
        self.assertEqual(len(data["locBudgetWarnings"]), 1)
        self.assertEqual(data["locBudgetWarnings"][0]["id"], "main_flow")
        self.assertEqual(data["locBudgetWarnings"][0]["remaining"], 5000 - data["locBudgetWarnings"][0]["loc"])


class TestSchemaV2AndStaleness(BaseTempProject):
    def _setup_two_modules(self):
        write(os.path.join(self.d, "package.json"), '{"name":"web"}\n')
        write(os.path.join(self.d, "index.html"), "<!doctype html><html></html>\n")
        write(os.path.join(self.d, "src/core.py"), "def api():\n    return 1\n")
        write(os.path.join(self.d, "src/ui.py"), "from src.core import api\n")
        write(os.path.join(self.d, "tests/test_core.py"), "def test_ok():\n    assert True\n")
        self.save({
            "meta": {"project": "Demo", "lang": "zh"},
            "bands": [
                {"id": "fe", "tier": "fe", "t": "UI"},
                {"id": "be", "tier": "be", "t": "Core"},
            ],
            "modules": [
                {"id": "m_ui", "label": "UI", "band": "fe", "paths": ["src/ui.py"], "deps": ["m_core"], "coupling": "med"},
                {"id": "m_core", "label": "Core", "band": "be", "paths": ["src/core.py"], "deps": [], "coupling": "core",
                 "tests": ["tests/test_core.py"]},
            ],
            **complete_architecture("m_core"),
        })
        self.assertEqual(run("scan.py", "--root", self.d, "--state", self.state, "--write").returncode, 0)

    def test_triage_scored_and_duplicate_finding_id_rejected(self):
        self._setup_two_modules()
        bad_triage = json.dumps({
            "score": 85, "grade": "B", "tags": ["clean"], "findings": [],
            "reviewMeta": {"coverage": "triage", "reviewerMode": "single-reviewer"},
        })
        r1 = run("apply_audit.py", "--state", self.state, "--id", "m_core", "--json", bad_triage)
        self.assertNotEqual(r1.returncode, 0)
        self.assertIn("AUDIT_TRIAGE_SCORED", r1.stderr)

        dup_id = json.dumps({
            "score": 65, "grade": "C", "tags": ["legacy"],
            "findings": [
                {"id": "DUP-1", "sev": "MED", "loc": "src/core.py:1", "text": "issue one"},
                {"id": "DUP-1", "sev": "LOW", "loc": "src/core.py:2", "text": "issue two"},
            ],
        })
        r2 = run("apply_audit.py", "--state", self.state, "--id", "m_core", "--json", dup_id)
        self.assertNotEqual(r2.returncode, 0)
        self.assertIn("AUDIT_FINDING_ID_DUPLICATE", r2.stderr)

    def test_test_stale_and_contract_stale_detection(self):
        self._setup_two_modules()
        batch_path = os.path.join(self.d, "batch.json")
        write(batch_path, json.dumps({
            "modules": {
                "m_core": {
                    "score": 92, "grade": "A", "tags": ["clean"], "findings": [],
                    "reviewMeta": {"coverage": "full-module-reviewed", "reviewerMode": "independent", "confidence": "high"},
                },
                "m_ui": {
                    "score": 90, "grade": "A", "tags": ["clean"], "findings": [],
                    "reviewMeta": {"coverage": "scenario-reviewed", "reviewerMode": "independent", "dependsOn": ["m_core:api"]},
                },
            }
        }))
        self.assertEqual(run("apply_audit.py", "--state", self.state, "--batch-file", batch_path).returncode, 0)
        self.assertEqual(self.load()["schemaVersion"], 2)

        # Modify test file only -> m_core becomes test_stale while production code stays fresh
        write(os.path.join(self.d, "tests/test_core.py"), "def test_ok():\n    assert 1 == 1\n")
        scan1 = json.loads(run("scan.py", "--root", self.d, "--state", self.state, "--write").stdout)
        self.assertEqual(scan1["stale"], [])
        self.assertEqual(scan1["test_stale"], ["m_core"])
        q_test = run("query.py", "--state", self.state, "--test-stale", "--format", "ids")
        self.assertEqual(q_test.stdout.strip(), "m_core")

        # Modify upstream m_core -> m_ui becomes contract_stale even though src/ui.py did not change
        write(os.path.join(self.d, "src/core.py"), "def api():\n    return 2\n")
        scan2 = json.loads(run("scan.py", "--root", self.d, "--state", self.state, "--write").stdout)
        self.assertEqual(scan2["stale"], ["m_core"])
        self.assertEqual(scan2["contract_stale"], ["m_ui"])
        q_ext = run("query.py", "--state", self.state, "--needs-audit", "--include-indirect-stale", "--format", "ids")
        self.assertEqual(set(q_ext.stdout.strip().split()), {"m_core", "m_ui"})

    def _reaudit(self, module_id, payload=None):
        if payload is None:
            payload = json.dumps({"score": 92, "grade": "A", "tags": ["clean"], "findings": []})
        result = run("apply_audit.py", "--state", self.state, "--id", module_id, "--json", payload)
        self.assertEqual(result.returncode, 0, result.stderr)

    def _publish_version(self, baseline="none", *flags):
        mode = "full" if baseline == "none" else "incremental"
        return run("version.py", "publish", "--root", self.d, "--mode", mode,
                   "--expected-baseline", baseline, *flags)

    def _assert_publish_rejects_stale_evidence(self, reason, module_id, *flags):
        result = self._publish_version("audit-v0001", *flags)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("stale audit evidence remains: " + reason + ": " + module_id, result.stderr)
        versions = os.path.join(self.d, ".codemap", "versions")
        self.assertFalse(os.path.exists(os.path.join(versions, "audit-v0002")))

    def test_publish_requires_refresh_after_test_evidence_changes(self):
        self._setup_two_modules()
        self._reaudit("m_core")
        self._reaudit("m_ui")
        first = self._publish_version()
        self.assertEqual(first.returncode, 0, first.stderr)

        write(os.path.join(self.d, "tests/test_core.py"), "def test_ok():\n    pass\n")
        scan = json.loads(run("scan.py", "--root", self.d, "--state", self.state).stdout)
        self.assertEqual(scan["stale"], [])
        self.assertFalse(scan["up_to_date"])
        self.assertEqual(scan["extended_needs_audit"], ["m_core"])
        status = json.loads(run("version.py", "status", "--root", self.d).stdout)
        self.assertEqual(status["needsAudit"], ["m_core"])
        self.assertEqual(status["maintenanceLedger"]["auditProgress"]["readyPct"], 50)
        self._assert_publish_rejects_stale_evidence("tests", "m_core", "--allow-incomplete")

        result = run("scan.py", "--root", self.d, "--state", self.state, "--write")
        self.assertEqual(result.returncode, 0, result.stderr)
        self._reaudit("m_core")
        second = self._publish_version("audit-v0001")
        self.assertEqual(second.returncode, 0, second.stderr)
        verify = run("version.py", "verify", "--root", self.d)
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)
        self.assertTrue(json.loads(verify.stdout)["semanticValid"])

    def test_removing_test_mapping_invalidates_review_until_reaudit(self):
        self._setup_two_modules()
        self._reaudit("m_core")
        self._reaudit("m_ui")
        first = self._publish_version()
        self.assertEqual(first.returncode, 0, first.stderr)

        state = self.load()
        core = next(m for m in state["modules"] if m["id"] == "m_core")
        core.pop("tests")
        self.save(state)

        query = run("query.py", "--state", self.state, "--needs-audit", "--include-indirect-stale", "--format", "ids")
        self.assertEqual(query.stdout.strip(), "m_core", query.stderr)
        self._assert_publish_rejects_stale_evidence("tests", "m_core")
        scan = run("scan.py", "--root", self.d, "--state", self.state, "--write")
        self.assertEqual(scan.returncode, 0, scan.stderr)
        self.assertEqual(json.loads(scan.stdout)["test_stale"], ["m_core"])
        core = next(m for m in self.load()["modules"] if m["id"] == "m_core")
        self.assertNotIn("testsHash", core)
        self.assertIn("auditedTestsHash", core)

        payload = {"m_core": {"score": 92, "grade": "A", "tags": ["clean"], "findings": []}}
        batch_path = os.path.join(self.d, ".codemap", "batch.json")
        write(batch_path, json.dumps(payload))
        result = run("apply_audit.py", "--state", self.state, "--batch-file", batch_path)
        self.assertEqual(result.returncode, 0, result.stderr)
        core = next(m for m in self.load()["modules"] if m["id"] == "m_core")
        self.assertNotIn("auditedTestsHash", core)
        second = self._publish_version("audit-v0001")
        self.assertEqual(second.returncode, 0, second.stderr)

    def test_publish_requires_reaudit_of_unchanged_consumer(self):
        self._setup_two_modules()
        self._reaudit("m_core")
        self._reaudit("m_ui")
        first = self._publish_version()
        self.assertEqual(first.returncode, 0, first.stderr)

        write(os.path.join(self.d, "src/core.py"), "def api():\n    return 2\n")
        scan = run("scan.py", "--root", self.d, "--state", self.state, "--write")
        self.assertEqual(scan.returncode, 0, scan.stderr)
        self._reaudit("m_core")
        status = json.loads(run("version.py", "status", "--root", self.d).stdout)
        self.assertEqual(status["needsAudit"], ["m_ui"])
        self.assertEqual(status["contractStale"], ["m_ui"])
        self._assert_publish_rejects_stale_evidence("upstream contracts", "m_ui")
        self._reaudit("m_ui")
        second = self._publish_version("audit-v0001")
        self.assertEqual(second.returncode, 0, second.stderr)

    def test_mixed_v1_and_v2_history_aging_reopen_and_backup_exclusions(self):
        self._setup_two_modules()
        # Publish v0001 under v1 schema (no reviewMeta, no finding.id)
        for mid in ("m_core", "m_ui"):
            payload = json.dumps({"score": 92, "grade": "A", "tags": ["clean"], "findings": []})
            self.assertEqual(run("apply_audit.py", "--state", self.state, "--id", mid, "--json", payload).returncode, 0)
        p1 = run("version.py", "publish", "--root", self.d, "--mode", "full", "--expected-baseline", "none")
        self.assertEqual(p1.returncode, 0, p1.stderr)

        # Backup files and .task-trash must NOT trigger drift
        write(os.path.join(self.d, "AGENTS.md.bak-20261125"), "backup\n")
        write(os.path.join(self.d, ".task-trash/candidates.json"), "{}\n")
        st_clean = json.loads(run("version.py", "status", "--root", self.d).stdout)
        self.assertEqual(st_clean["status"], "UP_TO_DATE")
        self.assertTrue(os.path.isfile(os.path.join(self.d, ".codemap", ".snapshot-cache.json")))

        # Publish v0002 under v2 schema with stable finding.id CORE-001 at line 1
        write(os.path.join(self.d, "src/core.py"), "def api():\n    return 2\n")
        self.assertEqual(run("scan.py", "--root", self.d, "--state", self.state, "--write").returncode, 0)
        v2_payload = json.dumps({
            "score": 68, "grade": "C", "tags": ["legacy"],
            "findings": [{"id": "CORE-001", "sev": "HIGH", "loc": "src/core.py:1", "text": "unsafe fallback"}],
            "reviewMeta": {"coverage": "scenario-reviewed", "reviewerMode": "independent", "notes": "checked api"},
        })
        self.assertEqual(run("apply_audit.py", "--state", self.state, "--id", "m_core", "--json", v2_payload).returncode, 0)
        self._reaudit("m_ui")
        p2 = run("version.py", "publish", "--root", self.d, "--mode", "incremental", "--expected-baseline", "audit-v0001")
        self.assertEqual(p2.returncode, 0, p2.stderr)

        # Publish v0003 where CORE-001 moves from line 1 -> line 15 (must remain persisting, NOT new+resolved)
        write(os.path.join(self.d, "src/core.py"), "\n" * 14 + "def api():\n    return 3\n")
        self.assertEqual(run("scan.py", "--root", self.d, "--state", self.state, "--write").returncode, 0)
        v3_payload = json.dumps({
            "score": 68, "grade": "C", "tags": ["legacy"],
            "findings": [{"id": "CORE-001", "sev": "HIGH", "loc": "src/core.py:15", "text": "unsafe fallback"}],
            "reviewMeta": {"coverage": "scenario-reviewed", "reviewerMode": "independent"},
        })
        self.assertEqual(run("apply_audit.py", "--state", self.state, "--id", "m_core", "--json", v3_payload).returncode, 0)
        self._reaudit("m_ui")
        p3 = run("version.py", "publish", "--root", self.d, "--mode", "incremental", "--expected-baseline", "audit-v0002")
        self.assertEqual(p3.returncode, 0, p3.stderr)
        delta_v3 = self.load()["auditDelta"]
        self.assertEqual(delta_v3["newIssues"], 0)
        self.assertEqual(delta_v3["resolvedIssues"], 0)
        self.assertEqual(delta_v3["persistingIssues"], 1)

        # Verify mixed v1 + v2 history chain passes both integrity and semantic checks
        ver = run("version.py", "verify", "--root", self.d)
        self.assertEqual(ver.returncode, 0, ver.stdout + ver.stderr)
        ver_data = json.loads(ver.stdout)
        self.assertTrue(ver_data["valid"])
        self.assertTrue(ver_data["integrityValid"])
        self.assertTrue(ver_data["semanticValid"])

        # Check aging ledger reports CORE-001 persisting since audit-v0002 (2 versions)
        status = run("version.py", "status", "--root", self.d)
        self.assertEqual(status.returncode, 0, status.stderr)
        ledger = json.loads(status.stdout)["maintenanceLedger"]
        self.assertEqual(ledger["persistentAgingCount"], 1)
        self.assertEqual(ledger["agingIssues"][0]["findingId"], "CORE-001")
        self.assertEqual(ledger["agingIssues"][0]["sinceVersion"], "audit-v0002")
        self.assertEqual(ledger["agingIssues"][0]["ageVersions"], 2)

    def test_render_lifts_legacy_dict_review_coverage_themes(self):
        self._setup_two_modules()
        st = self.load()
        st["reportThemes"] = [
            {"headline": "核心跨模块主题", "body": "保留此条真正主题"},
            {"headline": "Review coverage: m_core", "body": "scenario-reviewed 详细覆盖记录"},
        ]
        self.save(st)
        out_html = os.path.join(self.d, ".codemap", "codemap.html")
        out_md = os.path.join(self.d, ".codemap", "codemap.md")
        r = run("render.py", "--state", self.state, "--template", TEMPLATE,
                "--out-html", out_html, "--out-md", out_md)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(out_md, encoding="utf-8") as handle:
            md = handle.read()
        self.assertIn("核心跨模块主题", md)
        self.assertNotIn("Review coverage: m_core", md)
        self.assertIn("长期维护脉搏", md)
        with open(out_html, encoding="utf-8") as handle:
            html = handle.read()
        self.assertIn("legacyCoverageNote", html)
        self.assertIn("maintenanceLedger", html)


if __name__ == "__main__":
    unittest.main()
