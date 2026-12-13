"""四段视图必须保持全量证据、原评分和跨版隔离。"""
import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from audit_contract import stable_json_hash
from reader import project, skills, source, validate
from ledger import issue_records
from test_scripts import Base, run


class ReaderTests(Base):
    def packet(self):
        mods = [{"id": k, "label": k, "band": "core", "deps": ["b"] if k == "a" else [],
                 "contentHash": k, "paths": [k + ".py"]} for k in "abc"]
        state = {"modules": mods, "bands": [{"id": "core"}]}
        marks = {k: dict(status="unknown", peers=[], reason="未核实", evidence="未见测试",
                         test="移除再恢复", impact="待验证") for k in "abc"}
        marks["a"].update(status="joint", peers=["c"], evidence="a.py:1", reason="共用状态")
        return state, dict(source=source(state), skills=stable_json_hash(skills()),
                           summary="输入", goal="输出", flows=[], plans={}, detach=marks)

    def test_atomic_coverage_even_for_unscored_modules(self):
        state, packet = self.packet()
        self.save(state)
        before = Path(self.state).read_bytes()
        for peers in [["a"], ["c", "c"], ["x"], []]:
            bad = copy.deepcopy(packet)
            bad["detach"]["a"]["peers"] = peers
            result = run("apply_audit.py", "--state", self.state, "--batch-json",
                         json.dumps({"modules": {}, "reader": bad}))
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(before, Path(self.state).read_bytes())
        with self.assertRaises(ValueError):
            validate(state, packet, writing=True)
        packet["fit"] = dict(basis="unknown", extent="待验证", action="核实入口", cost="待评估",
                             confidence="缺部署证据", reason="证据不足", acceptance="复核入口",
                             choices=[], signals={k: dict(value="unknown", evidence="尚未核实")
                             for k in "simple domains replace extend scale ops".split()})
        validate(state, packet, writing=True)
        state["reader"] = packet
        view = project(state, None)
        self.assertEqual(len(view["marks"]), 3)
        self.assertEqual(view["marks"]["a"]["association"], "c")
        self.assertEqual(view["marks"]["b"]["association"], "待验证")
        del packet["detach"]["b"]
        with self.assertRaises(ValueError):
            validate(state, packet)

    def test_priority_is_independent_of_full_scope_and_module_score(self):
        state, packet = self.packet()
        m = state["modules"][0]
        m.update(auditedHash="a", score=51, grade="D", findings=[
            dict(sev=s, id=str(i), loc="a.py:2", text=str(i))
            for i, s in enumerate(["MED", "LOW", "HIGH", "MED", "LOW"])])
        state["architectureDimensions"] = [dict(id="contract", status="warning",
            evidence=["a.py:4"], summary="契约待核", relatedModules=["a"])]
        packet["source"] = source(state)
        for i, key in enumerate(issue_records(state)):
            packet["plans"][key] = dict(feature=str(i), problem="触发", impact="后果", proof="a.py:2",
                relevance=3 if i in (0, 3) else 1, harm=2, cost=1 if i==3 else 2,
                scene="起点", target="终点", tradeoff="额外读取", scope="a", rollback="撤销读取",
                stages=[dict(action=k, before="丢失", after="恢复", effect="完整") for k in ["读", "重试"]],
                steps=["读取"], checks=["数据完整"])
        state["reader"] = packet
        issues = project(state, None)["issues"]
        self.assertEqual(len(issues), 6)
        self.assertEqual(len([r for r in issues if r["severity"] != "LOW"]), 4)
        self.assertEqual([r["name"] for r in issues[:2]], ["3", "0"])
        m["contentHash"] = "changed"
        updated = project(state, None)
        self.assertTrue(all(r["gap"] for r in updated["issues"]))
        self.assertEqual(updated["marks"]["a"]["association"], "待验证")
        self.assertEqual(updated["freshness"]["a"], "已过期")
