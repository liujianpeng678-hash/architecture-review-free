"""新旧报告的阶段匹配与恢复前置条件。"""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from architecture_fit import AXES, candidates, project_fit
from recovery import prepare, verified


class FitTests(unittest.TestCase):
    def test_combination_and_unknown(self):
        signals = {k: dict(value="unknown", evidence="缺证") for k in AXES}
        for key in ("domains", "replace", "scale"):
            signals[key].update(value="yes", evidence="明确需求")
        self.assertEqual(candidates(signals), {"modules", "ports"})
        fit = dict(basis="requirements", extent="局部调整", action="先隔离转换",
                   choices=["modules", "ports"], reason="独立变化", cost="多维护适配器",
                   confidence="只有需求", acceptance="替换后复测", signals=signals,
                   nodes=[dict(name="读取", role="转换", change="拟建")])
        self.assertIsNone(project_fit(None, []))
        self.assertIn("六边形接口", project_fit(fit, [])["title"])
        with self.assertRaises(ValueError):
            project_fit(dict(fit, current="已上线"), [])
        with self.assertRaises(ValueError):
            project_fit(dict(fit, choices=["services"]), [])
        for key in ("ops", "simple", "extend"):
            signals[key]["value"] = "yes"
        self.assertEqual(candidates(signals), {"layers", "modules", "ports", "plugins", "services"})

    def test_actual_restore_and_changed_worktree(self):
        with tempfile.TemporaryDirectory() as d:
            root, out = Path(d) / "app", Path(d) / "verified"
            root.mkdir()
            for key, data in {"cfg": "2", "rows": "5", "new.py": "result = 2+5"}.items():
                (root / key).write_text(data)
            script = Path(d) / "trusted.py"
            script.write_text('print("CORE_OK")')
            with self.assertRaises(ValueError):
                prepare(root, Path(d) / "failed", ["cfg"], ["rows"], script)
            self.assertFalse((Path(d) / "failed/verified.json").exists())
            script.write_text('from pathlib import Path\nimport runpy\n'
                              'assert Path("rows").read_text()=="5"\nprint("DATA_OK")\n'
                              'assert runpy.run_path("new.py")["result"]==int(Path("cfg").read_text())+5\n'
                              'print("CORE_OK")')
            prepare(root, out, ["cfg"], ["rows"], script)
            record = out / "verified.json"
            self.assertTrue(verified(root, record))
            (root / "new.py").write_text("changed")
            with self.assertRaises(ValueError):
                verified(root, record)
            (root / "new.py").write_text("result = 2+5")
            (out / "snapshot/rows").write_text("6")
            with self.assertRaises(ValueError):
                verified(root, record)

    def test_recovery_excludes_regenerable_caches_and_reuses_prev_snapshot_safely(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "app"
            out1, out2 = Path(d) / "v1", Path(d) / "v2"
            root.mkdir()
            (root / ".godot").mkdir()
            (root / ".godot/cache.bin").write_text("regenerable")
            (root / "build").mkdir()
            (root / "build/out.pck").write_text("artifact")
            (root / "cfg").write_text("2")
            (root / "rows").write_text("5")
            (root / "asset.bin").write_text("unchanged-heavy-asset")
            script = Path(d) / "trusted.py"
            script.write_text(
                'from pathlib import Path\n'
                'assert Path("rows").read_text()=="5"\n'
                'assert not Path(".godot").exists() and not Path("build").exists()\n'
                'print("DATA_OK")\nprint("CORE_OK")\n'
            )
            prepare(root, out1, ["cfg"], ["rows"], script)
            rec1 = out1 / "verified.json"
            self.assertTrue(verified(root, rec1))
            # 改写一个源码文件，再用 reuse_from 建第 2 份快照：未变资产隔离复用且源码独立落盘
            (root / "cfg").write_text("3")
            prepare(root, out2, ["cfg"], ["rows"], script, reuse_from=rec1)
            rec2 = out2 / "verified.json"
            self.assertTrue(verified(root, rec2))
            # 确认主备份与源工程完全物理隔离：改坏源工程资产绝不污染任何快照
            (root / "asset.bin").write_text("corrupted-in-root")
            self.assertEqual((out1 / "snapshot/asset.bin").read_text(), "unchanged-heavy-asset")
            self.assertEqual((out2 / "snapshot/asset.bin").read_text(), "unchanged-heavy-asset")
            with self.assertRaises(ValueError):
                verified(root, rec2)
