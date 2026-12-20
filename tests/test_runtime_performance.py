"""运行性能的隔离合成数据和算术边界。"""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from runtime_performance import project


def workload(inventory=10, issue=None):
    context = dict(device="隔离构造设备", data="模拟存档", workload=f"启动 ×1、切图 ×4、背包 ×{inventory}",
                   cache="固定缓存状态", load="单人回放")
    counts = (1, 4, inventory)
    data = dict(mode="simulated", scope="workload", entry="启动到可操作", result="完成切图与背包交互",
                coverage="隔离合成样本，仅供回归", frequencySource="隔离场景指定次数", rows=[])
    for name, spans_key, timings in (
            ("before", "beforeSpans", (3000, 1000, 100)),
            ("after", "afterSpans", (2400, 700, 120))):
        previous = 0
        for i, (operation, count, duration) in enumerate(zip(("启动", "切图", "背包"), counts, timings)):
            if name == "before":
                data["rows"].append(dict(id=str(i), scenario="游戏会话", operation=operation,
                                         module=operation, count=count,
                                         evidence="隔离构造区间", issues=[issue] if issue else []))
            spans = [[previous + j * duration, previous + (j + 1) * duration] for j in range(count)]
            data["rows"][i][spans_key] = [deepcopy(spans) for _ in range(3)]
            previous += count * duration
        data[name] = dict(revision=f"隔离-{name}", source="离线构造输入",
                          context=dict(context), samplesMs=[previous] * 3)
    return data


class RuntimePerformanceTests(unittest.TestCase):
    def test_weighted_reduction_and_high_frequency_regression(self):
        result = project(workload())
        self.assertEqual((result["before"]["mean"], result["after"]["mean"]), (8000, 6400))
        self.assertEqual(result["reductionPct"], 20)
        self.assertTrue(result["lines"][0].startswith("合成演示"))
        self.assertEqual([r["contributionPp"] for r in result["rows"]], [7.5, 15, -2.5])
        self.assertEqual(result["unexplainedMs"], 0)
        self.assertEqual(project(workload(100))["status"], "耗时增加")

    def test_unexplained_availability_zero_and_context(self):
        data = workload()
        data["rows"] = data["rows"][1:]
        self.assertEqual(project(data)["unexplainedMs"], 600)
        data["rows"] = []
        data["after"]["context"]["cache"] = "不同缓存"
        self.assertEqual(project(data)["status"], "不可比")
        self.assertIsNone(project(data)["reductionPct"])
        data["after"]["context"] = dict(data["before"]["context"])
        data["before"]["samplesMs"] = [0, 0, 0]
        self.assertIsNone(project(data)["reductionPct"])
        data["before"]["samplesMs"] = [5e-324, 5e-324]
        with self.assertRaisesRegex(ValueError, "无法表示百分比"):
            project(data)
        data.pop("after")
        data["reason"] = "待复测"
        result = project(data)
        self.assertEqual(result["status"], "未测")
        self.assertIsNone(result["after"])

    def test_overlapping_parallel_and_outer_sample_variability(self):
        data = workload()
        data["rows"][1]["beforeSpans"][0][0][0] = 2999
        with self.assertRaisesRegex(ValueError, "重叠"):
            project(data)
        data["rows"] = []
        data["after"]["samplesMs"] = [5100, 6400, 8700]
        result = project(data)
        self.assertIn("观测范围重叠", result["status"])
        self.assertEqual(result["after"]["n"], 3)
        self.assertEqual(result["after"]["high"], 8700)

    def test_estimates_and_unknown_issue_keys(self):
        data = workload(issue="missing")
        with self.assertRaisesRegex(ValueError, "未知问题"):
            project(data, set())
        data.update(mode="estimate", assumptions="固定回放频次，按历史数据估算等待")
        self.assertTrue(project(data)["lines"][0].startswith("评估估算"))
        data.update(scope="project")
        with self.assertRaisesRegex(ValueError, "限指定工作负载"):
            project(data)

    def test_measured_requires_repeats_and_uses_its_own_label(self):
        data = workload()
        data["mode"] = "measured"
        self.assertTrue(project(data)["lines"][0].startswith("重复实测"))
        data["after"]["samplesMs"] = [6400]
        with self.assertRaisesRegex(ValueError, "实测每侧至少两次"):
            project(data)
