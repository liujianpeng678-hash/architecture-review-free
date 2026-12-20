#!/usr/bin/env python3
"""scan.py — compute per-module LoC + content hash and report staleness.

The architecture state file (modules.json) is the source of truth. Each module
declares `paths` (a list of globs, relative to the project root). This script:

  * resolves each module's files, counts source-code lines and computes a content hash
    (sha256 over sorted "relpath:sha256(bytes)" pairs) that is stable across
    checkouts (depends on content, not mtime);
  * compares the fresh content hash to `auditedHash` (the hash captured the last
    time the module was audited) to classify each module as:
        fresh      — code unchanged since last audit
        stale      — code changed since last audit (needs re-audit)
        unaudited  — never audited (no auditedHash / no score)
        empty      — paths match no files (likely deleted / moved)
  * with --write, writes the fresh `loc` and `contentHash` back into the state.

It also reports, when in a git repo, what changed since the last codemap run
(`meta.rev`): the commits and which modules they touch — so `update` can show recent
history at a glance and re-audit exactly the affected modules. `--stamp-rev` caches the
current HEAD into `meta.rev` (run at the end of a successful update/generate).

Output (stdout): a JSON report the orchestrator uses to decide what to re-audit.
Stdlib only.
"""
import argparse, glob, hashlib, json, os, shutil, subprocess, sys, tempfile

from audit_contract import AuditContract, AuditContractError, format_contract_error
from audit_state import AuditStateRepository, dependency_evidence_stale, test_evidence_stale


MODULE_LOC_WARNING = 4_000
MODULE_LOC_LIMIT = 5_000
LARGE_FILE_CACHE_BYTES = 65_536
SCAN_CACHE_SCHEMA = 1
_GIT_BIN = False


def effective_standard_path(state_path):
    project = os.path.join(os.path.dirname(os.path.abspath(state_path)), "standard.json")
    if os.path.isfile(project):
        return project
    return os.path.normpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "reference", "standard.json"))


def fail(message):
    raise SystemExit("scan: ERROR — " + message)


def _resolve_git():
    global _GIT_BIN
    if _GIT_BIN is not False:
        return _GIT_BIN
    found = shutil.which("git")
    if not found and os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        candidates = [
            r"C:\Program Files\Git\cmd\git.exe",
            r"C:\Program Files (x86)\Git\cmd\git.exe",
            os.path.join(local_app, "Programs", "Git", "cmd", "git.exe") if local_app else "",
        ]
        if local_app:
            gh_desktop = sorted(
                glob.glob(os.path.join(local_app, "GitHubDesktop", "app-*", "resources", "app", "git", "cmd", "git.exe")),
                reverse=True,
            )
            candidates.extend(gh_desktop)
        found = next((p for p in candidates if p and os.path.isfile(p)), None)
    _GIT_BIN = found
    return _GIT_BIN


def git(root, *args):
    git_bin = _resolve_git()
    if not git_bin:
        return None
    try:
        r = subprocess.run([git_bin, "-C", root, *args],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=15)
        return r.stdout.strip() if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None


def git_changes_since(root, since):
    """commits + changed files between `since` and HEAD, or None if unavailable."""
    head = git(root, "rev-parse", "HEAD")
    if not head:
        return None  # not a git repo
    info = {"head": head, "since": since}
    if since == head:
        return {**info, "commits": [], "files": []}
    if not since or git(root, "rev-parse", "--verify", "--quiet", since + "^{commit}") is None:
        info["commits"], info["files"] = None, None   # no/unknown baseline → diff everything
        return info
    diff = git(root, "diff", "--name-only", since + "..HEAD") or ""
    log = git(root, "log", "--pretty=format:%h %s", since + "..HEAD") or ""
    info["files"] = [f for f in diff.splitlines() if f.strip()]
    info["commits"] = [c for c in log.splitlines() if c.strip()]
    return info

DEFAULT_EXCLUDES = [
    # vcs / editor
    "/.git/", "/.svn/", "/.hg/", "/.idea/", "/.vs/", "/.codemap/", "/.scan-cache.json",
    # build / output dirs (py, js/ts, rust, c#/.net, c/c++/cmake, jvm, swift, next/nuxt)
    "__pycache__", "/node_modules/", "/dist/", "/build/", "/out/", "/target/",
    "/bin/", "/obj/", "/cmake-build", "/.gradle/", "/pods/", "/.next/", "/.nuxt/",
    # deps / vendored / generated
    "/vendor/", "/third_party/", "/external/", "/.venv/", "/venv/", "/coverage/",
    ".min.js", ".min.css", ".map", ".pytest", ".d.ts",
    ".designer.cs", ".g.cs", ".generated.", ".pb.go", "_pb2.py",
    # tests are the regression net, not part of a module's audit scope:
    "/tests/", "/test/", "/__tests__/", "/spec/", ".test.", ".spec.",
    "_test.py", "_test.go", "_test.rs", "conftest.py", ".stories.",
    ".tests/", "tests.cs",
]


SOURCE_SUFFIXES = frozenset("""
    .asm .s .c .cc .cpp .cxx .h .hh .hpp .hxx .cs .fs .fsx .vb
    .m .mm .swift .java .kt .kts .scala .groovy .go .rs .zig
    .py .pyw .pyi .rb .php .lua .pl .pm .r .dart .jl .ex .exs .erl .hrl
    .sh .bash .zsh .fish .ps1 .psm1 .bat .cmd .tcl .nix
    .js .mjs .cjs .jsx .ts .mts .cts .tsx .vue .svelte .astro
    .html .htm .css .scss .sass .less .sql .graphql .gql
    .gd .gdshader .gdshaderinc .shader .compute .hlsl .hlsli .glsl
    .vert .frag .geom .comp .wgsl .metal .usf .ush .tf .cmake
""".split())
SOURCE_FILENAMES = frozenset({"makefile", "gnumakefile", "dockerfile", "containerfile", "cmakelists.txt"})


def is_source_file(path):
    name = os.path.basename(path).lower()
    return name in SOURCE_FILENAMES or os.path.splitext(name)[1] in SOURCE_SUFFIXES


def source_lines(path, data):
    if not is_source_file(path):
        return 0
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return len(data.decode("utf-16", errors="replace").splitlines())
    if b"\x00" in data:
        return 0
    return data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))


def _scan_cache_path(root, state_path):
    state_dir = os.path.dirname(os.path.abspath(state_path))
    if os.path.basename(state_dir).lower() == ".codemap":
        return os.path.join(state_dir, ".scan-cache.json")
    codemap_dir = os.path.join(os.path.abspath(root), ".codemap")
    if os.path.isdir(codemap_dir):
        return os.path.join(codemap_dir, ".scan-cache.json")
    return None


def _load_scan_cache(cache_path):
    if not cache_path or not os.path.isfile(cache_path):
        return {}
    try:
        with open(cache_path, encoding="utf-8") as handle:
            payload = json.load(handle)
        if isinstance(payload, dict) and payload.get("schema") == SCAN_CACHE_SCHEMA:
            files = payload.get("files")
            if isinstance(files, dict):
                return files
    except (OSError, UnicodeError, ValueError):
        pass
    return {}


def _save_scan_cache(cache_path, files_cache):
    if not cache_path or not files_cache:
        return
    parent = os.path.dirname(cache_path)
    if not os.path.isdir(parent):
        return
    temp_path = None
    try:
        fd, temp_path = tempfile.mkstemp(prefix=".tmp-scan-cache-", suffix=".json", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump({"schema": SCAN_CACHE_SCHEMA, "files": files_cache}, handle, ensure_ascii=False)
            handle.write("\n")
        os.replace(temp_path, cache_path)
        temp_path = None
    except OSError:
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def iter_files(root, patterns, excludes, glob_cache=None):
    seen = set()
    for pat in patterns:
        if glob_cache is not None and pat in glob_cache:
            candidates = glob_cache[pat]
        else:
            candidates = []
            for p in glob.glob(os.path.join(root, pat), recursive=True):
                if not os.path.isfile(p):
                    continue
                rp = os.path.relpath(p, root).replace("\\", "/")
                candidates.append((p, rp, "/" + rp.lower()))
            if glob_cache is not None:
                glob_cache[pat] = candidates
        for p, rp, low in candidates:
            if any(e in low for e in excludes):
                continue
            if rp in seen:
                continue
            seen.add(rp)
            yield p, rp


def _inspect_file(full_path, rel_path, mem_cache, disk_cache, next_disk_cache, use_cache):
    if rel_path in mem_cache:
        return mem_cache[rel_path]
    try:
        st = os.stat(full_path)
    except OSError:
        return None
    if use_cache and st.st_size >= LARGE_FILE_CACHE_BYTES:
        cached = disk_cache.get(rel_path)
        if (isinstance(cached, dict)
                and cached.get("size") == st.st_size
                and cached.get("mtimeNs") == st.st_mtime_ns
                and isinstance(cached.get("sha256"), str)
                and isinstance(cached.get("loc"), int)):
            entry = (cached["loc"], cached["sha256"])
            mem_cache[rel_path] = entry
            next_disk_cache[rel_path] = cached
            return entry
    try:
        with open(full_path, "rb") as handle:
            data = handle.read()
    except OSError:
        return None
    loc = source_lines(rel_path, data)
    digest = hashlib.sha256(data).hexdigest()
    entry = (loc, digest)
    mem_cache[rel_path] = entry
    if st.st_size >= LARGE_FILE_CACHE_BYTES:
        next_disk_cache[rel_path] = {
            "size": st.st_size,
            "mtimeNs": st.st_mtime_ns,
            "sha256": digest,
            "loc": loc,
        }
    return entry


TEST_SCAN_EXCLUDES = [
    "/.git/", "/.svn/", "/.hg/", "/.idea/", "/.vs/", "/.codemap/", "/.scan-cache.json",
    "__pycache__", "/node_modules/", "/dist/", "/build/", "/out/", "/target/",
    "/bin/", "/obj/", "/.venv/", "/venv/", "/coverage/", "/.godot/",
]


def module_tests_hash(root, module, glob_cache=None, mem_cache=None,
                      disk_cache=None, next_disk_cache=None, use_cache=True):
    pats = module.get("tests") or []
    if isinstance(pats, str):
        pats = [pats]
    if not pats:
        return None
    parts = []
    mem = mem_cache if mem_cache is not None else {}
    d_in = disk_cache if disk_cache is not None else {}
    d_out = next_disk_cache if next_disk_cache is not None else {}
    for p, rp in sorted(iter_files(root, pats, TEST_SCAN_EXCLUDES, glob_cache), key=lambda x: x[1]):
        inspected = _inspect_file(p, rp, mem, d_in, d_out, use_cache)
        if inspected is None:
            continue
        parts.append(rp + ":" + inspected[1])
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def module_stats(root, module, excludes, glob_cache=None, mem_cache=None,
                 disk_cache=None, next_disk_cache=None, use_cache=True):
    pats = module.get("paths") or []
    if isinstance(pats, str):
        pats = [pats]
    excl = list(excludes) + list(module.get("exclude", []))
    loc = 0
    parts = []
    matched_rel = []
    mem = mem_cache if mem_cache is not None else {}
    d_in = disk_cache if disk_cache is not None else {}
    d_out = next_disk_cache if next_disk_cache is not None else {}
    for p, rp in sorted(iter_files(root, pats, excl, glob_cache), key=lambda x: x[1]):
        matched_rel.append(rp)
        inspected = _inspect_file(p, rp, mem, d_in, d_out, use_cache)
        if inspected is None:
            continue
        floc, digest = inspected
        loc += floc
        parts.append(rp + ":" + digest)
    chash = hashlib.sha256("\n".join(parts).encode()).hexdigest() if parts else ""
    return loc, chash, len(parts), matched_rel


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # commit messages may be non-ASCII
    except (AttributeError, ValueError):
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".", help="project root")
    ap.add_argument("--state", required=True, help="path to modules.json")
    ap.add_argument("--write", action="store_true",
                    help="write fresh loc + contentHash back into the state")
    ap.add_argument("--stamp-rev", action="store_true",
                    help="cache current git HEAD into meta.rev (run at end of a successful update)")
    ap.add_argument("--no-cache", action="store_true",
                    help="force re-reading large assets instead of reusing .codemap/.scan-cache.json")
    args = ap.parse_args()

    try:
        contract = AuditContract.from_path(effective_standard_path(args.state))
        repository = AuditStateRepository(args.state, contract)
        loaded = repository.load_working_state(validate=args.write or args.stamp_rev)
        state = loaded["state"]
    except (OSError, UnicodeError, ValueError) as exc:
        if isinstance(exc, AuditContractError):
            fail(format_contract_error(exc))
        fail(str(exc))
    # Project excludes extend the safety defaults; they do not replace them. In
    # particular, .codemap must never make an audit stale by auditing itself.
    excludes = list(dict.fromkeys(DEFAULT_EXCLUDES + list(state.get("excludes") or [])))
    root = os.path.abspath(args.root)
    use_cache = not args.no_cache
    cache_path = _scan_cache_path(root, args.state) if use_cache else None
    disk_cache = _load_scan_cache(cache_path) if cache_path else {}
    next_disk_cache = {}
    glob_cache = {}
    mem_cache = {}

    buckets = {"fresh": [], "stale": [], "unaudited": [], "empty": []}
    test_stale = []
    loc_mismatches = []
    union_files = set()
    file_index = {}  # repo-relative path -> [module ids] (for git-change → module mapping)
    for m in state.get("modules", []):
        loc, chash, nfiles, matched_rel = module_stats(
            root, m, excludes, glob_cache, mem_cache, disk_cache, next_disk_cache, use_cache)
        if m.get("loc") != loc:
            loc_mismatches.append({"scope": m["id"], "stored": m.get("loc"), "actual": loc})
        m["loc"] = loc
        m["contentHash"] = chash
        thash = module_tests_hash(
            root, m, glob_cache, mem_cache, disk_cache, next_disk_cache, use_cache)
        if thash is None:
            m.pop("testsHash", None)
        else:
            m["testsHash"] = thash
        if test_evidence_stale(m):
            test_stale.append(m["id"])
        # union for an accurate, non-double-counted repo total
        for rp in matched_rel:
            union_files.add(rp)
            file_index.setdefault(rp, []).append(m["id"])
        if nfiles == 0:
            buckets["empty"].append(m["id"])
        elif not m.get("auditedHash") or m.get("score") is None:
            buckets["unaudited"].append(m["id"])
        elif m.get("auditedHash") != chash:
            buckets["stale"].append(m["id"])
        else:
            buckets["fresh"].append(m["id"])

    by_id = {m.get("id"): m for m in state.get("modules", []) if m.get("id")}
    contract_stale = [mid for mid, module in by_id.items()
                      if dependency_evidence_stale(by_id, module)]

    tracked_loc = sum(mem_cache[rp][0] for rp in union_files if rp in mem_cache)
    if cache_path and use_cache and next_disk_cache != disk_cache:
        _save_scan_cache(cache_path, next_disk_cache)

    stored_tracked_loc = state.get("meta", {}).get("tracked_loc")
    if stored_tracked_loc != tracked_loc:
        loc_mismatches.append({
            "scope": "meta.tracked_loc", "stored": stored_tracked_loc, "actual": tracked_loc,
        })

    # git: what changed since the last codemap run (meta.rev)?
    since = state.get("meta", {}).get("rev")
    gc = git_changes_since(root, since)
    git_report = None
    changed_modules = []
    if gc is not None:
        if gc.get("files") is None:
            git_report = {"head": gc["head"], "since": since,
                          "note": "no/unknown baseline rev — treat all unaudited/stale as the change set"}
        else:
            for f in gc["files"]:
                for mid in file_index.get(f, []):
                    if mid not in changed_modules:
                        changed_modules.append(mid)
            git_report = {"head": gc["head"], "since": since,
                          "commits": gc["commits"], "commit_count": len(gc["commits"]),
                          "changed_files": len(gc["files"]),
                          "changed_modules": sorted(changed_modules)}

    if args.stamp_rev and gc and gc.get("head"):
        state.setdefault("meta", {})["rev"] = gc["head"]
    if args.write or args.stamp_rev:
        meta = state.setdefault("meta", {})
        meta["tracked_loc"] = tracked_loc
        meta["tracked_files"] = len(union_files)
        try:
            repository.commit(state, loaded["expectedFingerprint"])
        except AuditContractError as exc:
            fail(format_contract_error(exc))

    needs = buckets["stale"] + buckets["unaudited"]
    # oversized modules: too coarse to be a useful audit unit AND expensive to audit
    # (the auditor must read a lot). Split candidates. Threshold overridable via meta.
    big_threshold = state.get("meta", {}).get("oversizedLoc", 2000)
    oversized = sorted(((m["loc"], m["id"]) for m in state.get("modules", [])
                        if (m.get("loc") or 0) >= big_threshold), reverse=True)
    module_size = {
        "warning_at": MODULE_LOC_WARNING,
        "max_loc": MODULE_LOC_LIMIT,
        "warnings": [],
        "violations": [],
    }
    for module in state.get("modules", []):
        loc = module["loc"]
        if loc > MODULE_LOC_LIMIT:
            module_size["violations"].append({"id": module["id"], "loc": loc})
        elif loc >= MODULE_LOC_WARNING:
            module_size["warnings"].append({"id": module["id"], "loc": loc})
    needs_loc = sum(m.get("loc") or 0 for m in state.get("modules", []) if m["id"] in set(needs))
    extended_needs = list(dict.fromkeys(needs + test_stale + contract_stale))
    report = {
        "modules": len(state.get("modules", [])),
        "tracked_loc": tracked_loc,
        "tracked_files": len(union_files),
        "needs_audit": needs,
        "needs_audit_count": len(needs),
        "needs_audit_loc": needs_loc,          # rough proxy for the next audit's token cost
        "test_stale": test_stale,
        "contract_stale": contract_stale,
        "extended_needs_audit": extended_needs,
        "oversized": [mid for _, mid in oversized],   # split candidates (loc >= threshold)
        "module_size": module_size,
        "loc_mismatches": loc_mismatches,
        "up_to_date": not extended_needs and not buckets["empty"],
        "git": git_report,
        **buckets,
    }
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
