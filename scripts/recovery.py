"""显式授权后备份文件型工程，并在独立目录验证恢复。审查和网页不调用此入口。"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def check(ok):
    if not ok:
        raise ValueError("备份、范围或隔离恢复未验证，停止改动")


def inventory(root, source=False, target=None):
    files = {}

    def walk(directory):
        for path in directory.iterdir():
            if source and directory == root and path.name in (".git", ".codemap"):
                continue
            info = path.lstat()
            check(not path.is_symlink() and not getattr(info, "st_file_attributes", 0) &
                  stat.FILE_ATTRIBUTE_REPARSE_POINT)
            rel = path.relative_to(root).as_posix()
            if stat.S_ISDIR(info.st_mode):
                if target:
                    (target / rel).mkdir(mode=0o700)
                walk(path)
            else:
                check(stat.S_ISREG(info.st_mode))
                files[rel] = digest(path)
                if target:
                    shutil.copy2(path, target / rel)
    walk(root)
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


def prepare(root, folder, config, data, script):
    root, folder, script = (Path(p).resolve() for p in (root, folder, script))
    check(root.is_dir() and not folder.is_relative_to(root) and not script.is_relative_to(root)
          and script.is_file() and script.suffix == ".py")
    folder.mkdir(mode=0o700)
    backup, trial = folder / "snapshot", folder / "trial"
    backup.mkdir(mode=0o700)
    trial.mkdir(mode=0o700)
    files = inventory(root, source=True, target=backup)
    fingerprint = scope(files, config, data)
    check(inventory(backup, target=trial) == files == inventory(trial))
    # 只运行操作者独立核准的外部脚本，不从报告或项目读取命令。
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG") if k in os.environ}
    proof = digest(script)
    run = subprocess.run([sys.executable, "-I", "-B", str(script)], cwd=trial, env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         timeout=300)
    check(run.returncode == 0 and {b"DATA_OK", b"CORE_OK"} <= set(run.stdout.splitlines())
          and digest(script) == proof and inventory(backup) == files == inventory(root, source=True))
    receipt = dict(time=datetime.now(timezone.utc).isoformat(), root=str(root), location=str(backup),
                   config=config, data=data, manifest=files, fingerprint=fingerprint, checkScript=proof,
                   restore="先保护新增数据，核对清单，按原相对路径恢复受影响文件，核对数据并复测核心流程。",
                   verified=True)
    with (folder / "verified.json").open("x", encoding="utf8") as f:
        json.dump(receipt, f, ensure_ascii=False)
    return fingerprint


def verified(root, path):
    check(path)
    root, receipt = Path(root).resolve(), Path(path).resolve()
    check(receipt.name == "verified.json" and not receipt.is_relative_to(root))
    row = json.loads(receipt.read_text(encoding="utf8"))
    backup = receipt.parent / "snapshot"
    check(row["verified"] is True and row["time"] and row["restore"] and row["checkScript"]
          and str(root) == row["root"] and str(backup.resolve()) == row["location"])
    files = inventory(root, source=True)
    check(files == row["manifest"] == inventory(backup)
          and scope(files, row["config"], row["data"]) == row["fingerprint"])
    return digest(receipt)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "out", "check-script"):
        parser.add_argument("--" + name, required=True)
    for name in ("config", "data"):
        parser.add_argument("--" + name, action="append", required=True,
                            help="备份内相对文件路径，可重复；确无此类文件才填 -")
    args = parser.parse_args()
    try:
        prepare(args.root, args.out, args.config, args.data, args.check_script)
    except (ValueError, OSError, subprocess.SubprocessError):
        sys.exit("备份或隔离恢复验证失败，停止改动。")
    print("隔离恢复与核心流程已验证。仅在受保护位置保存 verified.json。")
