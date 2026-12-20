"""显式授权后备份文件型工程，并在独立目录验证恢复。审查和网页不调用此入口。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

# 根目录默认排除版本库、审查目录及明确可再生的本地缓存/构建输出（若 --config/--data 显式指向则不排除）。
DEFAULT_EXCLUDED_DIRS = (
    ".git",
    ".codemap",
    ".godot",
    ".import",
    "build",
    "__pycache__",
    ".pytest_cache",
    "node_modules",
    ".venv",
    "venv",
)
IO_WORKERS = max(4, min(12, os.cpu_count() or 4))


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_and_digest(src, dst):
    h = hashlib.sha256()
    with src.open("rb") as r, dst.open("wb") as w:
        for chunk in iter(lambda: r.read(1024 * 1024), b""):
            h.update(chunk)
            w.write(chunk)
    shutil.copystat(src, dst, follow_symlinks=False)
    return h.hexdigest()


def check(ok):
    if not ok:
        raise ValueError("备份、范围或隔离恢复未验证，停止改动")


def effective_excluded_dirs(config, data):
    pinned = set()
    for group in (config, data):
        if isinstance(group, list) and group != ["-"]:
            for rel in group:
                if isinstance(rel, str) and rel:
                    pinned.add(rel.split("/", 1)[0])
    return sorted(d for d in DEFAULT_EXCLUDED_DIRS if d not in pinned)


def _scan_entries(root, excluded_top=()):
    """收集普通文件列表并确保无符号链接/重解析点。"""
    excluded = set(excluded_top)
    dirs = []
    entries = []

    def walk(directory):
        for path in sorted(directory.iterdir(), key=lambda p: p.name):
            if directory == root and path.name in excluded:
                continue
            info = path.lstat()
            check(
                not path.is_symlink()
                and not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            )
            rel = path.relative_to(root).as_posix()
            if stat.S_ISDIR(info.st_mode):
                dirs.append(rel)
                walk(path)
            else:
                check(stat.S_ISREG(info.st_mode))
                entries.append((rel, path))

    walk(root)
    check(entries)
    return dirs, entries


def _load_reuse_index(reuse_from, root):
    if not reuse_from:
        return None, {}
    receipt = Path(reuse_from).resolve()
    check(receipt.is_file() and receipt.name == "verified.json" and not receipt.is_relative_to(root))
    row = json.loads(receipt.read_text(encoding="utf8"))
    prev_backup = receipt.parent / "snapshot"
    check(row.get("verified") is True and prev_backup.is_dir() and not prev_backup.is_relative_to(root))
    return prev_backup.resolve(), row.get("manifest") or {}


def inventory(root, source=False, target=None, excluded_top=None, reuse_backup=None, reuse_manifest=None):
    top_excl = (
        excluded_top
        if excluded_top is not None
        else (DEFAULT_EXCLUDED_DIRS if source else ())
    )
    dirs, entries = _scan_entries(root, top_excl)
    if target:
        for rel in dirs:
            (target / rel).mkdir(mode=0o700, exist_ok=True)

    reuse_map = reuse_manifest or {}

    def process_one(item):
        rel, src = item
        if not target:
            return rel, digest(src)
        dst = target / rel
        if reuse_backup is not None and rel in reuse_map:
            h_src = digest(src)
            prev_file = reuse_backup / rel
            if h_src == reuse_map[rel] and prev_file.is_file():
                try:
                    if digest(prev_file) == h_src:
                        os.link(prev_file, dst)
                        return rel, h_src
                except OSError:
                    pass
        return rel, copy_and_digest(src, dst)

    files = {}
    with ThreadPoolExecutor(max_workers=IO_WORKERS) as pool:
        for rel, h in pool.map(process_one, entries):
            files[rel] = h
    check(files)
    return files


def scope(files, config, data):
    for group in (config, data):
        check(isinstance(group, list) and group)
        if group == ["-"]:
            continue
        for key in group:
            check(isinstance(key, str) and key in files)
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def prepare(root, folder, config, data, script, reuse_from=None):
    root, folder, script = (Path(p).resolve() for p in (root, folder, script))
    check(
        root.is_dir()
        and not folder.is_relative_to(root)
        and not script.is_relative_to(root)
        and script.is_file()
        and script.suffix == ".py"
    )
    excluded = effective_excluded_dirs(config, data)
    reuse_backup, reuse_manifest = _load_reuse_index(reuse_from, root)

    folder.mkdir(mode=0o700)
    backup, trial = folder / "snapshot", folder / "trial"
    backup.mkdir(mode=0o700)
    trial.mkdir(mode=0o700)

    files = inventory(
        root,
        source=True,
        target=backup,
        excluded_top=excluded,
        reuse_backup=reuse_backup,
        reuse_manifest=reuse_manifest,
    )
    fingerprint = scope(files, config, data)
    # 从主快照流式复制到独立 trial 副本并双向核验字节哈希一致
    check(inventory(backup, target=trial) == files)

    # 只运行操作者独立核准的外部脚本，不从报告或项目读取命令。
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG") if k in os.environ}
    proof = digest(script)
    run = subprocess.run(
        [sys.executable, "-I", "-B", str(script)],
        cwd=trial,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=300,
    )
    check(
        run.returncode == 0
        and {b"DATA_OK", b"CORE_OK"} <= set(run.stdout.splitlines())
        and digest(script) == proof
        and inventory(backup) == files == inventory(root, source=True, excluded_top=excluded)
    )
    receipt = dict(
        time=datetime.now(timezone.utc).isoformat(),
        root=str(root),
        location=str(backup),
        config=config,
        data=data,
        excludedDirs=excluded,
        manifest=files,
        fingerprint=fingerprint,
        checkScript=proof,
        restore="先保护新增数据，核对清单，按原相对路径恢复受影响文件，核对数据并复测核心流程。",
        verified=True,
    )
    with (folder / "verified.json").open("x", encoding="utf8") as f:
        json.dump(receipt, f, ensure_ascii=False)
    return fingerprint


def verified(root, path):
    check(path)
    root, receipt = Path(root).resolve(), Path(path).resolve()
    check(receipt.name == "verified.json" and not receipt.is_relative_to(root))
    row = json.loads(receipt.read_text(encoding="utf8"))
    backup = receipt.parent / "snapshot"
    check(
        row["verified"] is True
        and row["time"]
        and row["restore"]
        and row["checkScript"]
        and str(root) == row["root"]
        and str(backup.resolve()) == row["location"]
    )
    excluded = row.get("excludedDirs")
    if excluded is None:
        excluded = [".git", ".codemap"]
    files = inventory(root, source=True, excluded_top=excluded)
    check(
        files == row["manifest"] == inventory(backup)
        and scope(files, row["config"], row["data"]) == row["fingerprint"]
    )
    return digest(receipt)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "out", "check-script"):
        parser.add_argument("--" + name, required=True)
    for name in ("config", "data"):
        parser.add_argument(
            "--" + name,
            action="append",
            required=True,
            help="备份内相对文件路径，可重复；确无此类文件才填 -",
        )
    parser.add_argument(
        "--reuse-from",
        help="可选：前一次已校验的 verified.json，用于对同盘未变动文件从只读旧快照硬链接复用（绝不链接源目录）",
    )
    args = parser.parse_args()
    try:
        prepare(args.root, args.out, args.config, args.data, args.check_script, reuse_from=args.reuse_from)
    except (ValueError, OSError, subprocess.SubprocessError):
        sys.exit("备份或隔离恢复验证失败，停止改动。")
    print("隔离恢复与核心流程已验证。仅在受保护位置保存 verified.json。")
