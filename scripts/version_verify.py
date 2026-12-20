#!/usr/bin/env python3
"""Independent dual-layer integrity & semantic verification for retained audit versions."""

import os

from audit_contract import (
    AuditContract,
    AuditContractError,
    AuditSchemaRegistry,
    format_contract_error,
)
from repair_gate import protected_aggregate_history, withdrawn_freezes
from repair_proof import progress, validate_bundle
from version_snapshot import (
    VERSION_RE,
    load_index,
    output_paths,
    read_json,
    semantic_manifest_summary,
    sha256_file,
    snapshot_fingerprint,
    stable_json_hash,
)


def verify_snapshot(snapshot):
    entries = snapshot.get("files") or []
    return snapshot.get("sourceFingerprint") == snapshot_fingerprint(entries)


def verify_retained_semantics(base, manifest, version):
    """Independently verify retained audit meaning, not only retained bytes."""
    errors = []
    compatibility = "legacy-contract"
    modules_path = os.path.join(base, "modules.json")
    standard_path = os.path.join(base, "standard.json")
    receipt_path = os.path.join(base, "semantic-receipt.json")
    if not os.path.isfile(modules_path):
        return {
            "version": version, "semanticValid": False,
            "compatibilityStatus": compatibility,
            "errors": ["[SEMANTIC_STATE_MISSING] missing retained modules.json"],
        }
    if not os.path.isfile(standard_path):
        return {
            "version": version, "semanticValid": False,
            "compatibilityStatus": compatibility,
            "errors": ["[SEMANTIC_STANDARD_MISSING] missing retained standard.json"],
        }
    try:
        state = read_json(modules_path)
        standard = read_json(standard_path)
        retained = AuditSchemaRegistry().read_retained(state)
        contract = AuditContract(standard)
        contract.validate_publishable_state(retained["document"])
        compatibility = retained["compatibilityStatus"]
    except (OSError, UnicodeError, ValueError) as exc:
        detail = format_contract_error(exc) if isinstance(exc, AuditContractError) else str(exc)
        return {
            "version": version, "semanticValid": False,
            "compatibilityStatus": compatibility,
            "errors": ["[SEMANTIC_STATE_INVALID] " + detail],
        }

    if os.path.isfile(receipt_path):
        compatibility = "current-contract"
        try:
            receipt = read_json(receipt_path)
            contract.validate_preflight_receipt(
                receipt,
                state,
                manifest.get("sourceFingerprint"),
                manifest.get("validationGates") or [],
                manifest.get("scope") or [],
                manifest.get("baseVersion"),
                manifest.get("mode"),
                manifest.get("projectType"),
            )
            summary = semantic_manifest_summary(receipt)
            if manifest.get("semanticValidation") != summary:
                errors.append(
                    "[RECEIPT_MANIFEST_MISMATCH] manifest semanticValidation does not match receipt")
            if state.get("semanticValidation") != summary:
                errors.append(
                    "[RECEIPT_STATE_MISMATCH] retained state semanticValidation does not match receipt")
        except (OSError, UnicodeError, ValueError) as exc:
            detail = format_contract_error(exc) if isinstance(exc, AuditContractError) else str(exc)
            errors.append("[SEMANTIC_RECEIPT_INVALID] " + detail)
    else:
        compatibility = "legacy-contract"
        if manifest.get("semanticValidation") is not None or state.get("semanticValidation") is not None:
            errors.append("[SEMANTIC_RECEIPT_MISSING] semantic metadata exists without a retained receipt")

    return {
        "version": version,
        "semanticValid": not errors,
        "compatibilityStatus": compatibility,
        "contractFingerprint": contract.contract_fingerprint_for(retained["schemaVersion"]),
        "stateFingerprint": contract.state_fingerprint(state),
        "errors": errors,
    }


def markdown_archive(manifest):
    # 旧免费版从未保留 HTML。仅此格式无需比对原本不存在的工作页。
    artifacts = manifest.get("artifacts") or {}
    return (manifest.get("toolVersion") == "2.1" and manifest.get("schemaVersion") == 1
            and "codemap.md" in artifacts and "codemap.html" not in artifacts)


def verify_repository(root, codemap, state_path, check_live=True, context_provider=None):
    versions_root = os.path.join(codemap, "versions")
    index = load_index(versions_root)
    integrity_errors = []
    semantic_errors = []
    semantic_versions = []
    previous_manifest_sha = None
    listed = []

    for entry in index.get("versions", []):
        version = entry.get("version")
        listed.append(version)
        base = os.path.join(versions_root, str(version))
        manifest_path = os.path.join(base, "manifest.json")
        if not os.path.isfile(manifest_path):
            integrity_errors.append("missing manifest: " + str(version))
            continue
        manifest_sha = sha256_file(manifest_path)
        if manifest_sha != entry.get("manifestSha256"):
            integrity_errors.append("manifest hash mismatch: " + str(version))
        try:
            manifest = read_json(manifest_path)
        except (OSError, ValueError, TypeError) as exc:
            integrity_errors.append("cannot read manifest {}: {}".format(version, exc))
            continue
        if manifest.get("proofVersion") or entry.get("proofVersion"):
            try:
                review = read_json(os.path.join(base, "modules.json"))["repairReview"]
                bundle = review["proof"]
                if (manifest.get("proofVersion") != 1 or entry.get("proofVersion") != 1
                        or review["token"] != entry.get("repairToken") or review["token"] != manifest["repairToken"]
                        or review["version"] != version or review["baseline"] != listed[-2]
                        or review["sourceAfter"] != manifest["sourceFingerprint"]
                        or review["sourceAfter"] != entry["sourceFingerprint"]
                        or review["acceptance"].keys() != review["issues"].keys()):
                    raise ValueError("修复索引和留版不一致")
                run = bundle["run"]
                pending = {**review, "fixAuthor": run["fixAuthor"],
                           "run": {"runId": run["runId"], "runSha256": stable_json_hash(run)}}
                required = bool(review.get("aggregate")) or any(
                    row.get("severity") == "HIGH" or row.get("status") == "risk"
                    for row in review["issues"].values())
                validate_bundle(bundle, pending, review["sourceAfter"], review["acceptance"], required)
            except (ValueError, KeyError, OSError, TypeError, AttributeError, IndexError) as exc:
                semantic_errors.append("修复证据不一致 " + str(version) + " " + str(exc))
        if manifest.get("aggregateParent") != entry.get("aggregateParent"):
            integrity_errors.append("aggregate parent index mismatch: " + str(version))
        if manifest.get("version") != version:
            integrity_errors.append("manifest version mismatch: " + str(version))
        if manifest.get("baseManifestSha256") != previous_manifest_sha:
            integrity_errors.append("hash chain mismatch: " + str(version))
        for name, expected in (manifest.get("artifacts") or {}).items():
            path = os.path.join(base, name)
            if not os.path.isfile(path):
                integrity_errors.append("missing artifact: {}/{}".format(version, name))
            elif sha256_file(path) != expected:
                integrity_errors.append("artifact hash mismatch: {}/{}".format(version, name))
        snapshot_path = os.path.join(base, "source-snapshot.json")
        if os.path.isfile(snapshot_path) and not verify_snapshot(read_json(snapshot_path)):
            integrity_errors.append("source snapshot fingerprint mismatch: " + str(version))

        semantic = verify_retained_semantics(base, manifest, version)
        semantic_versions.append(semantic)
        for message in semantic["errors"]:
            semantic_errors.append("semantic validation failed: {}: {}".format(version, message))
        if semantic["compatibilityStatus"] == "current-contract":
            if entry.get("semanticValid") is not True:
                semantic_errors.append(
                    "semantic validation failed: {}: index semanticValid is not true".format(version))
            if entry.get("contractFingerprint") != semantic.get("contractFingerprint"):
                semantic_errors.append(
                    "semantic validation failed: {}: index contract fingerprint mismatch".format(version))
        previous_manifest_sha = manifest_sha

    try:
        protected_aggregate_history(index, versions_root, list(withdrawn_freezes(codemap)))
    except (ValueError, KeyError, OSError) as exc:
        semantic_errors.append("aggregate history mismatch: " + str(exc))

    try:
        progress(index)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        semantic_errors.append("汇报记录不一致 " + str(exc))
    dirs = sorted(name for name in os.listdir(versions_root) if VERSION_RE.match(name)) \
        if os.path.isdir(versions_root) else []
    if dirs != listed:
        integrity_errors.append("version directories and index differ")
    expected_latest = listed[-1] if listed else None
    if index.get("latestVersion") != expected_latest:
        integrity_errors.append("latestVersion does not match index tail")

    active = index.get("activeVersion") or expected_latest
    if active and active not in listed:
        integrity_errors.append("activeVersion is not present in the version index")

    live_matches_active = None
    if check_live and active and os.path.isfile(state_path):
        try:
            live_state = read_json(state_path)
            live_html, live_md = output_paths(root, state_path, live_state)
            active_base = os.path.join(versions_root, active)
            active_manifest = read_json(os.path.join(active_base, "manifest.json"))
            pairs = ((state_path, "modules.json"), (live_html, "codemap.html"),
                     (live_md, "codemap.md"))
            mismatches = []
            for live_path, artifact in pairs:
                if artifact == "codemap.html" and markdown_archive(active_manifest):
                    continue
                expected = (active_manifest.get("artifacts") or {}).get(artifact)
                if not expected or not os.path.isfile(live_path) or sha256_file(live_path) != expected:
                    mismatches.append(artifact)
            live_matches_active = not mismatches
            if mismatches:
                integrity_errors.append("working audit artifacts do not match activeVersion: "
                                        + ", ".join(mismatches))
        except (OSError, ValueError, TypeError) as exc:
            integrity_errors.append("cannot verify working audit artifacts: " + str(exc))

    current = None
    if os.path.isfile(state_path):
        try:
            ctx = context_provider(root, codemap, state_path) if context_provider else None
            if ctx is None:
                raise SystemExit("context_provider is required for live verification")
            delta = ctx["sourceDelta"]["counts"]
            current = sum(delta[k] for k in ("added", "removed", "modified")) == 0 \
                and ctx["scan"].get("up_to_date", False)
        except SystemExit as exc:
            integrity_errors.append(str(exc))

    compatibility_values = {
        item.get("compatibilityStatus") for item in semantic_versions
        if item.get("compatibilityStatus")
    }
    if semantic_errors:
        compatibility_status = "semantic-invalid"
    elif compatibility_values == {"current-contract"} or not semantic_versions:
        compatibility_status = "current-contract"
    elif compatibility_values == {"legacy-contract"}:
        compatibility_status = "legacy-contract"
    else:
        compatibility_status = "mixed-contracts"
    errors = integrity_errors + semantic_errors

    return {
        "valid": not errors,
        "integrityValid": not integrity_errors,
        "semanticValid": not semantic_errors,
        "compatibilityStatus": compatibility_status,
        "versions": semantic_versions,
        "versionCount": len(listed),
        "latestVersion": index.get("latestVersion"),
        "activeVersion": active,
        "workingAuditMatchesActive": live_matches_active,
        "currentSourceMatchesLatest": current,
        "errors": errors,
    }
