#!/usr/bin/env python3
"""Controlled, optimistic and atomic writer for mutable modules.json state."""

from contextlib import contextmanager
import copy
import datetime
import hashlib
import json
import os
import tempfile
import uuid

from audit_contract import AuditContractError, ContractIssue


def _sha256_bytes(value):
    return hashlib.sha256(value).hexdigest()


def deps_fingerprint(by_id, module):
    dep_ids = set(module.get("deps") or [])
    rm = module.get("reviewMeta")
    if isinstance(rm, dict):
        for spec in rm.get("dependsOn") or []:
            if isinstance(spec, str) and spec.strip():
                dep_ids.add(spec.split(":", 1)[0].strip())
    dep_ids.discard(module.get("id"))
    parts = [
        "{}:{}".format(did, by_id[did].get("contentHash", ""))
        for did in sorted(dep_ids) if did in by_id
    ]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest() if parts else ""


def test_evidence_stale(module):
    audited = module.get("auditedTestsHash")
    current = module.get("testsHash") if module.get("tests") else None
    return (audited is not None or bool(module.get("auditedHash"))) and audited != current


def dependency_evidence_stale(by_id, module):
    audited = module.get("auditedDepsHash")
    return audited is not None and audited != deps_fingerprint(by_id, module)


def record_test_evidence(module):
    if not module.get("tests"):
        module.pop("auditedTestsHash", None)
    elif "testsHash" in module:
        module["auditedTestsHash"] = module["testsHash"]


def stamp_module_result(module, normalized):
    # Each submission replaces the previous review provenance. Contract dependencies
    # remain available to invalidation until the reviewer explicitly replaces them.
    previous = module.pop("reviewMeta", None) or {}
    module.update(normalized)
    if previous.get("dependsOn") and "dependsOn" not in (module.get("reviewMeta") or {}):
        module.setdefault("reviewMeta", {})["dependsOn"] = previous["dependsOn"]
    module["auditedHash"] = module.get("contentHash", "")


def _uses_v2_features(normalized):
    if "reviewMeta" in normalized:
        return True
    return any("id" in f or "since" in f for f in (normalized.get("findings") or []))


class AuditStateRepository:
    """The only audit-result writer; no generic path setter is intentionally exposed."""

    def __init__(self, state_path, contract):
        self.state_path = os.path.abspath(state_path)
        self.contract = contract
        self.lock_path = self.state_path + ".audit-state.lock"

    def load_working_state(self, validate=True):
        try:
            with open(self.state_path, "rb") as handle:
                raw = handle.read()
            state = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeError, ValueError) as exc:
            raise AuditContractError(ContractIssue(
                "STATE_READ_FAILED", self.state_path, "cannot read working state: " + str(exc)))
        if validate:
            self.contract.validate_working_state(state)
        return {"state": state, "expectedFingerprint": _sha256_bytes(raw)}

    def apply_module_result(self, module_id, result, revision="", expected_fingerprint=None):
        loaded = self.load_working_state()
        if expected_fingerprint is not None and expected_fingerprint != loaded["expectedFingerprint"]:
            raise AuditContractError(ContractIssue(
                "STATE_BASELINE_MISMATCH", self.state_path,
                "expected state fingerprint does not match current state"))
        state = copy.deepcopy(loaded["state"])
        by_id = {item["id"]: item for item in state.get("modules", [])
                 if isinstance(item, dict) and item.get("id")}
        module = by_id.get(module_id)
        if module is None:
            raise AuditContractError(ContractIssue(
                "MODULE_ID_NOT_FOUND", "modules", "module id not found: " + str(module_id)))
        normalized = self.contract.normalize_audit_result(result)
        stamp_module_result(module, normalized)
        record_test_evidence(module)
        deps_fp = deps_fingerprint(by_id, module)
        if deps_fp or "auditedDepsHash" in module:
            module["auditedDepsHash"] = deps_fp
        module["auditedAt"] = datetime.datetime.now().strftime("%Y-%m-%d")
        module["auditedRev"] = revision
        if _uses_v2_features(normalized):
            state["schemaVersion"] = 2
        self.contract.validate_module_result(
            module, "modules[{}]".format(module_id), True, require_fresh_hash=True)
        self.contract.validate_working_state(state)
        receipt = self.commit(state, loaded["expectedFingerprint"])
        receipt.update({
            "moduleId": module_id,
            "score": normalized["score"],
            "grade": normalized["grade"],
            "findings": len(normalized["findings"]),
            "tags": normalized["tags"],
        })
        return receipt

    def apply_batch_results(self, batch, revision="", expected_fingerprint=None):
        if not isinstance(batch, dict):
            raise AuditContractError(ContractIssue(
                "BATCH_NOT_OBJECT", "$", "batch payload must be a JSON object"))
        loaded = self.load_working_state()
        if expected_fingerprint is not None and expected_fingerprint != loaded["expectedFingerprint"]:
            raise AuditContractError(ContractIssue(
                "STATE_BASELINE_MISMATCH", self.state_path,
                "expected state fingerprint does not match current state"))

        reserved = {"modules", "reportThemes", "architectureDimensions", "architectureLenses"}
        if "reader" in batch and "modules" in batch:
            reserved.add("reader")
        has_reserved = any(key in batch for key in reserved)
        if has_reserved:
            unknown_keys = sorted(set(batch) - reserved)
            if unknown_keys:
                raise AuditContractError(ContractIssue(
                    "BATCH_UNKNOWN_KEYS", "$",
                    "unsupported batch top-level keys: " + ", ".join(unknown_keys)))
            raw_modules = batch.get("modules")
        else:
            raw_modules = batch

        module_items = []
        if raw_modules is None:
            module_items = []
        elif isinstance(raw_modules, dict):
            module_items = list(raw_modules.items())
        elif isinstance(raw_modules, list):
            for idx, entry in enumerate(raw_modules):
                if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not entry["id"].strip():
                    raise AuditContractError(ContractIssue(
                        "BATCH_MODULE_ENTRY_INVALID", "modules[{}]".format(idx),
                        "each module list entry must be an object with a non-empty id"))
                payload = {k: v for k, v in entry.items() if k != "id"}
                module_items.append((entry["id"].strip(), payload))
        else:
            raise AuditContractError(ContractIssue(
                "BATCH_MODULES_INVALID", "modules",
                "modules must be an object mapping id->result or a list of {id, ...} objects"))

        if not module_items and not (set(batch) & (reserved - {"modules"})):
            raise AuditContractError(ContractIssue(
                "BATCH_EMPTY", "$", "batch payload contains no module audits or synthesis fields"))

        state = copy.deepcopy(loaded["state"])
        by_id = {
            item.get("id"): item for item in state.get("modules", [])
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }
        today = datetime.datetime.now().strftime("%Y-%m-%d")
        applied_modules = []
        issues = []

        seen_ids = set()
        for mod_id, mod_result in module_items:
            if mod_id in seen_ids:
                issues.append(ContractIssue(
                    "BATCH_DUPLICATE_MODULE", "modules[{}]".format(mod_id),
                    "duplicate module id in batch: " + str(mod_id)))
                continue
            seen_ids.add(mod_id)
            module = by_id.get(mod_id)
            if module is None:
                issues.append(ContractIssue(
                    "MODULE_ID_NOT_FOUND", "modules[{}]".format(mod_id),
                    "module id not found: " + str(mod_id)))
                continue
            try:
                normalized = self.contract.normalize_audit_result(mod_result)
                stamp_module_result(module, normalized)
                record_test_evidence(module)
                if _uses_v2_features(normalized):
                    state["schemaVersion"] = 2
                module["auditedAt"] = today
                module["auditedRev"] = revision
                self.contract.validate_module_result(
                    module, "modules[{}]".format(mod_id), True, require_fresh_hash=True)
                applied_modules.append({
                    "moduleId": mod_id,
                    "score": normalized["score"],
                    "grade": normalized["grade"],
                    "findings": len(normalized["findings"]),
                    "tags": normalized["tags"],
                })
            except AuditContractError as exc:
                issues.extend(exc.issues)

        for mod_id in seen_ids:
            mod_obj = by_id.get(mod_id)
            if mod_obj is not None:
                deps_fp = deps_fingerprint(by_id, mod_obj)
                if deps_fp or "auditedDepsHash" in mod_obj:
                    mod_obj["auditedDepsHash"] = deps_fp

        if has_reserved and "reportThemes" in batch:
            themes = batch["reportThemes"]
            if not isinstance(themes, list):
                issues.append(ContractIssue(
                    "BATCH_THEMES_INVALID", "reportThemes", "reportThemes must be an array"))
            else:
                normalized_themes = []
                for idx, pair in enumerate(themes):
                    if isinstance(pair, dict):
                        h, b = pair.get("headline"), pair.get("body")
                        if isinstance(h, str) and h.strip() and isinstance(b, str) and b.strip():
                            normalized_themes.append([h.strip(), b.strip()])
                        else:
                            issues.append(ContractIssue(
                                "BATCH_THEME_ITEM_INVALID", "reportThemes[{}]".format(idx),
                                "reportTheme object must contain non-empty headline and body"))
                    elif (isinstance(pair, (list, tuple)) and len(pair) == 2
                          and all(isinstance(part, str) and part.strip() for part in pair)):
                        normalized_themes.append([pair[0].strip(), pair[1].strip()])
                    else:
                        issues.append(ContractIssue(
                            "BATCH_THEME_ITEM_INVALID", "reportThemes[{}]".format(idx),
                            "each reportTheme must be [headline, body] or {headline, body}"))
                if not issues:
                    state["reportThemes"] = normalized_themes

        if has_reserved and "architectureDimensions" in batch:
            dims = batch["architectureDimensions"]
            if not isinstance(dims, list):
                issues.append(ContractIssue(
                    "ARCH_DIMENSIONS_NOT_ARRAY", "architectureDimensions",
                    "architectureDimensions must be an array"))
            else:
                known_mods = set(by_id)
                seen_dims = set()
                for idx, dim in enumerate(dims):
                    p = "architectureDimensions[{}]".format(idx)
                    if not isinstance(dim, dict) or dim.get("id") not in (
                            "responsibility", "boundary", "contract", "dependency",
                            "data_logic", "composition_state", "evolution", "safeguards"):
                        issues.append(ContractIssue(
                            "ARCH_DIMENSION_INVALID", p, "unknown or malformed dimension id"))
                        continue
                    if dim["id"] in seen_dims:
                        issues.append(ContractIssue(
                            "ARCH_DIMENSION_DUPLICATE", p, "duplicate dimension: " + dim["id"]))
                        continue
                    seen_dims.add(dim["id"])
                    status = dim.get("status")
                    if status not in {"good", "warning", "risk", "unknown"}:
                        issues.append(ContractIssue(
                            "ARCH_STATUS_INVALID", p + ".status",
                            "invalid architecture status: {}".format(status)))
                    score = dim.get("score")
                    if score is not None and (isinstance(score, bool)
                            or not isinstance(score, (int, float)) or not 0 <= score <= 100):
                        issues.append(ContractIssue(
                            "ARCH_SCORE_INVALID", p + ".score",
                            "architecture score must be null or 0..100"))
                    ev = dim.get("evidence") or []
                    if not isinstance(ev, list):
                        issues.append(ContractIssue(
                            "ARCH_EVIDENCE_NOT_ARRAY", p + ".evidence", "evidence must be an array"))
                        ev = []
                    if status in {"warning", "risk"} and not ev:
                        issues.append(ContractIssue(
                            "ARCH_EVIDENCE_REQUIRED", p + ".evidence",
                            "{} architecture dimension requires evidence: {}".format(status, dim["id"])))
                    rel = dim.get("relatedModules") or []
                    if not isinstance(rel, list) or any(
                            not isinstance(mid, str) or mid not in known_mods for mid in rel):
                        issues.append(ContractIssue(
                            "ARCH_RELATED_MODULE_UNKNOWN", p + ".relatedModules",
                            "architecture dimension references an unknown module"))
                if not issues:
                    stamped_dims = []
                    for dim in dims:
                        item = copy.deepcopy(dim)
                        item.setdefault("verifiedAt", today)
                        if revision and not item.get("sourceRevision"):
                            item["sourceRevision"] = revision
                        stamped_dims.append(item)
                    state["architectureDimensions"] = stamped_dims

        if has_reserved and "architectureLenses" in batch:
            lenses = batch["architectureLenses"]
            if not isinstance(lenses, list):
                issues.append(ContractIssue(
                    "ARCH_LENSES_NOT_ARRAY", "architectureLenses",
                    "architectureLenses must be an array"))
            else:
                seen_lenses = set()
                for idx, lens in enumerate(lenses):
                    p = "architectureLenses[{}]".format(idx)
                    if not isinstance(lens, dict) or lens.get("id") not in {
                            "split", "connect", "change", "protect"}:
                        issues.append(ContractIssue(
                            "ARCH_LENS_INVALID", p, "unknown or malformed lens id"))
                        continue
                    if lens["id"] in seen_lenses:
                        issues.append(ContractIssue(
                            "ARCH_LENS_DUPLICATE", p, "duplicate lens: " + lens["id"]))
                        continue
                    seen_lenses.add(lens["id"])
                if not issues:
                    state["architectureLenses"] = copy.deepcopy(lenses)

        if issues:
            raise AuditContractError(issues)
        if "reader" in reserved:
            from reader import validate
            validate(state, batch["reader"], writing=True)
            state["reader"] = copy.deepcopy(batch["reader"])
        self.contract.validate_working_state(state)
        receipt = self.commit(state, loaded["expectedFingerprint"])
        receipt.update({
            "appliedCount": len(applied_modules),
            "modules": applied_modules,
            "updatedThemes": bool(has_reserved and "reportThemes" in batch),
            "updatedDimensions": bool(has_reserved and "architectureDimensions" in batch),
            "updatedLenses": bool(has_reserved and "architectureLenses" in batch),
        })
        return receipt

    @contextmanager
    def writer_lock(self):
        os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
        token = str(uuid.uuid4())
        try:
            with open(self.lock_path, "x", encoding="utf-8") as handle:
                json.dump({"token": token, "pid": os.getpid()}, handle)
        except FileExistsError:
            raise AuditContractError(ContractIssue(
                "STATE_WRITER_LOCKED", self.lock_path,
                "another audit state writer holds the lock"))
        except OSError as exc:
            raise AuditContractError(ContractIssue(
                "STATE_LOCK_FAILED", self.lock_path,
                "cannot create audit state writer lock: " + str(exc)))

        try:
            yield
        finally:
            try:
                with open(self.lock_path, encoding="utf-8") as handle:
                    lock = json.load(handle)
                if lock.get("token") == token:
                    os.unlink(self.lock_path)
            except (OSError, ValueError, TypeError):
                pass

    def commit(self, candidate, expected_fingerprint):
        self.contract.validate_working_state(candidate)
        with self.writer_lock():
            return self._commit_locked(candidate, expected_fingerprint)

    def _commit_locked(self, candidate, expected_fingerprint):
        temp_path = None
        try:
            try:
                with open(self.state_path, "rb") as handle:
                    current_raw = handle.read()
            except OSError as exc:
                raise AuditContractError(ContractIssue(
                    "STATE_READ_FAILED", self.state_path, "cannot re-read state: " + str(exc)))
            current_fingerprint = _sha256_bytes(current_raw)
            if current_fingerprint != expected_fingerprint:
                raise AuditContractError(ContractIssue(
                    "STATE_BASELINE_MISMATCH", self.state_path,
                    "working state changed after it was loaded"))

            fd, temp_path = tempfile.mkstemp(
                prefix=".tmp-audit-state-", suffix=".json",
                dir=os.path.dirname(self.state_path),
            )
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(candidate, handle, ensure_ascii=False, indent=1)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            with open(temp_path, "rb") as handle:
                written_raw = handle.read()
            parsed = json.loads(written_raw.decode("utf-8"))
            self.contract.validate_working_state(parsed)
            os.replace(temp_path, self.state_path)
            temp_path = None
            return {
                "status": "COMMITTED",
                "previousFingerprint": expected_fingerprint,
                "stateFingerprint": _sha256_bytes(written_raw),
            }
        except AuditContractError:
            raise
        except (OSError, UnicodeError, ValueError) as exc:
            raise AuditContractError(ContractIssue(
                "STATE_COMMIT_FAILED", self.state_path,
                "atomic state commit failed: " + str(exc)))
        finally:
            if temp_path and os.path.exists(temp_path):
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
