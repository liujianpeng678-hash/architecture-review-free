"""路径映射语义等价与避免精确文件列表的逐对通配；不放宽发布门禁。"""
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import version


def original_mapping(paths, state):
    mapped, unmapped = {}, []
    for path in paths:
        owners = []
        for module in state.get("modules", []):
            patterns = module.get("paths") or []
            if isinstance(patterns, str):
                patterns = [patterns]
            if any(version.glob_matches(path, pattern) for pattern in patterns):
                owners.append(module.get("id"))
        if owners:
            mapped[path] = owners
        else:
            unmapped.append(path)
    return mapped, sorted(unmapped)


class PathMappingTests(unittest.TestCase):
    def test_suffix_glob_unicode_overlap_order_and_normalization(self):
        state = {"modules": [
            {"id": "later", "paths": ["src/a.cpp", "a.cpp", "资源/怪物.json"]},
            {"id": "first", "paths": ["**/*.cpp", "src/[ab].h", "x?.txt"]},
            {"id": "both", "paths": "src/a.cpp"},
            {"id": "empty", "paths": []},
            {"id": "duplicate-id", "paths": ["a.cpp"]},
            {"id": "duplicate-id", "paths": ["a.cpp"]},
        ]}
        paths = ["src/a.cpp", "backup/src/a.cpp", "a.cpp", r".\src\a.cpp",
                 "src/a.h", "src/b.h", "src/c.h", "nested/a.cpp",
                 "资源/怪物.json", "backup/资源/怪物.json", "x1.txt",
                 "unknown.txt", "unknown.txt", "src//a.cpp"]
        self.assertEqual(original_mapping(paths, state),
                         version.map_changed_files_to_modules(paths, state))

    def test_exact_lists_do_not_call_glob_matcher(self):
        state = {"modules": [{"id": str(i), "paths": [f"src/{i}/{j}.cpp" for j in range(100)]}
                             for i in range(10)]}
        paths = [f"src/{i}/50.cpp" for i in range(10)] + ["backup/src/1/50.cpp", "missing"]
        expected = original_mapping(paths, state)
        with patch.object(version, "glob_matches", wraps=version.glob_matches) as matcher:
            self.assertEqual(expected, version.map_changed_files_to_modules(paths, state))
            self.assertEqual(0, matcher.call_count)

    def test_empty_pattern_keeps_original_rejection(self):
        for patterns in [[""], ["", "src/a"]]:
            state = {"modules": [{"id": "bad", "paths": patterns}]}
            with self.assertRaises(ValueError):
                original_mapping(["src/a"], state)
            with self.assertRaises(ValueError):
                version.map_changed_files_to_modules(["src/a"], state)
        state = {"modules": [{"id": "ok", "paths": ["src/a", ""]}]}
        self.assertEqual(original_mapping(["src/a"], state),
                         version.map_changed_files_to_modules(["src/a"], state))

    def test_glob_only_and_empty_inputs(self):
        state = {"modules": [{"id": "m", "paths": ["**/*.py", "*.js", "data/?.json"]}]}
        for paths in [[], ["x.py", "a/b.py", "a.js", "data/a.json", "data/aa.json"]]:
            self.assertEqual(original_mapping(paths, state),
                             version.map_changed_files_to_modules(paths, state))


if __name__ == "__main__":
    unittest.main()
