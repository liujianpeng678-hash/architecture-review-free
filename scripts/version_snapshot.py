#!/usr/bin/env python3
"""Source snapshot collection, atomic JSON helpers, and version index utilities."""

import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from audit_contract import (
    AuditContractError,
    AuditSchemaRegistry,
    STATE_SCHEMA_VERSION,
    format_contract_error,
)

SCHEMA_VERSION = STATE_SCHEMA_VERSION
SNAPSHOT_CACHE_SCHEMA = 1
VERSION_RE = re.compile(r"^audit-v(\d{4})$")

SOURCE_EXCLUDES = (
    "/.codemap/", "/.git/", "/.svn/", "/.hg/", "/.idea/", "/.vs/",
    "/.codegraph/", "/.codex-tmp/", "/.codex-local-history/", "/.task-trash/",
    "/node_modules/", "/vendor/", "/third_party/", "/external/",
    "/.venv/", "/venv/", "/__pycache__/", "/.pytest_cache/",
    "/dist/", "/build/", "/out/", "/output/", "/target/", "/bin/",
    "/obj/", "/coverage/", "/.next/", "/.nuxt/", "/.godot/",
    "/library/", "/temp/", "/logs/", "/qa_screenshots/",
)
SOURCE_FILE_EXCLUDES = (
    ".pyc", ".pyo", ".tmp", ".temp", ".log", ".cache", ".swp", ".swo",
    ".ds_store", "thumbs.db", ".bak", "~",
)
SENSITIVE_NAMES = {
    ".env", ".env.local", ".env.production", ".env.development",
    "credentials.json", "service-account.json", "id_rsa", "id_ed25519",
}
SENSITIVE_SUFFIXES = {".pem", ".p12", ".pfx", ".key"}


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")


def fail(message):
    raise SystemExit("version: ERROR — " + message)


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json(path, value):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(value, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")


def write_json_atomic(path, value):
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-index-", suffix=".json", dir=os.path.dirname(path))
    os.close(fd)
    try:
        write_json(tmp, value)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def stable_json_hash(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def architecture_state_view(state):
    """Drop volatile scan/render metadata before deciding whether an audit changed."""
    meta = dict(state.get("meta") or {})
    for key in ("generatedAt", "rev", "tracked_loc", "tracked_files", "locLine"):
        meta.pop(key, None)
    return {
        "meta": meta,
        "excludes": state.get("excludes", []),
        "bands": state.get("bands", []),
        "spine": state.get("spine", []),
        "reader": state.get("reader"),
        "reportThemes": state.get("reportThemes", []),
        "architectureLenses": state.get("architectureLenses", []),
        "architectureDimensions": state.get("architectureDimensions", []),
        "modules": state.get("modules", []),
    }


def normalize_rel(path):
    value = str(path).replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return value.lstrip("/")


def is_sensitive(name):
    low = name.lower()
    return low in SENSITIVE_NAMES or any(low.endswith(s) for s in SENSITIVE_SUFFIXES)


def path_excluded(rel, is_dir=False, exact_excludes=None):
    rel = normalize_rel(rel)
    low = "/" + rel.lower().strip("/") + ("/" if is_dir else "")
    if any(token in low for token in SOURCE_EXCLUDES):
        return True
    if not is_dir:
        base = os.path.basename(rel).lower()
        if any(base.endswith(token) for token in SOURCE_FILE_EXCLUDES) or ".bak-" in base:
            return True
    return rel in (exact_excludes or set())


def snapshot_fingerprint(entries):
    rows = ["{}:{}:{}".format(e["path"], e["size"], e["sha256"]) for e in entries]
    return hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()


def _snapshot_cache_path(codemap):
    if codemap and os.path.isdir(codemap):
        return os.path.join(codemap, ".snapshot-cache.json")
    return None


def _load_snapshot_cache(cache_path):
    if not cache_path or not os.path.isfile(cache_path):
        return {}
    try:
        data = read_json(cache_path)
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(data, dict) or data.get("schema") != SNAPSHOT_CACHE_SCHEMA:
        return {}
    files = data.get("files")
    return files if isinstance(files, dict) else {}


def _save_snapshot_cache(cache_path, entries_map):
    if not cache_path or not os.path.isdir(os.path.dirname(cache_path)):
        return
    try:
        write_json_atomic(cache_path, {
            "schema": SNAPSHOT_CACHE_SCHEMA,
            "files": entries_map,
        })
    except OSError:
        pass


def collect_source_snapshot(root, previous=None, exact_excludes=None,
                            cache_path=None, use_cache=True):
    root = os.path.realpath(root)
    previous_by_path = {e["path"]: e for e in (previous or {}).get("files", [])}
    disk_cache = _load_snapshot_cache(cache_path) if (use_cache and cache_path) else {}
    next_cache = {}
    exact_excludes = {normalize_rel(p) for p in (exact_excludes or set())}
    entries = []
    sensitive_skipped = []
    unreadable = []

    def record_walk_error(error):
        unreadable.append({"path": normalize_rel(os.path.relpath(error.filename, root)),
                           "error": str(error)})

    for current, dirs, files in os.walk(root, topdown=True, onerror=record_walk_error, followlinks=False):
        kept = []
        for d in dirs:
            full = os.path.join(current, d)
            rel = normalize_rel(os.path.relpath(full, root))
            if os.path.islink(full) or path_excluded(rel, True, exact_excludes):
                continue
            kept.append(d)
        dirs[:] = kept

        for name in files:
            full = os.path.join(current, name)
            rel = normalize_rel(os.path.relpath(full, root))
            if os.path.islink(full) or path_excluded(rel, False, exact_excludes):
                continue
            if is_sensitive(name):
                sensitive_skipped.append(rel)
                continue
            try:
                st = os.stat(full)
                old = previous_by_path.get(rel)
                cached = disk_cache.get(rel) if use_cache else None
                if use_cache and old and old.get("size") == st.st_size and old.get("mtimeNs") == st.st_mtime_ns:
                    digest = old["sha256"]
                elif (isinstance(cached, dict)
                      and cached.get("size") == st.st_size
                      and cached.get("mtimeNs") == st.st_mtime_ns
                      and isinstance(cached.get("sha256"), str)):
                    digest = cached["sha256"]
                else:
                    digest = sha256_file(full)
                entries.append({
                    "path": rel,
                    "size": st.st_size,
                    "mtimeNs": st.st_mtime_ns,
                    "sha256": digest,
                })
                if use_cache and cache_path:
                    next_cache[rel] = {
                        "size": st.st_size,
                        "mtimeNs": st.st_mtime_ns,
                        "sha256": digest,
                    }
            except OSError as exc:
                unreadable.append({"path": rel, "error": str(exc)})

    if use_cache and cache_path and next_cache != disk_cache:
        _save_snapshot_cache(cache_path, next_cache)

    entries.sort(key=lambda e: e["path"])
    return {
        "schemaVersion": SCHEMA_VERSION,
        "createdAt": now_iso(),
        "fileCount": len(entries),
        "totalBytes": sum(e["size"] for e in entries),
        "sourceFingerprint": snapshot_fingerprint(entries),
        "sensitiveSkipped": sorted(sensitive_skipped),
        "unreadable": unreadable,
        "files": entries,
    }


def snapshot_delta(previous, current):
    old = {e["path"]: e for e in (previous or {}).get("files", [])}
    new = {e["path"]: e for e in current.get("files", [])}
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    modified = sorted(p for p in set(old) & set(new) if old[p]["sha256"] != new[p]["sha256"])
    return {
        "added": added,
        "removed": removed,
        "modified": modified,
        "counts": {
            "added": len(added),
            "removed": len(removed),
            "modified": len(modified),
            "unchanged": len(set(old) & set(new)) - len(modified),
        },
    }


def detect_project_type(root):
    root_path = Path(root)
    game = (root_path / "project.godot").is_file()
    game = game or (root_path / "game" / "project.godot").is_file()
    game = game or bool(list(root_path.glob("*.uproject")))
    game = game or ((root_path / "Assets").is_dir() and (root_path / "ProjectSettings").is_dir())
    web = (root_path / ".openai" / "hosting.json").is_file()
    web = web or (root_path / "index.html").is_file()
    web = web or any((root_path / n).is_file() for n in (
        "next.config.js", "next.config.mjs", "vite.config.js", "vite.config.ts",
        "astro.config.mjs", "svelte.config.js", "nuxt.config.ts",
    ))

    package = root_path / "package.json"
    if package.is_file():
        try:
            data = read_json(package)
            deps = set((data.get("dependencies") or {})) | set((data.get("devDependencies") or {}))
            web = web or bool(deps & {
                "next", "react", "react-dom", "vue", "svelte", "astro", "vite",
                "@angular/core", "nuxt", "solid-js",
            })
            game = game or bool(deps & {
                "three", "phaser", "pixi.js", "@pixi/core", "babylonjs", "@babylonjs/core",
            })
        except (OSError, ValueError, TypeError):
            pass

    return "hybrid" if web and game else "website" if web else "game" if game else "unknown"


def codemap_paths(root, state_arg=None):
    root = os.path.realpath(root)
    codemap = os.path.join(root, ".codemap")
    state_path = os.path.abspath(state_arg) if state_arg else os.path.join(codemap, "modules.json")
    return root, codemap, state_path


def output_paths(root, state_path, state):
    meta = state.get("meta") or {}

    def resolve(value, default):
        value = value or default
        return value if os.path.isabs(value) else os.path.join(root, value)

    return (
        os.path.abspath(resolve(meta.get("htmlPath"), ".codemap/codemap.html")),
        os.path.abspath(resolve(meta.get("mdPath"), ".codemap/codemap.md")),
    )


def rel_if_inside(path, root):
    try:
        rel = os.path.relpath(os.path.realpath(path), os.path.realpath(root))
    except ValueError:
        return None
    if rel == ".." or rel.startswith(".." + os.sep):
        return None
    return normalize_rel(rel)


def exact_audit_outputs(root, state_path, html_path, md_path):
    out = set()
    for p in (state_path, state_path + ".audit-state.lock", html_path, md_path):
        rel = rel_if_inside(p, root)
        if rel:
            out.add(rel)
    return out


def project_snapshot_excludes(state):
    """读取有理由的根相对排除项；不复用排除测试的生产LoC规则。"""
    configured = (state.get("meta") or {}).get("sourceSnapshotExcludes", [])
    if not isinstance(configured, list):
        fail("meta.sourceSnapshotExcludes must be a list")
    excluded = set()
    for item in configured:
        if not isinstance(item, dict):
            fail("each sourceSnapshotExcludes item needs path and reason")
        raw, reason = item.get("path"), item.get("reason")
        if not isinstance(raw, str) or not isinstance(reason, str) or not reason.strip():
            fail("each sourceSnapshotExcludes item needs a path and nonempty reason")
        raw = raw.replace("\\", "/")
        parts = raw.split("/")
        if (not raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw)
                or any(part in ("", ".", "..") for part in parts)
                or any(c in raw for c in "*?[]\x00")):
            fail("sourceSnapshotExcludes paths must be literal root-relative files or directories")
        excluded.add(raw)
    return excluded


def load_index(versions_root):
    path = os.path.join(versions_root, "index.json")
    if not os.path.isfile(path):
        return {"schemaVersion": SCHEMA_VERSION, "latestVersion": None,
                "activeVersion": None, "versions": [], "rollbacks": []}
    data = read_json(path)
    try:
        schema = AuditSchemaRegistry().detect_schema(data)
    except AuditContractError as exc:
        fail(format_contract_error(exc))
    if schema != SCHEMA_VERSION:
        fail("unsupported versions/index.json schemaVersion: {}".format(schema))
    if not isinstance(data.get("versions"), list):
        fail("invalid versions/index.json: versions must be an array")
    data["schemaVersion"] = SCHEMA_VERSION
    data.setdefault("activeVersion", data.get("latestVersion"))
    data.setdefault("rollbacks", [])
    return data


def latest_paths(versions_root, index):
    version = index.get("latestVersion")
    if not version:
        return None, None, None
    base = os.path.join(versions_root, version)
    return base, os.path.join(base, "manifest.json"), os.path.join(base, "source-snapshot.json")


def semantic_manifest_summary(receipt):
    keys = (
        "receiptVersion", "semanticContractVersion", "stateSchemaVersion",
        "compatibilityStatus", "semanticValid", "contractFingerprint",
        "standardFingerprint", "stateFingerprint", "sourceFingerprint",
        "gateFingerprint", "scopeFingerprint", "receiptFingerprint",
    )
    return {key: receipt.get(key) for key in keys}
