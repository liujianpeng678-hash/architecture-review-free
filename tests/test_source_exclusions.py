"""项目快照排除边界：真实CLI版本链与文件读取范围。"""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import test_scripts as fixtures

sys.path.insert(0, fixtures.SCRIPTS)
import version

class TestSourceExclusions(fixtures.Base):
    _prepare = fixtures.TestVersioning._prepare
    _publish = fixtures.TestVersioning._publish
    _audit_current_source = fixtures.TestVersioning._audit_current_source

    def test_default_keeps_prior_scope(self):
        self.assertEqual(version.project_snapshot_excludes({"meta": {}}), set())
        self.assertEqual(version.project_snapshot_excludes({}), set())

    def test_invalid_paths_and_empty_reasons_fail_closed(self):
        for bad in ["", ".", "..", "../secret", "src/../secret", "/root", "C:/private", "C:private", "//host/share", "src/*", "src/", "src//file", "./src", "src/./file", "a?b", "x\x00y"]:
            with self.subTest(path=bad), self.assertRaises(SystemExit):
                version.project_snapshot_excludes({"meta":{"sourceSnapshotExcludes":[{"path":bad,"reason":"测试"}]}})
        for bad in ["runtime", {}, None, [{"path":"runtime","reason":" "}], [{"path":False,"reason":"测试"}]]:
            with self.subTest(config=bad), self.assertRaises(SystemExit):
                version.project_snapshot_excludes({"meta":{"sourceSnapshotExcludes":bad}})

    def test_excluded_directory_is_not_read_and_launch_script_stays(self):
        fixtures.write(os.path.join(self.d,"runtime/private/database.json"), "private-test-fixture")
        fixtures.write(os.path.join(self.d,"data/live-db/active.ibd"), "database-test-fixture")
        fixtures.write(os.path.join(self.d,".work/installation/launcher.cjs"), "exports.start = () => 1;")
        policy={"meta":{"sourceSnapshotExcludes":[{"path":"runtime","reason":"运行库与私密配置"},{"path":"data/live-db","reason":"活跃数据库"}]}}
        original=version.sha256_file
        def guarded(path):
            rel=Path(path).relative_to(self.d).as_posix()
            self.assertFalse(rel.startswith(("runtime/","data/live-db/")), "不得读取排除文件")
            return original(path)
        with patch.object(version,"sha256_file",side_effect=guarded):
            snap=version.collect_source_snapshot(self.d, exact_excludes=version.project_snapshot_excludes(policy))
        self.assertIn(".work/installation/launcher.cjs", [f["path"] for f in snap["files"]])
        self.assertEqual(snap["fileCount"],1)

    def test_publish_verify_excluded_drift_and_source_drift(self):
        self._prepare()
        state=self.load()
        state["meta"]["sourceSnapshotExcludes"]=[{"path":"runtime","reason":"运行库／私密配置"},{"path":"data/live-db","reason":"数据库独立备份"}]
        self.save(state)
        fixtures.write(os.path.join(self.d,"runtime/private/custom-secret.json"),"test-fixture-only")
        fixtures.write(os.path.join(self.d,"data/live-db/active.ibd"),"v1")
        first=self._publish("--mode","full","--expected-baseline","none")
        self.assertEqual(first.returncode,0,first.stderr)
        manifest=Path(self.d,".codemap/versions/audit-v0001/manifest.json")
        original=manifest.read_bytes()
        snapshot=json.loads(Path(self.d,".codemap/versions/audit-v0001/source-snapshot.json").read_text())
        self.assertFalse(any(f["path"].startswith(("runtime/","data/live-db/")) for f in snapshot["files"]))
        fixtures.write(os.path.join(self.d,"data/live-db/active.ibd"),"v2")
        no_delta=self._publish()
        self.assertEqual(no_delta.returncode,0,no_delta.stderr)
        self.assertIn("NO_DELTA",no_delta.stdout)
        fixtures.write(os.path.join(self.d,"src/a.py"),"x = 2\n")
        status=fixtures.run("version.py","status","--root",self.d)
        self.assertEqual(status.returncode,0,status.stderr)
        self.assertIn("NEEDS_INCREMENTAL_AUDIT",status.stdout)
        self._audit_current_source()
        second=self._publish("--mode","incremental","--expected-baseline","audit-v0001")
        self.assertEqual(second.returncode,0,second.stderr)
        self.assertEqual(original,manifest.read_bytes())
        verify=fixtures.run("version.py","verify","--root",self.d)
        self.assertEqual(verify.returncode,0,verify.stderr)
        result=json.loads(verify.stdout)
        self.assertTrue(result["integrityValid"])
        self.assertTrue(result["semanticValid"])

    def test_policy_change_is_retained_scope_delta(self):
        self._prepare()
        first=self._publish("--mode","full")
        self.assertEqual(first.returncode,0,first.stderr)
        state=self.load()
        state["meta"]["sourceSnapshotExcludes"]=[{"path":"runtime","reason":"本机安装包，不属业务源码"}]
        self.save(state)
        second=self._publish("--mode","incremental","--expected-baseline","audit-v0001")
        self.assertEqual(second.returncode,0,second.stderr)
        self.assertEqual(json.loads(second.stdout)["version"],"audit-v0002")
        verified=fixtures.run("version.py","verify","--root",self.d)
        self.assertEqual(verified.returncode,0,verified.stderr)

if __name__ == "__main__":
    unittest.main()
