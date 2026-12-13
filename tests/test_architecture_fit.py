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
