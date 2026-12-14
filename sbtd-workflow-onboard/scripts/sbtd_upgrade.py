"""Onboard upgrade alignment engine: sealed plans, guarded apply, verify, recovery.

This module owns the upgrade core. ``sbtd_upgrade_inventory`` builds the
payload baseline and skill/AGENTS resources, ``sbtd_upgrade_hosts`` validates
host domains and binds Graft retirement without installing or probing Graft,
and ``sbtd_upgrade_cli`` owns the public CLI envelope. Everything here returns JSON-safe
dictionaries; refusals raise the existing sanitized ``ContractError``.

Two digest families are kept strictly separate:

- Semantic (payload) states come only from the inventory module's
  ``payload_directory_state`` / ``payload_file_state`` helpers. They are
  stable under cache churn and seal plans, receipts, intents and recovery
  expectations; they decide drift, alignment and retry reconciliation.
- Mechanical states are fresh ``sbtd_migration_files.snapshot`` results
  taken immediately before each primitive call and passed as ``expected``
  to ``backup_reference`` / ``install_reference`` / ``write_file`` /
  ``remove_reference``. The two families are never compared to each other.

Security semantics, by design:

- A plan seals the baseline, the canonical scope (normalized once through
  the inventory provider's strict ``normalize_scope``: checked absolute
  paths with their literal spelling, canonical host platforms such as
  oh-my-pi -> omp), the private backup
  root and every resource identity. The ``plan_id`` binds one confirmation
  to that sealed set; it is not authentication and never authorizes
  arbitrary paths.
- Apply re-derives resource identities from the sealed scope and the
  current validated sources. A self-consistent plan whose resources were
  edited and re-hashed (paths, desired content, source pins) is rejected
  as plan-stale; the sealed skill/AGENTS decision must also match the
  documented classification/decision rule, so flipping a preserve into a
  replace requires editing the user's own scope decisions, which the
  confirmation binds.
- Every mutation batch runs in an isolated subprocess executed from a
  complete staged copy of the current package inside the private vault.
  The staged copy is digest-bound to the sealed baseline source state, so
  the running package may itself be an upgrade target without ever
  lazy-importing a mixed old/new module set. Host rendering keeps its
  anchor at the real package root; rendered configuration never points
  into the vault.
- The whole resource set is preflighted (overlap, vault disjointness,
  live before-states, complete original backups) before the first write.
  Each write is preceded by an immutable persisted intent and followed by
  a measured after-state and an immutable cumulative receipt. Original
  backups are never destroyed by the engine.
- Retry skips completed resources only when their recorded outcome still matches.
  To reconcile a pending write, the saved publication proof must bind this
  attempt and the live object. Intent and matching bytes alone do not prove
  who installed a Skill or AGENTS file. Preserve the target and vault if the
  process stopped after publication but before it saved that proof.
- Recovery covers only resources this batch actually changed, re-seals
  the current after-state, requires its own confirmation, refuses live
  drift (unknown changes are never overwritten) and restores backups
  without deleting them.
  Recovery continuation requires an attempt-bound native publication witness;
  matching bytes, permissions, or absence cannot replace that witness.
- A failure escaping the mutation region (intent/receipt persistence or an
  isolated executor crash) is re-raised with ``details["batch"]`` binding
  the plan or recovery identity, the private backup root, the latest
  trusted checkpoint receipt path and the measured-or-unknown mutation
  state. The bound checkpoint is recovery evidence, never the failed
  attempt's success; pre-write validation failures carry no batch evidence
  and keep the plain pre-write blocked surface.
- Verify is read-only: measure managed payloads and retirement outcomes against
  sealed states. Host protocol and Skill evidence come from ``verify_hosts``
  as a separate dimension. Retired MCP and shell writes are not verifiable.
  A preserve exception prevents complete alignment; without an explicit
  probe no host loading is claimed.

No cross-domain atomic transaction is claimed: resources are written one
at a time with per-resource receipts.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import secrets
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, nullcontext
from functools import partial
from pathlib import Path
from typing import Any, NoReturn

from onboard_contracts import ContractError, canonical_json_bytes
from sbtd_cleanup_targets import strict_json_object
from sbtd_external_notices import NOTICE_DIR, copy_notices
from sbtd_migration_files import (
    RetainedObjectError,
    _canonical,
    _hash_file,
    _hash_stream,
    _lstat,
    _require_plain_linux_file_acl,
    _require_plain_posix_permissions,
    _require_same_observation,
    _snapshot_darwin_file_provenance,
    backup_reference,
    bind_replacement_backup,
    directory_snapshot,
    install_reference,
    preflight_posix_permissions,
    read_file,
    remove_reference,
    rename_directory_exclusive,
    replacement_custody_path,
    require_private_directory,
    restore_directory_reference,
    save_document,
    snapshot,
    withdraw_directory_reference,
    write_file,
)
from sbtd_project import TaskDataError, open_regular_file
from sbtd_retirement_paths import HISTORY_DIRS, LEGACY_LAUNCHER_RELATIVE
from sbtd_skill_layout import copy_skill_tree, layout_path, skill_layout
from sbtd_upgrade_paths import path_contains, paths_overlap, relative_to_directory, same_file_entry

__all__ = [
    "apply_recovery",
    "apply_upgrade",
    "plan_recovery",
    "plan_upgrade",
    "prepare_probe_link_authorization",
    "save_plan",
    "verify_upgrade",
]

# Upgrade and upgrade recovery require the final native original/backup guards.
INSTALLER_WRITE_CONTRACT = 3

PLAN_SCHEMA = "upgrade-plan"
RECEIPT_SCHEMA = "upgrade-receipt"
VERIFICATION_SCHEMA = "upgrade-verification"
RECOVERY_PLAN_SCHEMA = "upgrade-recovery-plan"
RECOVERY_RECEIPT_SCHEMA = "upgrade-recovery-receipt"

_HEX = frozenset("0123456789abcdef")
_ABSENT = {"type": "absent", "checksum": None}
_STATE_TYPES = ("absent", "file", "directory")
_RETIREMENT_WRITES = ("succeeded", "reconciled", "skipped-complete")
_POSIX_OWNER = "posix_owner"
_POSIX_OWNER_AFTER = "posix_owner_after"
_WINDOWS_ACL = "windows_acl_digest"
_WINDOWS_ACL_AFTER = "windows_acl_digest_after"
_DARWIN_PROVENANCE = "darwin_provenance"
_DARWIN_PROVENANCE_AFTER = "darwin_provenance_after"
_RETIREMENT_ACCESS = (
    (_WINDOWS_ACL, _WINDOWS_ACL_AFTER),
    (_POSIX_OWNER, _POSIX_OWNER_AFTER),
    (_DARWIN_PROVENANCE, _DARWIN_PROVENANCE_AFTER),
)
_RESOURCE_KINDS = ("skill", "agents", "mcp", "shell", "retirement")
_CLASSIFICATIONS = (
    "missing",
    "current",
    "known-old",
    "unknown-drift",
    "identity-conflict",
)
_DECISIONS = ("install", "keep", "replace", "preserve", "blocked")
_WRITABLE = ("install", "replace")
_RESULT_TOKENS = (
    "succeeded",
    "reconciled",
    "skipped-complete",
    "kept",
    "preserved",
    "failed",
    "pending",
)
_STEP_RESULT_TOKENS = (
    "succeeded",
    "reconciled",
    "skipped-complete",
    "failed",
    "pending",
)
_COMPLETED_TOKENS = ("succeeded", "reconciled", "skipped-complete")
_DISPOSAL_UNVERIFIED = "retirement-disposal-unverified"


def _fail(code: str, message: str, *, exit_code: int = 2) -> NoReturn:
    raise ContractError(code, message, exit_code=exit_code)


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _bytes_digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# ---------------------------------------------------------------------------
# Strict document decoding and validation
# ---------------------------------------------------------------------------


def _strict_loads(raw: bytes) -> dict[str, Any]:
    try:
        return strict_json_object(raw)
    except (UnicodeDecodeError, TypeError, ValueError) as error:
        raise ContractError(
            "invalid-json", "document is not a strict finite JSON object"
        ) from error


def _load_document_file(path: Path) -> dict[str, Any]:
    state = snapshot(path)
    if state["type"] != "file":
        _fail("invalid-document", "referenced document is not a regular file")
    return _strict_loads(read_file(path, state))


def _expect_mapping(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        _fail("invalid-document", f"{what} must be a JSON object")
    return dict(value)


def _expect_hex(value: Any, what: str) -> str:
    if not (
        isinstance(value, str) and len(value) == 64 and _HEX.issuperset(value)
    ):
        _fail(
            "invalid-document", f"{what} must be a lowercase SHA-256 hex digest"
        )
    return value


def _expect_state(value: Any, what: str) -> dict[str, Any]:
    state = _expect_mapping(value, what)
    if set(state) != {"type", "checksum"}:
        _fail("invalid-document", f"{what} must carry exactly type and checksum")
    kind = state["type"]
    checksum = state["checksum"]
    if kind not in _STATE_TYPES:
        _fail(
            "invalid-document",
            f"{what} state type is not absent, file or directory",
        )
    if kind == "absent":
        if checksum is not None:
            _fail(
                "invalid-document", f"{what} absent state cannot carry a checksum"
            )
    else:
        _expect_hex(checksum, f"{what} checksum")
    return {"type": kind, "checksum": checksum}


def _validate_file_permission_fields(row: Mapping[str, Any], what: str) -> None:
    if _WINDOWS_ACL in row or _WINDOWS_ACL_AFTER in row:
        _expect_hex(row.get(_WINDOWS_ACL), f"{what} Windows ACL digest")
    if row.get(_WINDOWS_ACL_AFTER) is not None:
        _expect_hex(row[_WINDOWS_ACL_AFTER], f"{what} after-state Windows ACL digest")
    for key in (_POSIX_OWNER, _POSIX_OWNER_AFTER):
        if key not in row and (key == _POSIX_OWNER_AFTER or _POSIX_OWNER_AFTER not in row):
            continue
        owner = row.get(key)
        if key == _POSIX_OWNER_AFTER and owner is None:
            continue
        if not isinstance(owner, list) or len(owner) != 2 or any(type(value) is not int or value < 0 for value in owner):
            _fail("invalid-document", f"{what} POSIX owner and group must be a pair of IDs")
    for key in (_DARWIN_PROVENANCE, _DARWIN_PROVENANCE_AFTER):
        if row.get(key) is not None:
            _expect_hex(row[key], f"{what} Darwin provenance")


def _expect_file_identity(value: Any) -> list[int] | str:
    if os.name == "nt":
        valid = (
            isinstance(value, str) and len(value) == 48 and all(char in _HEX for char in value)
            and any(char != "0" for char in value[16:])
        )
    else:
        valid = (
            isinstance(value, list) and len(value) == 2 and all(type(item) is int for item in value)
            and value[1] > 0
        )
    if not valid:
        _fail("invalid-document", "retirement requires a sealed file identity")
    return value


def _expect_abs_path(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value:
        _fail(
            "invalid-document",
            f"{what} must be a non-empty absolute path string",
        )
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        _fail("unsafe-path", f"{what} must be a canonical absolute path")
    return str(path)




def _expect_reference(value: Any, what: str) -> dict[str, Any]:
    reference = _expect_mapping(value, what)
    if set(reference) != {"path", "state"}:
        _fail("invalid-document", f"{what} must carry exactly path and state")
    path = _expect_abs_path(reference["path"], f"{what} path")
    state = _expect_state(reference["state"], f"{what} state")
    if state["type"] == "absent":
        _fail(
            "invalid-document", f"{what} state must describe a present object"
        )
    return {"path": path, "state": state}


def _validate_baseline(value: Any) -> dict[str, Any]:
    baseline = _expect_mapping(value, "baseline")
    if not isinstance(baseline.get("baseline_id"), str) or not baseline["baseline_id"]:
        _fail("invalid-inventory", "baseline must carry a non-empty baseline_id")
    source = _expect_mapping(baseline.get("source"), "baseline.source")
    source_path = _expect_abs_path(source.get("path"), "baseline.source.path")
    source_state = _expect_state(source.get("state"), "baseline.source.state")
    if source_state["type"] != "directory":
        _fail("invalid-inventory", "baseline source must be a directory state")
    return {**baseline, "source": {"path": source_path, "state": source_state}}


def _validate_source(value: Any, what: str) -> dict[str, Any]:
    """Resource source: absolute path string or a {"path","state"} reference."""
    if isinstance(value, str):
        return {"path": _expect_abs_path(value, what), "state": None}
    reference = _expect_mapping(value, what)
    if set(reference) - {"path", "state"} or "path" not in reference:
        _fail("invalid-inventory", f"{what} must carry path and optional state")
    path = _expect_abs_path(reference["path"], f"{what} path")
    state = reference.get("state")
    if state is not None:
        state = _expect_state(state, f"{what} state")
        if state["type"] == "absent":
            _fail("invalid-inventory", f"{what} state must describe a payload")
    return {"path": path, "state": state}


def _validate_resource(value: Any, what: str) -> dict[str, Any]:
    resource = _expect_mapping(value, what)
    required = {
        "id",
        "kind",
        "target",
        "source",
        "before",
        "desired",
        "classification",
        "decision",
        "details",
    }
    if required - set(resource):
        _fail("invalid-inventory", f"{what} is missing required resource fields")
    if not isinstance(resource["id"], str) or not resource["id"]:
        _fail("invalid-inventory", f"{what} id must be a non-empty string")
    if resource["kind"] not in _RESOURCE_KINDS:
        _fail("invalid-inventory", f"{what} kind is not a known resource kind")
    target = _expect_abs_path(resource["target"], f"{what} target")
    source = _validate_source(resource["source"], f"{what} source")
    before = _expect_state(resource["before"], f"{what} before")
    desired = resource["desired"]
    if desired is not None:
        desired = _expect_state(desired, f"{what} desired")
        if desired["type"] == "absent" and resource.get("kind") != "retirement":
            _fail(
                "invalid-inventory",
                f"{what} desired state must describe a payload",
            )
    if resource["classification"] not in _CLASSIFICATIONS:
        _fail("invalid-inventory", f"{what} classification is not recognized")
    decision = resource["decision"]
    if decision not in _DECISIONS:
        _fail("invalid-inventory", f"{what} decision is not recognized")
    if not isinstance(resource["details"], Mapping):
        _fail("invalid-inventory", f"{what} details must be an object")
    _validate_file_permission_fields(resource["details"], what)
    if decision in _WRITABLE and desired is None:
        _fail(
            "invalid-inventory",
            f"{what} a writable decision requires a desired state",
        )
    if decision in ("keep",) and desired is None:
        _fail(
            "invalid-inventory",
            f"{what} a kept resource requires a desired state",
        )
    if decision == "install" and before["type"] != "absent":
        _fail("invalid-inventory", f"{what} install requires an absent before-state")
    if decision == "replace" and before["type"] == "absent":
        _fail(
            "invalid-inventory", f"{what} replace requires a present before-state"
        )
    return {
        **resource,
        "target": target,
        "source": source,
        "before": before,
        "desired": desired,
        "details": dict(resource["details"]),
    }


def _expected_decision(
    classification: str, decisions: Mapping[str, Any], target: str
) -> str:
    """Documented skill/AGENTS classification/decision rule.

    Mirrors the inventory module: missing installs (an explicit preserve is
    honored); current keeps; known-old and unknown-drift follow the sealed
    scope decision and block without one; identity-conflict blocks and may
    only be preserved, never approved as replace. Host resources derive
    their decisions in the host module from the same sealed scope.
    """
    choice = decisions.get(target)
    if classification == "missing":
        return "preserve" if choice == "preserve" else "install"
    if classification == "current":
        return "keep"
    if classification == "identity-conflict":
        return "preserve" if choice == "preserve" else "blocked"
    if choice == "replace":
        return "replace"
    if choice == "preserve":
        return "preserve"
    return "blocked"


def _scope_decisions(scope: Mapping[str, Any]) -> dict[str, str]:
    raw = scope.get("decisions", {})
    if not isinstance(raw, Mapping):
        _fail("invalid-scope", "scope decisions must be an object keyed by target")
    decisions: dict[str, str] = {}
    for key, value in raw.items():
        target = _expect_abs_path(key, "scope decision target")
        if value not in ("replace", "preserve"):
            _fail("invalid-scope", "scope decision must be replace or preserve")
        decisions[target] = value
    return decisions


def _validate_scope(value: Any) -> dict[str, Any]:
    scope = _expect_mapping(value, "scope")
    if type(scope.get("schema_version")) is not int or scope["schema_version"] != 1:
        _fail("invalid-scope", "scope schema_version must be 1")
    _scope_decisions(scope)
    return scope

def _canonical_scope(scope: Mapping[str, Any]) -> dict[str, Any]:
    """Canonical provider-normalized scope sealed by every plan.

    The inventory provider checks scope paths and normalizes platform names.
    The host provider binds decisions to the effective config without losing
    the selected spelling used by historical receipts.
    """
    normalize = getattr(_inventory_module(), "normalize_scope", None)
    if normalize is None:
        _fail(
            "inventory-unavailable",
            "the upgrade inventory module does not expose scope normalization",
        )
    normalized = _validate_scope(_strict_loads(canonical_json_bytes(normalize(scope))))
    return _hosts_module()._canonical_host_scope(normalized) if normalized.get("hosts") else normalized


def _selects_supported_host(scope: Mapping[str, Any]) -> bool:
    hosts = scope.get("hosts")
    return isinstance(hosts, list) and any(
        isinstance(host, Mapping) and host.get("platform") in ("codex", "omp") for host in hosts
    )


def _validate_plan(plan: Any) -> tuple[str, dict[str, Any]]:
    document = _expect_mapping(plan, "plan")
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        _fail("invalid-document", "plan schema_version must be 1")
    plan_id = _expect_hex(document.get("plan_id"), "plan_id")
    payload = _expect_mapping(document.get("payload"), "plan payload")
    if payload.get("plan_schema") != PLAN_SCHEMA:
        _fail("invalid-document", "document is not an upgrade plan")
    if _digest(payload) != plan_id:
        _fail(
            "plan-id-mismatch",
            "plan id does not match the canonical payload digest",
            exit_code=3,
        )
    _validate_baseline(payload.get("baseline"))
    scope = _validate_scope(payload.get("scope"))
    _expect_abs_path(payload.get("backup_root"), "plan backup_root")
    if payload.get("status") not in ("planned", "blocked"):
        _fail("invalid-document", "plan status is not planned or blocked")
    resources = payload.get("resources")
    if not isinstance(resources, list) or not resources and (
        payload["status"] != "planned" or not _selects_supported_host(scope)
    ):
        _fail("invalid-document", "only a planned scope with a supported host may seal zero resources")
    for index, resource in enumerate(resources):
        _validate_resource(resource, f"plan resource {index}")
    if not isinstance(payload.get("domains"), list):
        _fail("invalid-document", "plan domains must be a list")
    if "graftRetirement" in payload:
        report = payload["graftRetirement"]
        if (
            not isinstance(report, Mapping) or type(report.get("stop")) is not bool
            or any(
                key in report and (
                    not isinstance(report[key], list) or any(not isinstance(row, dict) for row in report[key])
                )
                for key in ("candidates", "blocked", "preserved", "launcher_bindings")
            )
            or any(
                not isinstance(row.get("path"), str) or not isinstance(row.get("id"), str)
                for row in report.get("candidates", [])
            )
            or ("global_effects" in report and (
                not isinstance(report["global_effects"], list)
                or any(not isinstance(path, str) for path in report["global_effects"])
            ))
        ):
            _fail("invalid-document", "plan retirement disclosure is malformed")
    elif any(resource["kind"] == "retirement" for resource in resources):
        _fail("invalid-document", "a plan without a retirement disclosure cannot authorize retirement resources")
    return plan_id, payload


def _validate_receipt(
    receipt: Any, *, schema: str, id_key: str, list_key: str
) -> tuple[str, dict[str, Any]]:
    document = _expect_mapping(receipt, "receipt")
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        _fail("invalid-document", "receipt schema_version must be 1")
    receipt_id = _expect_hex(document.get(id_key), id_key)
    payload = _expect_mapping(document.get("payload"), "receipt payload")
    if payload.get("receipt_schema") != schema:
        _fail("invalid-document", "receipt schema does not match its phase")
    if _digest(payload) != receipt_id:
        _fail(
            "receipt-id-mismatch",
            "receipt id does not match the canonical payload digest",
            exit_code=3,
        )
    previous = payload.get("previous_receipt_id")
    if previous is not None:
        _expect_hex(previous, "previous_receipt_id")
    sequence = payload.get("sequence")
    if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 0:
        _fail(
            "invalid-document", "receipt sequence must be a non-negative integer"
        )
    if payload.get("status") not in ("complete", "partial", "failed"):
        _fail(
            "invalid-document",
            "receipt status is not complete, partial or failed",
        )
    if not isinstance(payload.get(list_key), list):
        _fail("invalid-document", "receipt results must be a list")
    _expect_abs_path(payload.get("backup_root"), "receipt backup_root")
    return receipt_id, payload


def _validate_upgrade_receipt(receipt: Any) -> tuple[str, dict[str, Any]]:
    receipt_id, payload = _validate_receipt(
        receipt, schema=RECEIPT_SCHEMA, id_key="receipt_id", list_key="resources"
    )
    _expect_hex(payload.get("plan_id"), "receipt plan_id")
    seen: set[str] = set()
    for row in payload["resources"]:
        if not isinstance(row, Mapping) or not isinstance(row.get("id"), str):
            _fail("invalid-document", "a receipt resource row is malformed")
        if row["id"] in seen:
            _fail("invalid-document", "receipt resource ids must be unique")
        seen.add(row["id"])
        _expect_abs_path(row.get("target"), "receipt resource target")
        for key in ("before", "mechanical_before"):
            _expect_state(row.get(key), f"receipt resource {key}")
        for key in ("after", "desired", "mechanical_after"):
            if row.get(key) is not None:
                _expect_state(row[key], f"receipt resource {key}")
        if row.get("result") not in _RESULT_TOKENS:
            _fail("invalid-document", "a receipt resource result is unrecognized")
        if "mutated" not in row or (row["mutated"] is not None and type(row["mutated"]) is not bool):
            _fail("invalid-document", "receipt mutation attribution must be boolean or unknown")
        if "attempt_id" in row:
            _expect_hex(row["attempt_id"], "receipt write attempt")
        if "commit_identity" in row:
            _expect_hex(row["commit_identity"], "receipt committed object identity")
        if row.get("backup_ref") is not None:
            _expect_reference(row["backup_ref"], "receipt resource backup")
        _validate_file_permission_fields(row, "receipt resource")
    return receipt_id, payload


def _validate_recovery_receipt(receipt: Any) -> tuple[str, dict[str, Any]]:
    receipt_id, payload = _validate_receipt(
        receipt,
        schema=RECOVERY_RECEIPT_SCHEMA,
        id_key="recovery_receipt_id",
        list_key="steps",
    )
    _expect_hex(payload.get("recovery_id"), "receipt recovery_id")
    seen: set[str] = set()
    for result in payload["steps"]:
        row = _expect_mapping(result, "recovery result")
        step_id = _expect_hex(row.get("step_id"), "recovery result step_id")
        if step_id in seen or row.get("result") not in _STEP_RESULT_TOKENS:
            _fail("invalid-document", "a recovery result is duplicated or unrecognized")
        seen.add(step_id)
        _validate_file_permission_fields(row, "recovery result")
        if "attempt_id" in row:
            _expect_hex(row["attempt_id"], "recovery write attempt")
            if row["result"] in _COMPLETED_TOKENS and "publication_id" not in row:
                _fail("invalid-document", "a completed recovery attempt needs its native publication")
        if "publication_id" in row:
            _expect_hex(row["publication_id"], "recovery publication ID")
            if "attempt_id" not in row or row["result"] == "pending":
                _fail("invalid-document", "a recovery publication must identify its attempted write")
        if "disposal_error" in row and (
            "publication_id" not in row or row["result"] != "failed" or not isinstance(row["disposal_error"], str)
        ):
            _fail("invalid-document", "a recovery disposal error requires a verified publication")
    return receipt_id, payload


def _validate_step(step: Any, what: str) -> dict[str, Any]:
    row = _expect_mapping(step, what)
    _expect_hex(row.get("step_id"), f"{what} step_id")
    if not isinstance(row.get("resource_id"), str) or not row["resource_id"]:
        _fail(
            "invalid-document", f"{what} resource_id must be a non-empty string"
        )
    _expect_abs_path(row.get("target"), f"{what} target")
    if row.get("action") not in ("restore", "remove"):
        _fail("invalid-document", f"{what} action is not restore or remove")
    expected = _expect_state(row.get("expected_current"), f"{what} expected_current")
    _expect_state(row.get("expected_mechanical"), f"{what} expected_mechanical")
    restore_state = row.get("restore_state")
    if restore_state is not None:
        _expect_state(restore_state, f"{what} restore_state")
    backup_ref = row.get("backup_ref")
    if backup_ref is not None:
        _expect_reference(backup_ref, f"{what} backup_ref")
    if row.get("status") not in ("actionable", "blocked"):
        _fail(
            "invalid-document", f"{what} status is not actionable or blocked"
        )
    parents = row.get("created_parents", [])
    if not isinstance(parents, list):
        _fail("invalid-document", f"{what} created_parents must be a list")
    for parent in parents:
        _expect_abs_path(parent, f"{what} created parent")
        if Path(parent) not in Path(row["target"]).parents or Path(parent).parent == Path(parent):
            _fail("unsafe-path", "a recovery parent lies outside the resource ancestry")
    if row.get("action") == "restore" and restore_state is None:
        _fail("invalid-document", f"{what} restore needs a restore state")
    if expected["type"] == "absent" and row.get("action") != "restore":
        _fail(
            "invalid-document",
            f"{what} expected_current must describe the batch outcome",
        )
    _validate_file_permission_fields(row, what)
    if row.get("kind") == "retirement" and row["status"] == "actionable" and sys.platform == "darwin" and (
        {_DARWIN_PROVENANCE, _DARWIN_PROVENANCE_AFTER} - row.keys()
    ):
        _fail("darwin-metadata-unrecorded", "Darwin recovery requires the sealed original's native metadata")
    if row.get("kind") == "retirement" and row["status"] == "actionable" and expected["type"] == "file":
        _expect_file_identity(row.get("expected_file_identity"))
    return row


def _validate_recovery_plan(plan: Any) -> tuple[str, dict[str, Any]]:
    document = _expect_mapping(plan, "recovery plan")
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        _fail("invalid-document", "recovery plan schema_version must be 1")
    recovery_id = _expect_hex(document.get("recovery_id"), "recovery_id")
    payload = _expect_mapping(document.get("payload"), "recovery plan payload")
    if payload.get("recovery_schema") != RECOVERY_PLAN_SCHEMA:
        _fail("invalid-document", "document is not an upgrade recovery plan")
    if _digest(payload) != recovery_id:
        _fail(
            "plan-id-mismatch",
            "recovery id does not match the canonical payload digest",
            exit_code=3,
        )
    _expect_hex(payload.get("plan_id"), "recovery plan plan_id")
    _expect_hex(payload.get("receipt_id"), "recovery plan receipt_id")
    _expect_abs_path(payload.get("backup_root"), "recovery plan backup_root")
    if payload.get("status") not in ("planned", "blocked"):
        _fail("invalid-document", "recovery plan status is not planned or blocked")
    steps = payload.get("steps")
    if not isinstance(steps, list):
        _fail("invalid-document", "recovery plan steps must be a list")
    for index, step in enumerate(steps):
        _validate_step(step, f"recovery step {index}")
    return recovery_id, payload


# ---------------------------------------------------------------------------
# Lazy provider modules (also the test seam: sys.modules injection)
# ---------------------------------------------------------------------------


def _inventory_module() -> Any:
    try:
        return importlib.import_module("sbtd_upgrade_inventory")
    except ImportError as error:
        raise ContractError(
            "inventory-unavailable",
            "the upgrade inventory module is not importable",
        ) from error


def _hosts_module() -> Any:
    try:
        return importlib.import_module("sbtd_upgrade_hosts")
    except ImportError as error:
        raise ContractError(
            "hosts-unavailable", "the upgrade hosts module is not importable"
        ) from error


def _payload_state(path: Path) -> dict[str, Any]:
    """Semantic state via the inventory payload digest; never snapshot()."""
    probe = snapshot(path)
    if probe["type"] == "absent":
        return dict(_ABSENT)
    inventory = _inventory_module()
    if probe["type"] == "directory":
        state = inventory.payload_directory_state(path)
        expected = "directory"
    else:
        state = inventory.payload_file_state(path)
        expected = "file"
    result = _expect_state(state, "payload state")
    if result["type"] != expected:
        _fail("invalid-inventory", "payload state type disagrees with the target")
    return result


def _retirement_footprint(resources: Sequence[Mapping[str, Any]]) -> tuple[list[str], list[str]]:
    """Use the writable trees and the catalog's already-observed launcher files."""
    roots: list[str] = []
    launchers: set[str] = set()
    legacy_name = Path(LEGACY_LAUNCHER_RELATIVE).name.casefold()
    for resource in resources:
        if resource["kind"] != "skill" or resource["decision"] not in _WRITABLE:
            continue
        root = Path(resource["target"])
        roots.append(str(root))
        launchers.add(str(root / LEGACY_LAUNCHER_RELATIVE))
        for category in ("extra", "changed"):
            rows = resource["details"].get(category)
            if not isinstance(rows, list):
                continue
            for row in rows:
                path = row.get("path") if isinstance(row, Mapping) else None
                if not isinstance(path, str) or "\0" in path:
                    continue
                relative = Path(path)
                if not relative.anchor and ".." not in relative.parts and relative.name.casefold() == legacy_name:
                    launchers.add(str(root / relative))
    return roots, sorted(launchers)


def _evidence_inside_vault(evidence: Sequence[Mapping[str, Any]], vault: Path) -> None:
    for item in evidence:
        for key, value in item.items():
            if key in {"kind", "backup_copies"}:
                continue
            if not isinstance(value, str) or not path_contains(Path(value), vault):
                _fail(
                    "scope-conflict",
                    "retirement evidence must stay inside the private backup root",
                )


def _retirement_planner():
    planner = getattr(_hosts_module(), "plan_retirement", None)
    if not callable(planner):
        _fail("hosts-unavailable", "the upgrade hosts module does not expose retirement planning")
    return planner


def _same_retirement(
    sealed: Mapping[str, Any], fresh: Mapping[str, Any], *, completed_paths: set[str] | None = None,
) -> bool:
    """Historical plans omit the report and gain no targets. A hash is not authority."""
    if "graftRetirement" not in sealed:
        return (
            fresh.get("stop") is False
            and not fresh.get("candidates")
            and not fresh.get("blocked")
            and not completed_paths
        )
    report = sealed["graftRetirement"]
    completed = completed_paths or set()
    candidates = report.get("candidates", [])
    if not completed.issubset(row["path"] for row in candidates):
        return False
    # Manual instructions and preserved registrations are advisory. Bind
    # retirement candidates and stops; resource freshness binds bytes and permissions.
    return (
        report["stop"] == fresh["stop"]
        and canonical_json_bytes(report.get("blocked", [])) == canonical_json_bytes(fresh.get("blocked", []))
        and canonical_json_bytes([row for row in candidates if row["path"] not in completed])
        == canonical_json_bytes(fresh.get("candidates", []))
    )


def _derive_resources(
    scope: Mapping[str, Any],
    package_root: Path | None,
    *,
    host_package_root: Path | None = None,
    vault: Path | None = None,
    completed_originals: Mapping[str, Mapping[str, Any]] | None = None,
    observe_retirement: bool = False,
    directory_faults: set[str] | None = None,
    domain_faults: dict[str, tuple[str, str]] | None = None,
    observed_hosts: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[Any], dict[str, Any], list[str]]:
    completed_targets = sorted(completed_originals or ())
    inventory = _inventory_module().build_inventory(
        scope, package_root=package_root, completed_targets=completed_targets,
        **({"observed_hosts": observed_hosts} if observed_hosts is not None else {}),
    )
    result = _expect_mapping(inventory, "inventory result")
    baseline = _validate_baseline(result.get("baseline"))
    raw_resources = result.get("resources")
    if not isinstance(raw_resources, list):
        _fail("invalid-inventory", "inventory resources must be a list")
    domains = result.get("domains")
    if not isinstance(domains, list):
        _fail("invalid-inventory", "inventory domains must be a list")
    host_root = host_package_root if host_package_root is not None else package_root
    host_resources = (
        _hosts_module().build_host_resources(scope, package_root=host_root, completed_targets=completed_targets)
        if observed_hosts is None and (scope.get("hosts") or scope.get("shell_profiles")) else []
    )
    if not isinstance(host_resources, list):
        _fail("invalid-inventory", "host resources must be a list")
    host_resources = [
        resource for resource in host_resources if not _removed_graft_operation(resource)
    ]
    resources = [
        _validate_resource(resource, f"inventory resource {index}")
        for index, resource in enumerate(raw_resources)
    ] + [
        _validate_resource(resource, f"host resource {index}")
        for index, resource in enumerate(host_resources)
    ]
    retirement, disclosure, config_paths = _derive_retirement(
        scope, resources, vault, completed_originals, observe=observe_retirement, directory_faults=directory_faults,
        domain_faults=domain_faults, observed_hosts=observed_hosts,
    )
    return baseline, resources + retirement, domains, disclosure, config_paths


def _derive_retirement(
    scope: Mapping[str, Any], resources: Sequence[Mapping[str, Any]], vault: Path | None,
    completed_originals: Mapping[str, Mapping[str, Any]] | None = None,
    *, observe: bool = False, directory_faults: set[str] | None = None,
    domain_faults: dict[str, tuple[str, str]] | None = None,
    observed_hosts: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[str]]:
    evidence = scope.get("retirement_evidence", [])
    if not isinstance(evidence, list):
        _fail("invalid-scope", "retirement evidence must be a list")
    if evidence:
        if vault is None:
            _fail("scope-conflict", "retirement evidence requires the private backup root")
        _evidence_inside_vault(evidence, vault)
    # Read-only verification observes dependencies without a hypothetical write.
    roots, launchers = ([], []) if observe else _retirement_footprint(resources)
    try:
        retirement = _retirement_planner()(
            scope,
            vault=None if vault is None else str(vault),
            evidence=evidence,
            replacement_roots=roots,
            retiring_launchers=launchers,
            completed_originals=completed_originals,
            directory_faults=directory_faults,
            **({"domain_faults": domain_faults} if domain_faults is not None else {}),
            **({"observed_hosts": observed_hosts} if observed_hosts is not None else {}),
        )
    except (ContractError, OSError) as error:
        reason = error.code if isinstance(error, ContractError) else "read-failed"
        if not observe or reason not in {"read-failed", "unsafe-path", "state-conflict", "permissions-unproven", "invalid-config"}:
            raise
        return [], {"stop": True, "stop_reason": reason, "candidates": [], "blocked": [], "preserved": []}, []
    if not isinstance(retirement, Mapping):
        _fail("invalid-inventory", "retirement planning must return an object")
    extra = retirement.get("resources") or []
    if not isinstance(extra, list):
        _fail("invalid-inventory", "retirement resources must be a list")
    rows = [
        _validate_resource(resource, f"retirement resource {index}")
        for index, resource in enumerate(extra)
    ]
    disclosure = retirement.get("disclosure")
    if not isinstance(disclosure, Mapping) or type(disclosure.get("stop")) is not bool:
        _fail("invalid-inventory", "retirement disclosure is missing")
    config_paths = retirement.get("config_paths")
    if not isinstance(config_paths, list):
        _fail("invalid-inventory", "retirement config paths must be a list")
    return rows, dict(disclosure), [
        _expect_abs_path(path, "selected retirement config path") for path in config_paths
    ]


# ---------------------------------------------------------------------------
# Overlap preflight and identity comparison
# ---------------------------------------------------------------------------


def _preflight_set(resources: list[dict[str, Any]], vault: Path) -> None:
    targets = [Path(resource["target"]) for resource in resources]
    ids: set[str] = set()
    for index, target in enumerate(targets):
        resource_id = resources[index]["id"]
        if resource_id in ids:
            _fail("resource-overlap", "two resources share one stable id")
        ids.add(resource_id)
        for other in targets[index + 1 :]:
            if paths_overlap(target, other):
                _fail(
                    "resource-overlap",
                    "upgrade targets must never be equal or nested",
                )
        if paths_overlap(target, vault):
            _fail(
                "backup-root-overlap",
                "the private backup root and an upgrade target overlap",
            )
    for resource in resources:
        source = Path(resource["source"]["path"])
        if paths_overlap(source, vault):
            _fail(
                "backup-root-overlap",
                "the private backup root and an upgrade source overlap",
            )


def _preflight_read_only_targets(
    resources: Sequence[Mapping[str, Any]], scope: Mapping[str, Any], config_paths: Sequence[str],
    *disclosures: Mapping[str, Any],
) -> None:
    targets = [
        Path(row["target"]) for row in resources
        if row["kind"] in ("skill", "agents") and row["decision"] in _WRITABLE
    ]
    if not targets:
        return
    protected = set(config_paths)
    protected.update(host["config"] for host in scope.get("hosts", []))
    protected.update(profile["path"] for profile in scope.get("shell_profiles", []))
    protected.update(path for path, choice in _scope_decisions(scope).items() if choice == "preserve")
    protected.update(
        row["path"] for report in disclosures for row in report.get("preserved", [])
        if row.get("role") == "agents-fence" and isinstance(row.get("path"), str)
    )
    projects = {root for host in scope.get("hosts", []) for root in host.get("project_roots", [])}
    history = [Path(root) / name for root in projects for name in HISTORY_DIRS]
    paths = [_canonical(Path(path)) for path in sorted(protected)]
    # A historical link is protected as a directory entry, not as its target.
    paths.extend(path for path in history if _lstat(path) is not None)
    # Exact retirement edits have a separate ownership and preserve gate.
    for target in targets:
        if any(paths_overlap(target, path) for path in paths):
            _fail("resource-overlap", "an upgrade write overlaps a selected read-only path")


def _source_identity(resource: Mapping[str, Any], package_path: str) -> dict[str, Any]:
    source = resource["source"]
    if resource["kind"] in ("mcp", "shell"):
        return {"path": source["path"], "state": source["state"]}
    try:
        relative: str | None = (
            Path(source["path"]).relative_to(Path(package_path)).as_posix()
        )
    except ValueError:
        relative = None
    return {
        "path": relative if relative is not None else source["path"],
        "state": source["state"],
    }


def _relative_package_path(path: str, package_path: str) -> str:
    """Normalize package-internal pins without changing durable target paths."""
    try:
        return Path(path).relative_to(Path(package_path)).as_posix()
    except ValueError:
        return path



def _identity_view(resource: Mapping[str, Any], package_path: str) -> dict[str, Any]:
    """Batch-invariant identity: what is installed where from which payload."""
    view = {
        "id": resource["id"],
        "kind": resource["kind"],
        "target": resource["target"],
        "source": _source_identity(resource, package_path),
        "desired": resource["desired"],
    }
    for extra in ("host", "profile"):
        if extra in resource:
            view[extra] = resource[extra]
    details = resource["details"]
    view["bindings"] = {
        key: details[key] for key in ("package_root", "runtime", "launcher_source", "onboard_payload_digest", "shell", "bin", "command_identity", "runtime_cli_targets")
        if key in details
    }
    if isinstance(view["bindings"].get("launcher_source"), Mapping):
        launcher_source = view["bindings"]["launcher_source"]
        view["bindings"]["launcher_source"] = {
            **launcher_source,
            "path": _relative_package_path(launcher_source["path"], package_path),
        }
    if isinstance(view["bindings"].get("package_root"), str):
        view["bindings"]["package_root"] = "."
    if "launcher" in details:
        launcher = details["launcher"]
        view["bindings"]["launcher"] = {
            key: launcher[key] for key in ("path", "desired") if key in launcher
        }
    if resource["kind"] == "retirement":
        view.update(before=resource["before"], classification=resource["classification"], decision=resource["decision"])
        # The inspection report also covers sibling targets, which can already
        # be retired. Bind the exact candidate and effects for this target.
        view["bindings"]["retirement"] = {key: value for key, value in details.items() if key != "report"}
    if "effective_inputs" in details:
        view["bindings"]["effective_inputs"] = [
            dependency for dependency in details["effective_inputs"]
            if dependency["path"] != resource["target"]
        ]
    return view


def _check_plan_fresh(
    sealed: list[dict[str, Any]],
    recomputed: list[dict[str, Any]],
    sealed_baseline: Mapping[str, Any],
    fresh_baseline: Mapping[str, Any],
) -> None:
    if sealed_baseline["baseline_id"] != fresh_baseline["baseline_id"]:
        _fail(
            "plan-stale", "the package baseline changed since the plan was sealed"
        )
    if sealed_baseline["source"]["state"] != fresh_baseline["source"]["state"]:
        _fail(
            "plan-stale", "the package source changed since the plan was sealed"
        )
    sealed_map = {resource["id"]: resource for resource in sealed}
    fresh_map = {resource["id"]: resource for resource in recomputed}
    if set(sealed_map) != set(fresh_map):
        _fail(
            "plan-stale", "the derived resource set differs from the sealed plan"
        )
    sealed_package = sealed_baseline["source"]["path"]
    fresh_package = fresh_baseline["source"]["path"]
    for resource_id, sealed_resource in sealed_map.items():
        if _identity_view(sealed_resource, sealed_package) != _identity_view(
            fresh_map[resource_id], fresh_package
        ):
            _fail(
                "plan-stale",
                "a sealed resource identity differs from a fresh derivation",
            )
        if sealed_resource["kind"] == "retirement" and _retired_registrations(sealed_resource) != (
            _retired_registrations(fresh_map[resource_id])
        ):
            _fail("plan-stale", "the original registration observations differ from a fresh derivation")


def _unfinished_resources(
    payload: Mapping[str, Any], fresh: Sequence[Mapping[str, Any]], disclosure: Mapping[str, Any],
    completed: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    missing = set(completed) - {row["id"] for row in fresh}
    if not _same_retirement(payload, disclosure, completed_paths={completed[key]["target"] for key in missing}):
        _fail("plan-stale", "retirement disclosure differs from a fresh derivation")
    return [row for row in payload["resources"] if row["id"] not in missing]


def _upgrade_launcher_bindings(
    scope: Mapping[str, Any], resources: Sequence[Mapping[str, Any]],
    completed_targets: Sequence[str] = (), sealed: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    targets = {
        row["target"] for row in resources
        if row["kind"] == "skill" and row["decision"] == "replace" and row["before"]["type"] == "directory"
    }
    pairs = scope.get("retirement_bindings", [])
    expected = [binding for binding in sealed or () if binding["target"] in targets]
    writer_pairs = pairs
    if sealed is not None:
        referenced = {
            (retirement["plan_ref"]["path"], retirement["receipt_ref"]["path"])
            for binding in expected for domain in binding["domains"]
            if (retirement := domain["retirement"]) is not None
        }
        writer_pairs = [pair for pair in pairs if tuple(pair) in referenced]
    if not targets and not writer_pairs:
        return []
    from sbtd_launcher_retirement import _match_domain_pair, bind_launcher_retirements, live_launchers

    roots = [Path(target) for target in sorted(targets)]
    if not writer_pairs and not expected and not any(live_launchers(target) for target in roots):
        return []
    hosts = _hosts_module()
    observations = hosts.upgrade_launcher_observation_domains(pairs, environ=os.environ) if pairs else {}
    selected = hosts.selected_upgrade_launcher_domains(
        hosts._scope_hosts(scope, completed_targets=completed_targets), tuple(observations.values()), environ=os.environ,
    )
    passive = []
    if sealed is not None and len(writer_pairs) != len(pairs):
        # Keep the completed target's exact domain, but never use its receipt
        # as write proof for a different, still-live launcher.
        completed_domains = {
            (retirement["plan_ref"]["path"], retirement["receipt_ref"]["path"]): domain
            for binding in sealed if binding["target"] not in targets
            for domain in binding["domains"] if (retirement := domain["retirement"]) is not None
        }
        for pair, proof in observations.items():
            if pair in referenced:
                continue
            domain = completed_domains.get(pair)
            if domain is None:
                _fail("plan-stale", "a launcher observation does not match a sealed retirement domain")
            _match_domain_pair(domain, proof)
            passive.append({key: proof[key] for key in ("host", "configs", "projects", "context")})
    bindings = bind_launcher_retirements(
        writer_pairs, targets=roots, environ=os.environ, selected=[*passive, *selected],
        allowed_paths={row["target"] for row in resources if row["kind"] == "retirement" and row["decision"] in _WRITABLE},
        projects=sorted({project for host in selected for project in host["projects"]}),
    )
    if sealed is not None and canonical_json_bytes(bindings) != canonical_json_bytes(expected):
        _fail("plan-stale", "the selected launcher domains differ from the sealed withdrawal")
    return bindings


def _preflight_launcher_binding_targets(
    resources: Sequence[Mapping[str, Any]], bindings: Sequence[Mapping[str, Any]],
) -> None:
    # WindowsPath equality folds case even for distinct NTFS entries.
    watched: set[str] = set()
    independent: set[str] = set()
    for binding in bindings:
        for domain in binding["domains"]:
            watched.update(domain["watched"])
            for root in domain["projects"]:
                project = Path(root)
                watched.add(str(project / "AGENTS.md"))
                watched.update(str(path) for name in HISTORY_DIRS if _lstat(path := project / name) is not None)
            if (retirement := domain["retirement"]) is not None:
                independent.add(str(Path(retirement["plan_ref"]["path"]).parent))
                independent.update(retirement["retired_paths"])
    independent_paths = list(map(Path, independent))
    watched_paths = [Path(path) for path in watched if path not in independent]
    for row in resources:
        if row["decision"] not in _WRITABLE:
            continue
        target = Path(row["target"])
        if any(paths_overlap(target, path) for path in independent_paths) or (
            row["kind"] != "retirement" and any(paths_overlap(target, path) for path in watched_paths)
        ):
            _fail("resource-overlap", "an upgrade write overlaps a bound retirement path")


def _preflight_retirement_file_acls(resources: Sequence[Mapping[str, Any]]) -> None:
    if sys.platform.startswith("linux"):
        for row in resources:
            if row["kind"] == "retirement" and row["decision"] in _WRITABLE:
                _require_plain_linux_file_acl(Path(row["target"]))


def _rederive_upgrade(
    payload: Mapping[str, Any], package: Path | None, vault: Path,
    completed: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    baseline, fresh, _domains, disclosure, config_paths = _derive_resources(
        payload["scope"], package, host_package_root=package, vault=vault,
        completed_originals={row["target"]: row["backup_ref"] for row in completed.values()},
    )
    remaining = _unfinished_resources(payload, fresh, disclosure, completed)
    _check_plan_fresh(remaining, fresh, payload["baseline"], baseline)
    _preflight_retirement_file_acls(fresh)
    _preflight_read_only_targets(remaining, payload["scope"], config_paths, disclosure, payload.get("graftRetirement", {}))
    bindings = _upgrade_launcher_bindings(
        payload["scope"], fresh, sorted(row["target"] for row in completed.values()),
        payload.get("graftRetirement", {}).get("launcher_bindings", []),
    )
    _preflight_launcher_binding_targets(remaining, bindings)
    return baseline, fresh


def _require_upgrade_withdrawal_clear(
    payload: Mapping[str, Any], resource: Mapping[str, Any], vault: Path,
    results: Sequence[Mapping[str, Any]],
    *, after_withdrawal: bool = False,
) -> None:
    scope = payload["scope"]
    # Completed retirements may have removed the only observation binding a
    # selected host to this launcher. Reuse their preserved originals.
    originals = {
        row["target"]: row["backup_ref"] for row in results
        if row["kind"] == "retirement" and row["result"] in _RETIREMENT_WRITES
    }
    _, disclosure, config_paths = _derive_retirement(scope, (resource,), vault, originals)
    if not _same_retirement(payload, disclosure, completed_paths=set(originals)):
        _fail("plan-stale", "retirement disclosure changed before withdrawing or publishing the Skill")
    _preflight_read_only_targets((resource,), scope, config_paths, disclosure, payload.get("graftRetirement", {}))
    from sbtd_launcher_retirement import require_launcher_retirements

    require_launcher_retirements(
        payload.get("graftRetirement", {}).get("launcher_bindings", []),
        target=Path(resource["target"]), environ=os.environ, after_withdrawal=after_withdrawal,
    )


def _check_decisions(payload: Mapping[str, Any]) -> None:
    decisions = _scope_decisions(payload["scope"])
    for resource in payload["resources"]:
        expected = _expected_decision(
            resource["classification"], decisions, resource["target"]
        )
        if resource["kind"] in ("mcp", "shell"):
            if resource["classification"] == "missing":
                expected = "install"
            elif resource["classification"] == "identity-conflict":
                expected = "blocked"
        if resource["kind"] == "retirement":
            if resource["classification"] == "identity-conflict":
                expected = "blocked"
            elif resource["classification"] == "known-old":
                if decisions.get(resource["target"]) == "preserve":
                    _fail("decision-conflict", "retirement conflicts with the sealed preserve decision")
                expected = "replace"
            elif resource["classification"] == "current":
                expected = "keep"
            if resource["decision"] in _WRITABLE:
                _retirement_binding(resource)
                _expect_file_identity(resource["details"].get("identity_before"))
        if resource["decision"] in _WRITABLE and resource["before"] == resource["desired"]:
            _fail("plan-inconsistent", "a semantically current resource cannot be approved as a write")
        if resource["decision"] != expected:
            _fail(
                "plan-inconsistent",
                "a sealed decision contradicts the documented decision rule",
            )
    if payload["status"] == "blocked" or any(
        resource["decision"] == "blocked" for resource in payload["resources"]
    ):
        _fail(
            "blocked-resource",
            "the plan seals blocked resources; resolve the scope decisions first",
        )


# ---------------------------------------------------------------------------
# Vault layout and immutable document persistence
# ---------------------------------------------------------------------------


def _ensure_private_subdir(vault: Path, name: str) -> Path:
    return require_private_directory(vault / name, create=True)


def _upgrade_lock_path(vault: Path, plan_id: str) -> Path:
    return vault / f"upgrade-execution-{plan_id}.lock"


@contextmanager
def _upgrade_execution_lock(vault: Path, plan_id: str) -> Iterator[str]:
    """Exclusive creation serializes this transaction; never reclaim a stale lock."""
    lock = _upgrade_lock_path(vault, plan_id)
    try:
        lock.mkdir(mode=0o700)
    except FileExistsError:
        _fail("upgrade-plan-busy", "another writer holds the private upgrade plan lock")
    except OSError:
        _fail("upgrade-lock-unavailable", "the private upgrade plan lock cannot be created")
    owned = None
    try:
        try:
            owned = lock.lstat()
            if not owned.st_ino or not stat.S_ISDIR(owned.st_mode):
                _fail("upgrade-lock-unavailable", "the private upgrade plan lock identity is unavailable")
            if os.name == "nt":
                from sbtd_migration_files import _windows_make_private

                if not _windows_make_private(lock):
                    _fail("upgrade-lock-unavailable", "the new upgrade plan lock cannot be made private")
            require_private_directory(lock)
            token = secrets.token_hex(32)
            with (lock / "handoff").open("x", encoding="ascii") as handle:
                handle.write(token)
        except OSError:
            _fail("upgrade-lock-unavailable", "the private upgrade plan lock cannot be prepared")
        yield token
    finally:
        try:
            if owned is not None and owned.st_ino and os.path.samestat(owned, lock.lstat()):
                (lock / "handoff").unlink(missing_ok=True)
                (lock / "claimed").unlink(missing_ok=True)
                lock.rmdir()
        except OSError:
            # An unreleased lock blocks later writers; do not remove another lock.
            pass


def _claim_upgrade_lock(vault: Path, plan_id: str) -> None:
    """Claim the publishing parent's one-use handoff without acquiring its lock again."""
    handoff = require_private_directory(_upgrade_lock_path(vault, plan_id)) / "handoff"
    try:
        token = sys.stdin.read(65)
        if len(token) == 64 and secrets.compare_digest(token.encode("utf-8"), handoff.read_bytes()):
            handoff.rename(handoff.with_name("claimed"))
            return
    except (OSError, UnicodeError):
        pass
    _fail("upgrade-lock-unavailable", "the isolated executor has no valid upgrade lock handoff")


def _save_once(
    path: Path, document: Mapping[str, Any], vault: Path
) -> dict[str, Any]:
    """Immutable save; an existing identical document is reused, never rewritten."""
    state = snapshot(path)
    if state["type"] == "absent":
        return save_document(path, document, private_root=vault)
    existing = read_file(path, state)
    if existing != canonical_json_bytes(document):
        _fail(
            "state-conflict",
            "an immutable vault document already holds different content",
        )
    return {"path": str(path), "state": state}


def _receipt_document(payload: Mapping[str, Any], id_key: str) -> dict[str, Any]:
    receipt_id = _digest(payload)
    prefix = "upgrade-receipt" if id_key == "receipt_id" else "upgrade-recovery-receipt"
    return {
        "schema_version": 1,
        "receipt_path": str(Path(payload["backup_root"]) / f"{prefix}-{receipt_id}.json"),
        "status": payload["status"],
        id_key: receipt_id,
        "payload": dict(payload),
    }


def _scan_documents(vault: Path, prefix: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if not vault.is_dir():
        return found
    for entry in sorted(vault.iterdir()):
        if not entry.name.startswith(prefix) or not entry.name.endswith(".json"):
            continue
        found.append(_load_document_file(Path(entry)))
    return found


def _scan_intents(
    vault: Path, prefix: str, id_field: str
) -> dict[str, dict[str, Any]]:
    intents_dir = vault / "intents"
    intents: dict[str, dict[str, Any]] = {}
    if not intents_dir.is_dir():
        return intents
    for entry in sorted(intents_dir.iterdir()):
        if not entry.name.startswith(prefix) or not entry.name.endswith(".json"):
            continue
        document = _load_document_file(Path(entry))
        payload = document.get("payload")
        if not isinstance(payload, Mapping) or not isinstance(
            payload.get(id_field), str
        ):
            _fail("corrupt-evidence", "a vault intent document is malformed")
        intents[payload[id_field]] = dict(payload)
    return intents


def _upgrade_intent_path(vault: Path, plan_id: str, row: Mapping[str, Any]) -> Path:
    suffix = f"-{row['attempt_id']}" if "attempt_id" in row else ""
    return vault / "intents" / f"intent-{plan_id[:16]}-{_digest(row['id'])[:32]}{suffix}.json"


def _upgrade_intents(
    vault: Path, plan_id: str, rows: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    intents = {}
    for row in rows:
        if row["decision"] not in _WRITABLE:
            continue
        path = _upgrade_intent_path(vault, plan_id, row)
        if _lstat(path) is None:
            continue
        intent = _expect_mapping(_load_document_file(path).get("payload"), "upgrade intent")
        if any(intent.get(key) != value for key, value in {
            "intent_schema": "upgrade-write-intent", "plan_id": plan_id,
            "resource_id": row["id"], "attempt_id": row.get("attempt_id"),
        }.items()):
            _fail("intent-mismatch", "the upgrade intent belongs to a different write attempt")
        intents[row["id"]] = intent
    return intents


def _upgrade_commit_path(intent_path: Path) -> Path:
    return intent_path.with_name(f"commit-{intent_path.name}")


def _upgrade_pre_disposal_path(intent_path: Path) -> Path:
    return intent_path.with_name(f"pre-disposal-{intent_path.name}")


def _upgrade_object_identity(info: os.stat_result | None) -> str | None:
    return _digest([info.st_dev, info.st_ino, info.st_ctime_ns]) if info is not None and info.st_ino else None


def _read_upgrade_commit(
    vault: Path, plan_id: str, row: Mapping[str, Any], intent: Mapping[str, Any],
    *, permissions: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
    if "attempt_id" not in row:
        return None
    intent_path = _upgrade_intent_path(vault, plan_id, row)
    path = _upgrade_commit_path(intent_path)
    final = _lstat(path) is not None
    if not final:
        if row["kind"] != "retirement" or not (
            row["result"] == "pending" or row["result"] == "failed" and row.get("reason") == _DISPOSAL_UNVERIFIED
        ):
            return None
        path = _upgrade_pre_disposal_path(intent_path)
        if _lstat(path) is None:
            return None
    require_private_directory(path.parent)
    if not final and sys.platform == "darwin":
        proof = _strict_loads(read_file(path, darwin_private_root=vault))
    else:
        if os.name == "nt":
            _assert_private_upgrade_original(path)
        proof = _load_document_file(path)
    if (
        set(proof) - {"schema_version", "intent_id", "identity", "created_parents", "disposal_failure"}
        or type(proof.get("schema_version")) is not int or proof["schema_version"] != 1
        or proof.get("intent_id") != _digest(intent)
    ):
        _fail("intent-mismatch", "a write completion proof does not match its attempt")
    if row["result"] != "pending" and (
        row["mutated"] is not True or row["mechanical_after"] != intent["mechanical_desired"]
    ):
        _fail("receipt-mismatch", "an unwritten upgrade row has a publication witness")
    if not _matches_binding(row, {
        key: intent[key] for key in ("target", "before", "desired", "mechanical_before", "backup_ref", "attempt_id")
    }) or ("commit_identity" in row and row["commit_identity"] != proof.get("identity")):
        _fail("intent-mismatch", "an upgrade publication contradicts its checkpoint or receipt")
    identity = (
        _digest(None) if intent["mechanical_desired"]["type"] == "absent"
        else _expect_hex(proof.get("identity"), "committed object identity")
    )
    if identity != proof.get("identity") or (
        intent["mechanical_desired"]["type"] == "absent" and row["kind"] != "retirement"
    ):
        _fail("intent-mismatch", "an upgrade withdrawal witness does not bind the absent endpoint")
    parents = proof.get("created_parents")
    if not isinstance(parents, list) or any(
        Path(_expect_abs_path(parent, "created parent")) not in Path(row["target"]).parents for parent in parents
    ):
        _fail("intent-mismatch", "an upgrade publication has invalid created parents")
    failure = proof.get("disposal_failure")
    if not final:
        if failure is not None:
            _fail("intent-mismatch", "a pre-disposal publication cannot prove final disposal")
        failure = {"resource_id": row["id"], "code": _DISPOSAL_UNVERIFIED}
    elif failure is not None:
        failure = _expect_mapping(failure, "upgrade disposal failure")
        if (
            failure.get("resource_id") != row["id"] or not isinstance(failure.get("code"), str)
            or row["result"] == "failed" and row.get("reason") != failure["code"]
        ):
            _fail("intent-mismatch", "the disposal failure belongs to a different publication")
    elif row["result"] == "failed":
        # Older witnesses omit disposal details; failure is not clean disposal.
        if not isinstance(row.get("reason"), str):
            _fail("receipt-mismatch", "a failed upgrade outcome lacks its recorded reason")
        failure = {"resource_id": row["id"], "code": row["reason"]}
    return {
        **row, **permissions, "result": "failed" if failure else "reconciled",
        "after": intent["desired"], "mutated": True, "mechanical_after": intent["mechanical_desired"],
        "reason": None if failure is None else failure["code"],
        "commit_identity": identity, "created_parents": parents,
    }, failure


def _require_upgrade_disposal(
    failure: Mapping[str, Any], target: Path, vault: Path, plan_id: str,
) -> None:
    refs = failure.get("retained_refs")
    if not isinstance(refs, list) or not refs:
        _fail("state-conflict", "upgrade publication is verified but disposal requires manual reconciliation")
    held = []
    backup = _upgrade_original_path(vault, plan_id, failure["resource_id"])
    custody = {replacement_custody_path(backup), replacement_custody_path(backup, local_target=target)}
    for item in refs:
        ref = _expect_mapping(item, "retained upgrade reference")
        path = Path(_expect_abs_path(ref.get("path"), "retained upgrade path"))
        parts = relative_to_directory(path, target.parent)
        if path not in custody and (
            same_file_entry(path, target) or not parts or not parts[0].startswith(
                (".sbtd-retirement-stage-", ".sbtd-migration-retired-", ".sbtd-migration-held-", ".sbtd-migration-stage-")
            )
        ):
            _fail("receipt-mismatch", "a retained upgrade path is outside its staging scope")
        if _lstat(_canonical(path)) is not None:
            held.append(path)
    if held:
        _retain_preflight_error(
            RetainedObjectError(*held), vault, "upgrade", plan_id=plan_id, resource_id=failure["resource_id"],
        )


def _observed_commit_identity(
    target: Path, witness: os.stat_result | str | None, state: Mapping[str, Any], permissions: Mapping[str, Any],
) -> str | None:
    if witness is None and (not permissions or state["type"] != "absent"):
        return None
    try:
        if permissions:
            measured, access, identity = _observe_retirement_file(target)
            if measured != state or not _matches_binding(access, _expected_retirement_access(permissions, after=True)):
                return None
            if witness is None:
                return _digest(None) if identity is None else None
            if not isinstance(witness, str):
                # Check the whole observation during commit, but keep the
                # recorded file identity stable across later in-place edits.
                _require_same_observation(witness, _lstat(_canonical(target)))
            expected = witness if isinstance(witness, str) else [witness.st_dev, witness.st_ino]
            return _digest(identity) if identity is not None and identity == expected else None
        if isinstance(witness, str):
            return None
        observed = _lstat(_canonical(target))
        _require_same_observation(witness, observed)
        return _upgrade_object_identity(observed)
    except (ContractError, OSError):
        return None


def _latest_receipt(
    vault: Path,
    prefix: str,
    plan_field: str,
    plan_id: str,
    passed: dict[str, Any] | None,
    validator: Any,
) -> dict[str, Any] | None:
    candidates: list[dict[str, Any]] = []
    for document in _scan_documents(vault, prefix):
        _receipt_id, payload = validator(document)
        if payload.get(plan_field) == plan_id:
            candidates.append(document)
    if passed is not None:
        candidates.append(passed)
    if not candidates:
        return None

    def rank(document: dict[str, Any]) -> tuple[int, int, int]:
        payload = document["payload"]
        rows = payload.get("resources", payload.get("steps", []))
        terminal = sum(
            1
            for row in rows
            if isinstance(row, Mapping) and row.get("result") != "pending"
        )
        return payload["sequence"], len(rows), terminal

    return max(candidates, key=rank)


# ---------------------------------------------------------------------------
# Post-mutation failure evidence (bound to the sealed batch identity)
# ---------------------------------------------------------------------------


def _latest_checkpoint(
    vault: Path, *, phase: str, plan_id: str | None, recovery_id: str | None
) -> dict[str, Any] | None:
    """Latest persisted checkpoint receipt reference for the batch, if any."""
    batch_id = recovery_id if phase == "recovery" else plan_id
    if batch_id is None:
        return None
    try:
        if phase == "recovery":
            document = _latest_receipt(
                vault,
                "upgrade-recovery-receipt-",
                "recovery_id",
                batch_id,
                None,
                _validate_recovery_receipt,
            )
            id_key, prefix = "recovery_receipt_id", "upgrade-recovery-receipt-"
        else:
            document = _latest_receipt(
                vault,
                "upgrade-receipt-",
                "plan_id",
                batch_id,
                None,
                _validate_upgrade_receipt,
            )
            id_key, prefix = "receipt_id", "upgrade-receipt-"
    except (ContractError, OSError):
        return None
    if document is None:
        return None
    receipt_id = document[id_key]
    return {
        "receipt_id": receipt_id,
        "path": str(vault / f"{prefix}{receipt_id}.json"),
        "status": document["payload"]["status"],
    }


def _batch_evidence(
    vault: Path,
    *,
    phase: str,
    plan_id: str | None,
    recovery_id: str | None,
    intent_prefix: str,
    id_field: str,
) -> dict[str, Any] | None:
    """Measured/unknown mutation evidence bound to persisted batch intents.

    Returns ``None`` when no intent and no checkpoint was ever persisted:
    the failure is pre-mutation and keeps the plain pre-write surface.
    """
    identity: dict[str, Any] = {}
    if plan_id is not None:
        identity["plan_id"] = plan_id
    if recovery_id is not None:
        identity["recovery_id"] = recovery_id
    try:
        intents = _scan_intents(vault, intent_prefix, id_field)
    except (ContractError, OSError):
        # A failed evidence scan must never mask the original halt.
        intents = None
    checkpoint = _latest_checkpoint(
        vault, phase=phase, plan_id=plan_id, recovery_id=recovery_id
    )
    if intents is None:
        return {
            "phase": phase,
            **identity,
            "backup_root": str(vault),
            "checkpoint": checkpoint,
            "mutation": {"state": "unknown", "resources": []},
        }
    if not intents and checkpoint is None:
        return None
    resources: list[dict[str, Any]] = []
    measured = True
    for key in sorted(intents):
        target = intents[key].get("target")
        after = _measured(target) if isinstance(target, str) else None
        if after is None:
            measured = False
        resources.append(
            {
                "id": key,
                "target": target if isinstance(target, str) else "",
                "after": after,
            }
        )
    return {
        "phase": phase,
        **identity,
        "backup_root": str(vault),
        "checkpoint": checkpoint,
        "mutation": {
            "state": "measured" if measured else "unknown",
            "resources": resources,
        },
    }


def _retain_preflight_error(
    error: RetainedObjectError, vault: Path, phase: str, **binding: str,
) -> NoReturn:
    # Raw paths belong in the private vault; only the locator crosses IPC.
    evidence = {"schema_version": 1, "reason": error.code, **binding, "retained_refs": error.retained_refs}
    evidence_id = _digest(evidence)
    try:
        _save_once(vault / f"{phase}-preflight-{evidence_id}.json", evidence, vault)
    except (ContractError, OSError) as save_error:
        raise ContractError(error.code, error.message, exit_code=3,
                            details={"retained_evidence_unavailable": True}) from save_error
    raise ContractError(error.code, error.message, exit_code=2,
                        details={"retained_evidence_id": evidence_id}) from error


def _batch_halt(
    error: BaseException,
    vault: Path,
    *,
    phase: str,
    plan_id: str | None,
    recovery_id: str | None,
    intent_prefix: str,
    id_field: str,
) -> ContractError:
    """Post-mutation halt carrying batch evidence; pre-mutation stays plain."""
    batch = _batch_evidence(
        vault,
        phase=phase,
        plan_id=plan_id,
        recovery_id=recovery_id,
        intent_prefix=intent_prefix,
        id_field=id_field,
    )
    if batch is None:
        if isinstance(error, ContractError):
            return error
        return ContractError(
            "write-failed", "the batch failed before any mutation was persisted"
        )
    details: dict[str, Any] = {}
    if isinstance(error, ContractError):
        code, message = error.code, error.message
        if isinstance(error.details, Mapping):
            details.update(error.details)
    else:
        code, message = (
            "write-failed",
            "a post-mutation persistence failure interrupted the batch",
        )
    details["batch"] = batch
    return ContractError(code, message, exit_code=3, details=details)


def _isolated_batch_evidence(
    error: ContractError,
    vault: Path,
    *,
    phase: str,
    plan_id: str | None,
    recovery_id: str | None,
    intent_prefix: str,
    id_field: str,
) -> ContractError:
    """Bind batch evidence to an isolated executor crash; forward the rest."""
    if isinstance(error.details, Mapping) and "batch" in error.details:
        return error
    if error.code != "self-upgrade-failed":
        return error
    return _batch_halt(
        error,
        vault,
        phase=phase,
        plan_id=plan_id,
        recovery_id=recovery_id,
        intent_prefix=intent_prefix,
        id_field=id_field,
    )


# ---------------------------------------------------------------------------
# Self-upgrade staging and isolated execution
# ---------------------------------------------------------------------------


def _trusted_package_root() -> Path:
    return Path(__file__).resolve().parents[1]


_STAGE_CACHE_DIRS = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"}
_STAGE_CACHE_SUFFIXES = (".pyc", ".pyo")


def _purge_stage_caches(staged: Path) -> None:
    """Remove caches only from a copy that has not been published."""
    for directory, children, files in os.walk(staged, topdown=True, followlinks=False):
        parent = Path(directory)
        for name in list(children):
            if name in _STAGE_CACHE_DIRS:
                target = parent / name
                remove_reference(target, snapshot(target), scope=staged)
                children.remove(name)
        for name in files:
            if name.endswith(_STAGE_CACHE_SUFFIXES):
                target = parent / name
                remove_reference(target, snapshot(target), scope=staged)


def _verify_self_stage(staged: Path, expected: Mapping[str, Any]) -> dict[str, Any]:
    info = _lstat(staged)
    if info is None or not stat.S_ISDIR(info.st_mode):
        _fail("self-stage-conflict", "the staged package is not a directory", exit_code=3)
    state, entries = directory_snapshot(staged)
    # The payload digest excludes caches, and -B still lets Python read bytecode.
    if any(
        entry["path"].rsplit("/", 1)[-1] in _STAGE_CACHE_DIRS
        if entry["type"] == "directory" else entry["path"].endswith(_STAGE_CACHE_SUFFIXES)
        for entry in entries
    ) or _inventory_module().payload_directory_state(staged) != expected:
        _fail(
            "self-stage-conflict",
            "the staged package copy fails the baseline digest or cache binding",
            exit_code=3,
        )
    if not any(entry["path"] == "scripts/sbtd_upgrade.py" and entry["type"] == "file" for entry in entries):
        _fail("self-stage-invalid", "the staged package does not contain the upgrade runner", exit_code=3)
    return state


def _stage_self_package(
    baseline: Mapping[str, Any], vault: Path, *, package: Path | None = None
) -> dict[str, Any]:
    """Publish one verified copy at the released digest path, without replacing it."""
    source = baseline["source"]
    package = _trusted_package_root() if package is None else package
    if snapshot(package)["type"] == "absent":
        _fail(
            "plan-stale",
            "the package source is missing since the plan was sealed",
        )
    if _payload_state(package) != source["state"]:
        _fail(
            "plan-stale", "the package source changed since the plan was sealed"
        )
    stage_root = _ensure_private_subdir(vault, "self")
    staged = stage_root / f"package-{source['state']['checksum']}"
    if _lstat(staged) is None:
        with tempfile.TemporaryDirectory(prefix=".sbtd-upgrade-stage-", dir=stage_root) as temporary:
            scratch = Path(temporary)
            if os.name == "nt":
                from sbtd_migration_files import _windows_make_private

                if not _windows_make_private(scratch):
                    _fail("privacy-unproven", "the upgrade package scratch could not be made private")
            candidate = scratch / "package"
            backup_reference(
                {"path": str(package), "state": snapshot(package)}, candidate,
                private_root=scratch, require_absent=True,
            )
            _purge_stage_caches(candidate)
            _verify_self_stage(candidate, source["state"])
            try:
                rename_directory_exclusive(candidate, staged)
            except FileExistsError:
                # Another transaction may have won; verify its copy without touching it.
                pass
            except OSError:
                _fail("self-stage-invalid", "the verified upgrade package could not be published", exit_code=3)
    return {
        "path": str(staged),
        "state": _verify_self_stage(staged, source["state"]),
        "runner": staged / "scripts" / "sbtd_upgrade.py",
    }


def _scrubbed_env() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if key
        not in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONINSPECT")
    }


def _run_isolated(runner: Path, argv: list[str], *, handoff: str) -> dict[str, Any]:
    bootstrap = (
        "import pathlib,runpy,sys;"
        "runner=sys.argv.pop(1);"
        "sys.path.insert(0,str(pathlib.Path(runner).parent));"
        "sys.argv[0]=runner;"
        "runpy.run_path(runner,run_name='__main__')"
    )
    command = [sys.executable, "-I", "-B", "-c", bootstrap, str(runner), *argv]
    try:
        completed = subprocess.run(
            command,
            input=handoff,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=_scrubbed_env(),
            check=False,
        )
    except OSError:
        _fail(
            "self-upgrade-failed",
            "the isolated upgrade executor could not be started",
            exit_code=3,
        )
    output = completed.stdout.strip()
    document: Any = None
    if output:
        try:
            document = _strict_loads(output.encode("utf-8"))
        except ContractError:
            document = None
    if completed.returncode == 0:
        if not isinstance(document, dict) or "payload" not in document:
            _fail(
                "self-upgrade-failed",
                "the isolated upgrade executor returned no usable document",
                exit_code=3,
            )
        return document
    if isinstance(document, dict) and isinstance(document.get("error"), Mapping):
        error = document["error"]
        code = error.get("code")
        message = error.get("message")
        exit_code = error.get("exit_code")
        details = error.get("details")
        if (
            isinstance(code, str)
            and isinstance(message, str)
            and exit_code in (2, 3)
        ):
            raise ContractError(
                code,
                message,
                exit_code=exit_code,
                details=dict(details) if isinstance(details, Mapping) else None,
            )
    _fail(
        "self-upgrade-failed",
        "the isolated upgrade executor failed without a contract error",
        exit_code=3,
    )


# ---------------------------------------------------------------------------
# Parent directory creation (recorded for recovery)
# ---------------------------------------------------------------------------


def _missing_parents(target: Path) -> list[str]:
    """Parent-chain preflight: lstat/nofollow each component, never a tree scan.

    Only the target's own ancestry is inspected: unselected siblings are
    never read, while a linked, reparse or non-directory parent component
    is still refused.
    """
    parent = _canonical(target.parent)
    missing: list[str] = []
    current = parent
    while True:
        info = _lstat(current)
        if info is not None:
            break
        missing.append(str(current))
        if current.parent == current:
            break
        current = current.parent
    info = _lstat(current)
    if info is None or not stat.S_ISDIR(info.st_mode):
        _fail("unsafe-path", "an upgrade target parent is not a real directory")
    return list(reversed(missing))


def _ensure_parent_directories(target: Path) -> list[str]:
    """Create missing target parents top-down; returns the created directories."""
    created: list[str] = []
    for name in _missing_parents(target):
        try:
            os.mkdir(name, 0o755)
        except FileExistsError:
            continue
        except OSError:
            for cleanup in reversed(created):
                try:
                    os.rmdir(cleanup)
                except OSError:
                    pass
            _fail("write-failed", "an upgrade target parent cannot be created")
        created.append(name)
    return created


# ---------------------------------------------------------------------------
# plan_upgrade
# ---------------------------------------------------------------------------


def _require_isolated_dependencies() -> None:
    """Planning and execution must use the same isolated dependency environment."""
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c",
             "import yaml, jsonschema, markdown_it, tomlkit, cryptography"],
            env=_scrubbed_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        _fail("isolated-dependencies-unavailable", "prepare the declared dependencies in an isolated-capable interpreter")
    if result.returncode != 0:
        _fail("isolated-dependencies-unavailable", "prepare the declared dependencies in an isolated-capable interpreter")


def plan_upgrade(
    scope: Mapping[str, Any],
    backup_root: str | Path,
    *,
    package_root: str | Path | None = None,
) -> dict[str, Any]:
    """Read-only sealed upgrade plan. Writes nothing; the vault stays untouched."""
    sealed_scope = _canonical_scope(
        _validate_scope(_strict_loads(canonical_json_bytes(scope)))
    )
    vault = require_private_directory(Path(backup_root))
    _require_isolated_dependencies()
    root = None if package_root is None else Path(package_root)
    baseline, resources, domains, disclosure, config_paths = _derive_resources(sealed_scope, root, vault=vault)
    if os.name == "nt":
        from sbtd_retirement_permissions import WINDOWS_STAGE_PRIVACY_CODE, WINDOWS_STAGE_PRIVACY_REASON

        if any(row.get("reason") == WINDOWS_STAGE_PRIVACY_REASON for row in disclosure["blocked"]):
            _fail(WINDOWS_STAGE_PRIVACY_CODE, WINDOWS_STAGE_PRIVACY_REASON)
    if not resources and not _selects_supported_host(sealed_scope):
        _fail("invalid-scope", "the scope selects no resources")
    if paths_overlap(vault, Path(baseline["source"]["path"])):
        _fail("backup-root-overlap", "the backup root overlaps the package")
    _preflight_set(resources, vault)
    _preflight_read_only_targets(resources, sealed_scope, config_paths, disclosure)
    blocked = sorted(
        resource["id"] for resource in resources if resource["decision"] == "blocked"
    )
    if disclosure["stop"] and not blocked:
        _fail("blocked-resource", "retirement stop produced no blocked resource")
    if not blocked:
        _preflight_retirement_file_acls(resources)
        bindings = _upgrade_launcher_bindings(sealed_scope, resources)
        _preflight_launcher_binding_targets(resources, bindings)
        if bindings:
            disclosure["launcher_bindings"] = bindings
    payload = {
        "plan_schema": PLAN_SCHEMA,
        "status": "blocked" if blocked or disclosure["stop"] else "planned",
        "baseline": baseline,
        "scope": sealed_scope,
        "backup_root": str(vault),
        "resources": resources,
        "domains": domains,
        "blocked_resources": blocked,
        "graftRetirement": disclosure,
    }
    return {"schema_version": 1, "plan_id": _digest(payload), "payload": payload}


def save_plan(
    plan: Mapping[str, Any],
    destination: str | Path,
    *,
    private_root: str | Path | None = None,
) -> dict[str, Any]:
    """Persist a sealed plan as a new immutable document inside the vault."""
    _plan_id, payload = _validate_plan(plan)
    root = (
        Path(private_root)
        if private_root is not None
        else Path(payload["backup_root"])
    )
    return save_document(Path(destination), plan, private_root=root)


def prepare_probe_link_authorization(
    plan: Mapping[str, Any],
    *,
    host_id: str,
    skill_path: str,
    target_path: str,
) -> dict[str, Any]:
    """Seal a precise linked-Skill probe authorization bound to this plan.

    The operator's explicit physical ``target_path`` is the required initial
    target access; nothing is written and no other target is read. See
    ``sbtd_probe_links`` for the exact binding and revalidation rules.
    """
    plan_id, payload = _validate_plan(plan)
    from sbtd_probe_links import prepare_link_authorization

    return prepare_link_authorization(
        plan_id=plan_id,
        hosts=payload["scope"].get("hosts") or [],
        host_id=host_id,
        skill_path=skill_path,
        target_path=target_path,
    )


# ---------------------------------------------------------------------------
# apply_upgrade
# ---------------------------------------------------------------------------


def _require_confirmation(confirmed: str | None, expected: str) -> None:
    if confirmed is None:
        _fail(
            "confirmation-required",
            "the phase requires an explicit confirmation of the sealed plan id",
        )
    if not isinstance(confirmed, str) or confirmed != expected:
        _fail(
            "confirmation-mismatch",
            "the confirmation does not match the sealed plan id",
        )


def apply_upgrade(
    plan: Mapping[str, Any],
    *,
    confirmed: str | None,
    receipt: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Guarded apply via the staged, digest-bound isolated executor."""
    plan_id, payload = _validate_plan(plan)
    _require_confirmation(confirmed, plan_id)
    _check_decisions(payload)
    _require_isolated_dependencies()
    trusted = _trusted_package_root()
    vault = require_private_directory(Path(payload["backup_root"]))
    package = _trusted_upgrade_source(payload, vault)
    if paths_overlap(vault, trusted):
        _fail("backup-root-overlap", "the backup root overlaps the trusted package")
    with _upgrade_execution_lock(vault, plan_id) as handoff:
        return _apply_upgrade_locked(plan, plan_id, payload, package, vault, receipt, handoff)


def _apply_upgrade_locked(
    plan: Mapping[str, Any], plan_id: str, payload: Mapping[str, Any], trusted: Path,
    vault: Path, receipt: Mapping[str, Any] | None, handoff: str,
) -> dict[str, Any]:
    _preflight_set(payload["resources"], vault)
    previous, _intents, completed = _upgrade_continuation(plan, vault, receipt)
    _rederive_upgrade(payload, trusted, vault, completed)
    stage = _upgrade_execution_stage(plan, vault)
    plan_ref = _save_once(vault / f"upgrade-plan-{plan_id}.json", plan, vault)
    argv = [
        "--internal-apply",
        "--plan-id",
        plan_id,
        "--plan-file",
        plan_ref["path"],
    ]
    if previous is not None:
        previous_id = previous["receipt_id"]
        argv += ["--receipt-file", str(vault / f"upgrade-receipt-{previous_id}.json")]
    try:
        document = _run_isolated(stage["runner"], argv, handoff=handoff)
    except ContractError as error:
        raise _isolated_batch_evidence(
            error,
            vault,
            phase="upgrade",
            plan_id=plan_id,
            recovery_id=None,
            intent_prefix=f"intent-{plan_id[:16]}-",
            id_field="resource_id",
        ) from error
    _validate_upgrade_receipt(document)
    if document["payload"]["plan_id"] != plan_id:
        _fail(
            "self-upgrade-failed",
            "the isolated executor returned a receipt for a different plan",
            exit_code=3,
        )
    return document


def _trusted_upgrade_source(payload: Mapping[str, Any], vault: Path) -> Path:
    """Allow an installed projection to recover the exact sealed source stage."""
    trusted = _trusted_package_root()
    state = _payload_state(trusted)
    source = payload["baseline"]["source"]
    expected = source["state"]
    if state == expected:
        return trusted

    # Prove the only difference from the sealed source is its publication
    # layout. An arbitrary changed source cannot borrow authority from a stage.
    if any(
        row["id"] == f"skill:sbtd-workflow-onboard@{row['target']}"
        and row["kind"] == "skill" and row["source"] == source and row["desired"] == state
        for row in payload["resources"]
    ):
        staged = vault / "self" / f"package-{expected['checksum']}"
        if _lstat(staged) is not None:
            _verify_self_stage(staged, expected)
            if _inventory_module().payload_directory_state(staged, layout="package") == state:
                return staged
    _fail("source-stale", "the running trusted package does not match the sealed baseline")


def _upgrade_execution_stage(plan: Mapping[str, Any], vault: Path) -> dict[str, Any]:
    payload = plan["payload"]
    return _stage_self_package(payload["baseline"], vault, package=_trusted_upgrade_source(payload, vault))


def _apply_upgrade_local(
    plan: Mapping[str, Any],
    *,
    confirmed: str | None,
    receipt: Mapping[str, Any] | None,
    package_root: Path | None,
    executor_isolated: bool = False,
) -> dict[str, Any]:
    """In-process apply body; runs only inside the isolated staged executor."""
    plan_id, payload = _validate_plan(plan)
    _require_confirmation(confirmed, plan_id)
    _check_decisions(payload)
    vault = require_private_directory(Path(payload["backup_root"]))
    _preflight_set(payload["resources"], vault)
    previous, intents, completed = _upgrade_continuation(plan, vault, receipt)
    inventory_root = _trusted_package_root() if executor_isolated else package_root
    baseline, recomputed = _rederive_upgrade(payload, inventory_root, vault, completed)
    _save_once(vault / f"upgrade-plan-{plan_id}.json", plan, vault)

    previous_id = previous["receipt_id"] if previous is not None else None
    sequence = previous["payload"]["sequence"] + 1 if previous is not None else 0
    prior_results = {row["id"]: row for row in previous["payload"]["resources"]} if previous is not None else {}
    recomputed_by_id = {resource["id"]: resource for resource in recomputed}

    actions: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    for resource in payload["resources"]:
        if resource["id"] in completed:
            results.append(completed[resource["id"]])
            continue
        fresh = recomputed_by_id[resource["id"]]
        continued = (
            prior_results.get(resource["id"], {}).get("result") in _COMPLETED_TOKENS
            or (previous is not None and resource["id"] in intents)
        )
        if not continued:
            if resource["before"] != fresh["before"]:
                _fail("state-conflict", "an initial target changed since planning")
            if any(resource[key] != fresh[key] for key in ("classification", "decision")):
                _fail("plan-stale", "initial consent differs from a fresh derivation")
        action = _reconcile_resource(
            resource, prior_results.get(resource["id"]), intents, vault=vault, plan_id=plan_id,
        )
        if action["verb"] == "write":
            target = Path(resource["target"])
            action["mechanical_before"] = (
                _retirement_file_state(target) if resource["kind"] == "retirement" else snapshot(target)
            )
            _missing_parents(target)
            action["created_parents"] = []
            actions.append(action)
        else:
            results.append(action["row"])

    write_ids = {action["resource"]["id"] for action in actions}
    for consumer in recomputed:
        if consumer["kind"] != "mcp" or consumer["id"] not in write_ids:
            continue
        digest = consumer["details"].get("onboard_payload_digest")
        if digest is None:
            continue
        root = Path(consumer["host"].get("onboard_root") or Path(consumer["details"]["launcher"]["path"]).parent.parent)
        goal = {"type": "directory", "checksum": digest}
        provider = next((row for row in recomputed if row["kind"] == "skill" and row["target"] == str(root)), None)
        if provider is not None and provider["id"] in write_ids:
            current_or_scheduled = provider["desired"] == goal
        else:
            current_or_scheduled = _payload_state(root) == goal
        if not current_or_scheduled:
            _fail("launcher-dependency-conflict", "align the selected Onboard installation before writing MCP")
    for consumer in recomputed:
        if consumer["kind"] == "shell" and consumer["id"] in write_ids:
            identity = consumer["details"]["command_identity"]
            command_paths = {identity["path"], identity.get("resolved")}
            if identity.get("shim") is not None:
                command_paths.add(identity["shim"]["target"])
            for command_path in command_paths - {None}:
                for action in actions:
                    if action["resource"]["id"] != consumer["id"] and paths_overlap(
                        Path(command_path), Path(action["resource"]["target"]),
                    ):
                        _fail(
                            "shell-dependency-conflict",
                            "align the selected shell command first, then re-plan its profile",
                        )
        for dependency in consumer["details"].get("effective_inputs", []):
            path = Path(_expect_abs_path(dependency["path"], "host dependency"))
            expected = _expect_state(dependency["state"], "host dependency state")
            if snapshot(path) != expected:
                _fail("state-conflict", "an inherited configuration source changed")
            for action in actions:
                provider = Path(action["resource"]["target"])
                if action["resource"]["id"] != consumer["id"] and paths_overlap(path, provider):
                    _fail(
                        "inherited-dependency-conflict",
                        "align the provider domain first, then re-plan the consumer against its measured state",
                    )
    # Preflight complete: take every original backup before the first write.
    if actions:
        intents_dir = _ensure_private_subdir(vault, "intents")
        batch_dir = _ensure_private_subdir(vault, "originals") / plan_id[:16]
        require_private_directory(batch_dir, create=True)
    launcher_targets = {
        binding["target"] for binding in payload.get("graftRetirement", {}).get("launcher_bindings", ())
    }
    for action in actions:
        resource = action["resource"]
        backup_ref: dict[str, Any] | None = None
        permissions = _retirement_binding(resource)
        if permissions:
            target = Path(resource["target"])
            identity = resource["details"]["identity_before"]
            owner = permissions.get(_POSIX_OWNER)
            _require_retirement_identity(target, identity, permissions["mode_before"], owner)
            if _DARWIN_PROVENANCE in permissions:
                _require_retirement_original_metadata(target, resource["before"], permissions)
            if owner is not None:
                try:
                    preflight_posix_permissions(
                        target, tuple(owner), int(permissions["mode_before"], 8),
                        **_retirement_posix_options(permissions),
                    )
                except RetainedObjectError as error:
                    _retain_preflight_error(error, vault, "upgrade", plan_id=plan_id, resource_id=resource["id"])
        if resource["before"]["type"] != "absent":
            destination = _upgrade_original_path(vault, plan_id, resource["id"])
            live = Path(resource["target"])
            replacement_live = live.lstat() if (
                resource["kind"] == "skill" and action["mechanical_before"]["type"] == "directory"
                and (live.name.casefold() == "sbtd-workflow-onboard" or resource["target"] in launcher_targets)
            ) else None
            backup_ref = backup_reference(
                {
                    "path": resource["target"],
                    "state": action["mechanical_before"],
                },
                destination,
                private_root=vault,
                darwin_acl=bool(permissions) or replacement_live is not None,
                windows_private_tree=replacement_live is not None,
            )
            if replacement_live is not None:
                action["replacement_backup"] = bind_replacement_backup(
                    backup_ref, private_root=vault, target=live, expected_live=replacement_live,
                )
            if permissions:
                _require_retirement_identity(target, identity, permissions["mode_before"], owner)
                if (
                    action["mechanical_before"] != resource["before"]
                    or _posix_mode(destination) != permissions["mode_before"]
                ):
                    _fail("state-conflict", "retirement bytes or permissions changed before preservation")
                _require_retirement_original_metadata(destination, resource["before"], permissions)
                if sys.platform.startswith("linux") or _DARWIN_PROVENANCE in permissions:
                    original = _bound_retirement_original(resource, backup_ref, vault, plan_id)
                    preserved = _lstat(_canonical(destination))
                    if preserved is None:
                        _fail("preservation-failed", "retirement original disappeared before it could be bound", exit_code=3)
                    if _DARWIN_PROVENANCE in permissions:
                        action["darwin_original"] = preserved
                    else:
                        action["preserve_linux_original"] = partial(
                            _check_linux_retirement_original, original, vault, permissions["mode_before"], preserved,
                        )
            if _WINDOWS_ACL in permissions:
                from sbtd_migration_files import preflight_windows_permissions
                from sbtd_retirement import retain_windows_permissions
                from sbtd_retirement_permissions import capture, digest, file_identity

                raw = capture(target)
                if digest(raw) != permissions[_WINDOWS_ACL] or snapshot(target) != action["mechanical_before"]:
                    _fail("state-conflict", "retirement bytes or permissions changed before preservation")
                _assert_private_upgrade_original(destination)
                sidecar = _acl_sidecar(destination)
                retain_windows_permissions(sidecar, raw, permissions[_WINDOWS_ACL], private_root=vault)
                action["windows_original_ids"] = file_identity(destination), file_identity(sidecar)
                try:
                    preflight_windows_permissions(target, raw)
                except RetainedObjectError as error:
                    _retain_preflight_error(error, vault, "upgrade", plan_id=plan_id, resource_id=resource["id"])
                action["windows_vault"] = vault
        action["backup_ref"] = backup_ref

    executor = {
        "isolated": executor_isolated,
        "runner": str(Path(__file__).resolve()),
        "package_state": baseline["source"]["state"],
    }
    actions.sort(key=lambda action: 0 if action["resource"]["kind"] == "retirement" else 1)
    attempt_id = secrets.token_hex(32) if actions else None
    for action in actions:
        _record_result(results, {
            **_result_row(action["resource"], "pending", None, action["backup_ref"], action["created_parents"]),
            "attempt_id": attempt_id,
        })
    from sbtd_launcher_retirement import lock_launcher_retirements

    retirement_locks = ExitStack()
    try:
        lock_launcher_retirements(payload.get("graftRetirement", {}).get("launcher_bindings", ()), {
            action["resource"]["target"] for action in actions
            if action["resource"]["kind"] == "skill" and action["mechanical_before"]["type"] == "directory"
        }, retirement_locks)
        initial_payload = _receipt_payload(
            plan_id, payload, vault, previous_id, sequence, results, None, executor
        )
        initial = _receipt_document(initial_payload, "receipt_id")
        _save_once(vault / f"upgrade-receipt-{initial['receipt_id']}.json", initial, vault)
        failure: dict[str, Any] | None = None
        stopped = False
        document: dict[str, Any] | None = None
        for action in actions:
            resource = action["resource"]
            if stopped:
                continue
            intent = {
                "intent_schema": "upgrade-write-intent",
                "plan_id": plan_id,
                "resource_id": resource["id"],
                "attempt_id": attempt_id,
                "target": resource["target"],
                "before": resource["before"],
                "desired": resource["desired"],
                "backup_ref": action["backup_ref"],
                "mechanical_desired": (
                    _mechanical_install_state(recomputed_by_id[resource["id"]], inventory_root)
                    if resource["kind"] in ("skill", "agents") else resource["desired"]
                ),
                "mechanical_before": action["mechanical_before"],
                "created_parents": action["created_parents"],
                **_retirement_binding(resource),
            }
            if resource["kind"] == "retirement":
                intent["identity_before"] = resource["details"]["identity_before"]
            action["mechanical_desired"] = intent["mechanical_desired"]
            intent_path = _upgrade_intent_path(vault, plan_id, {"id": resource["id"], "attempt_id": attempt_id})
            intent_document = {"schema_version": 1, "payload": intent}
            if _DARWIN_PROVENANCE in intent:
                reference = save_document(intent_path, intent_document, private_root=vault, darwin_acl=True)
                action["preserve_darwin_retirement"] = partial(
                    _check_darwin_retirement_cutover, action["backup_ref"], action["darwin_original"], vault,
                    intent, intent_path, reference["state"],
                )
            else:
                _save_once(intent_path, intent_document, vault)
            if resource["kind"] == "retirement" and (
                os.name == "nt" or sys.platform.startswith("linux") or resource["details"]["action"] == "remove-file"
            ):
                action["retirement_intent"] = (intent_document, intent_path, vault)
            try:
                created_parents = _ensure_parent_directories(Path(resource["target"]))
                action["created_parents"] = created_parents
                fresh = recomputed_by_id[resource["id"]]
                before_withdrawal = None
                if resource["kind"] == "skill" and action["mechanical_before"]["type"] == "directory":
                    before_withdrawal = partial(_require_upgrade_withdrawal_clear, payload, fresh, vault, results)
                    if "replacement_backup" in action:
                        action["before_package_publish"] = partial(before_withdrawal, after_withdrawal=True)
                _write_resource(
                    resource,
                    fresh,
                    action["backup_ref"],
                    inventory_root,
                    action["mechanical_before"],
                    action,
                    before_withdrawal,
                )
                after = (
                    _retirement_file_state(Path(resource["target"]))
                    if resource["kind"] == "retirement" else _payload_state(Path(resource["target"]))
                )
            except ContractError as error:
                _record_result(results,
                    _result_row(
                        resource,
                        "failed",
                        _measured(resource["target"], retirement=resource["kind"] == "retirement"),
                        action["backup_ref"],
                        action["created_parents"],
                        reason=error.code,
                    )
                )
                failure = {"resource_id": resource["id"], "code": error.code}
                retained = getattr(error, "retained_refs", None)
                if retained:
                    failure["retained_refs"] = retained
                stopped = True
            except OSError:
                _record_result(results,
                    _result_row(
                        resource,
                        "failed",
                        _measured(resource["target"], retirement=resource["kind"] == "retirement"),
                        action["backup_ref"],
                        action["created_parents"],
                        reason="write-failed",
                    )
                )
                failure = {"resource_id": resource["id"], "code": "write-failed"}
                stopped = True
            else:
                if after != resource["desired"]:
                    _record_result(results,
                        _result_row(
                            resource,
                            "failed",
                            after,
                            action["backup_ref"],
                            action["created_parents"],
                            reason="after-mismatch",
                        )
                    )
                    failure = {"resource_id": resource["id"], "code": "after-mismatch"}
                    stopped = True
                else:
                    _record_result(results,
                        _result_row(
                            resource,
                            "succeeded",
                            after,
                            action["backup_ref"],
                            action["created_parents"],
                        )
                    )
            row = next(row for row in results if row["id"] == resource["id"])
            row["attempt_id"] = attempt_id
            permissions = _retirement_binding(resource)
            if permissions and row["result"] == "succeeded" and not _matches_binding(row, permissions):
                row["result"] = "failed"
                row["reason"] = _retirement_permission_drift(row, permissions)
                failure = {"resource_id": resource["id"], "code": row["reason"]}
                stopped = True
            witness = action.get("published")
            if "published" in action and row["after"] == intent["desired"] and (
                row["mechanical_after"] == intent["mechanical_desired"]
            ) and _matches_binding(row, permissions):
                identity = _observed_commit_identity(Path(resource["target"]), witness, intent["mechanical_desired"], permissions)
                if identity is not None:
                    _save_once(_upgrade_commit_path(intent_path), {
                        "schema_version": 1, "intent_id": _digest(intent), "identity": identity,
                        "created_parents": action["created_parents"],
                        **({"disposal_failure": failure} if failure is not None else {}),
                    }, vault)
                    row["commit_identity"] = identity
            if row["result"] == "succeeded" and "commit_identity" not in row:
                row.update(result="failed", reason="state-conflict")
                failure = {"resource_id": resource["id"], "code": "state-conflict"}
                stopped = True
            if row["result"] == "failed":
                row["mutated"] = _attributed_mutation(action, row, intent)
            receipt_payload = _receipt_payload(
                plan_id, payload, vault, previous_id, sequence, results, failure, executor
            )
            document = _receipt_document(receipt_payload, "receipt_id")
            _save_once(
                vault / f"upgrade-receipt-{document['receipt_id']}.json", document, vault
            )

        receipt_payload = _receipt_payload(
            plan_id, payload, vault, previous_id, sequence, results, failure, executor
        )
        document = _receipt_document(receipt_payload, "receipt_id")
        _save_once(
            vault / f"upgrade-receipt-{document['receipt_id']}.json", document, vault
        )
    except (ContractError, OSError) as error:
        raise _batch_halt(
            error,
            vault,
            phase="upgrade",
            plan_id=plan_id,
            recovery_id=None,
            intent_prefix=f"intent-{plan_id[:16]}-",
            id_field="resource_id",
        ) from error
    finally:
        retirement_locks.close()
    return document


def _record_result(rows: list[dict[str, Any]], row: dict[str, Any]) -> None:
    key = "id" if "id" in row else "step_id"
    for index, previous in enumerate(rows):
        if previous[key] == row[key]:
            rows[index] = row
            return
    rows.append(row)


def _receipt_payload(
    plan_id: str,
    plan_payload: Mapping[str, Any],
    vault: Path,
    previous_id: str | None,
    sequence: int,
    results: list[dict[str, Any]],
    failure: dict[str, Any] | None,
    executor: Mapping[str, Any],
) -> dict[str, Any]:
    failed = any(row["result"] == "failed" for row in results)
    succeeded = any(row["result"] in _COMPLETED_TOKENS for row in results)
    if failed and succeeded:
        status = "partial"
    elif failed:
        status = "failed"
    elif any(row["result"] == "pending" for row in results):
        status = "partial"
    else:
        status = "complete"
    document = {
        "receipt_schema": RECEIPT_SCHEMA,
        "plan_id": plan_id,
        "baseline_id": plan_payload["baseline"]["baseline_id"],
        "backup_root": str(vault),
        "previous_receipt_id": previous_id,
        "sequence": sequence,
        "status": status,
        "executor": dict(executor),
        "resources": list(results),
        "failure": failure,
    }
    report = plan_payload.get("graftRetirement")
    if isinstance(report, Mapping):
        document["graftRetirement"] = dict(report)
    return document


def _measured(target: str, *, retirement: bool = False) -> dict[str, Any] | None:
    try:
        return _retirement_file_state(Path(target)) if retirement else _payload_state(Path(target))
    except (ContractError, OSError):
        return None


def _mechanical_measured(target: str) -> dict[str, Any] | None:
    try:
        return snapshot(Path(target))
    except (ContractError, OSError):
        return None


def _result_row(
    resource: Mapping[str, Any],
    result: str,
    after: dict[str, Any] | None,
    backup_ref: dict[str, Any] | None,
    created_parents: list[str] | None,
    *,
    reason: str | None = None,
) -> dict[str, Any]:
    if result not in _RESULT_TOKENS:
        _fail("invalid-argument", "unknown resource result token")
    row = {
        "id": resource["id"],
        "kind": resource["kind"],
        "target": resource["target"],
        "decision": resource["decision"],
        "result": result,
        "before": resource["before"],
        "desired": resource["desired"],
        "after": after,
        "mechanical_after": (
            _mechanical_measured(resource["target"])
            if after is not None and resource["kind"] != "retirement" else after
        ),
        "mechanical_before": backup_ref["state"] if backup_ref is not None else dict(_ABSENT),
        "backup_ref": backup_ref,
        "created_parents": list(created_parents or []),
        "reason": reason,
        "mutated": result in _COMPLETED_TOKENS,
    }
    if permissions := _retirement_binding(resource):
        row["mode_before"] = permissions["mode_before"]
        _record_retirement_access(row, after, permissions)
    return row


def _bound_upgrade_receipt(plan: Mapping[str, Any], receipt: Mapping[str, Any], vault: Path) -> str:
    receipt_id, data = _validate_upgrade_receipt(receipt)
    if (
        data["plan_id"] != plan["plan_id"]
        or data.get("baseline_id") != plan["payload"]["baseline"]["baseline_id"]
        or data["backup_root"] != str(vault)
    ):
        _fail("receipt-mismatch", "the receipt belongs to a different upgrade batch")
    _require_saved(vault / f"upgrade-receipt-{receipt_id}.json", receipt)
    return receipt_id


def _recovery_started_path(vault: Path, plan_id: str) -> Path:
    return vault / f"upgrade-recovery-started-{plan_id}.json"


def _upgrade_continuation(
    plan: Mapping[str, Any], vault: Path, receipt: Mapping[str, Any] | None,
) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    plan_id = plan["plan_id"]
    if _lstat(_recovery_started_path(vault, plan_id)) is not None:
        _fail(
            "upgrade-plan-closed",
            "recovery closed this upgrade plan; finish recovery before confirming a fresh plan in a new private backup root",
        )
    stored = vault / f"upgrade-plan-{plan_id}.json"
    if receipt is not None:
        _bound_upgrade_receipt(plan, receipt, vault)
        _require_saved(stored, plan)
    elif snapshot(stored)["type"] == "absent":
        return None, {}, {}
    else:
        _require_saved(stored, plan)
    previous = _latest_receipt(
        vault, "upgrade-receipt-", "plan_id", plan_id, None, _validate_upgrade_receipt,
    )
    if previous is not None:
        if receipt is None:
            _fail("receipt-required", "upgrade retry requires the latest persisted --receipt")
        if previous != receipt:
            _fail("receipt-stale", "upgrade retry must use the latest persisted --receipt")
    rows = _bound_recovery_rows(previous, {row["id"]: row for row in plan["payload"]["resources"]}) if previous else {}
    if previous is None and _scan_intents(vault, f"intent-{plan_id[:16]}-", "resource_id"):
        _fail("receipt-required", "upgrade retry intent lacks a persisted --receipt")
    intents = _upgrade_intents(vault, plan_id, list(rows.values()))
    completed: dict[str, dict[str, Any]] = {}
    for resource in plan["payload"]["resources"]:
        row = rows.get(resource["id"])
        if resource["kind"] != "retirement" or row is None or (
            row["result"] not in _COMPLETED_TOKENS and resource["id"] not in intents
        ):
            continue
        action = _reconcile_resource(resource, row, intents, vault=vault, plan_id=plan_id)
        if action["verb"] == "record" and action["row"]["result"] in _COMPLETED_TOKENS:
            completed[resource["id"]] = action["row"]
    return previous, intents, completed


def _reconcile_resource(
    resource: dict[str, Any],
    prior: dict[str, Any] | None,
    intents: Mapping[str, dict[str, Any]],
    *,
    vault: Path,
    plan_id: str,
) -> dict[str, Any]:
    """Decide write/skip/keep per resource, or reject unknown live state."""
    target = Path(resource["target"])
    permissions = _retirement_binding(resource)
    if permissions:
        live = mechanical = _retirement_file_state(target)
    else:
        live = _payload_state(target)
        mechanical = snapshot(target)
    decision = resource["decision"]
    if decision in ("keep", "preserve"):
        if live != resource["before"]:
            _fail("state-conflict", "a kept or preserved target changed since planning")
        token = "kept" if decision == "keep" else "preserved"
        return {
            "verb": "record",
            "row": _result_row(resource, token, live, None, None),
        }
    intent = intents.get(resource["id"])
    if permissions and (intent is not None or (prior and prior["result"] in _COMPLETED_TOKENS)):
        _check_retirement_intent(resource, intent, permissions, plan_id)
        _check_retirement_row(resource, prior, intent, permissions)
        backup = _bound_retirement_original(resource, intent["backup_ref"], vault, plan_id)
        _check_retirement_original(backup, vault, permissions)
    if prior is not None and prior.get("result") in _COMPLETED_TOKENS:
        if permissions:
            measured, access, identity = _observe_retirement_file(target)
            if measured != live or not _matches_binding(access, _expected_retirement_access(permissions, after=True)):
                _fail("state-conflict", "completed retirement permissions changed before retry")
            if (recorded := prior.get("commit_identity")) is not None and (
                _digest(identity) != recorded
                or _read_upgrade_commit(vault, plan_id, prior, intent, permissions=permissions) is None
            ):
                _fail("state-conflict", "completed retirement no longer matches its native publication")
        backup = prior.get("backup_ref")
        if not permissions and backup is not None and snapshot(Path(backup["path"])) != backup["state"]:
            _fail("preservation-failed", "an original backup changed before retry", exit_code=3)
        semantic_retry = resource["kind"] in ("skill", "agents")
        if live == resource["desired"] == prior.get("after") and (
            semantic_retry or mechanical == prior.get("mechanical_after")
        ):
            # Never adopt cache churn as batch-owned recovery content.
            return {"verb": "record", "row": {**prior, "result": "skipped-complete"}}
        _fail(
            "state-conflict",
            "a completed resource no longer matches its receipt outcome",
        )
    if prior is not None and prior.get("mutated") is True and live != resource["desired"]:
        _fail("state-conflict", "a proven write no longer matches its receipt outcome")
    if (
        prior is not None and prior.get("result") != "pending"
        and prior.get("mutated") is False and live != resource["before"]
    ):
        _fail("state-conflict", "a proven unwritten target changed outside this batch")
    if intent is not None:
        if intent.get("before") != resource["before"] or intent.get(
            "desired"
        ) != resource["desired"]:
            _fail("corrupt-evidence", "a vault intent contradicts the sealed plan")
        if prior is not None and (prior["result"] == "pending" or prior.get("commit_identity") is not None):
            proof = _read_upgrade_commit(vault, plan_id, prior, intent, permissions=permissions)
            if proof is not None:
                recorded, disposal = proof
                if permissions:
                    checked, access, file_identity = _observe_retirement_file(target)
                    actual_identity = (
                        _digest(file_identity) if checked["type"] == "absent" or file_identity is not None else None
                    )
                    if checked != mechanical or not _matches_binding(access, _expected_retirement_access(permissions, after=True)):
                        _fail("state-conflict", "the interrupted retirement's native permissions changed")
                else:
                    actual_identity = _upgrade_object_identity(_lstat(_canonical(target)))
                if (
                    live != resource["desired"] or mechanical != recorded["mechanical_after"]
                    or actual_identity != recorded["commit_identity"]
                ):
                    _fail("state-conflict", "an interrupted target differs from its proven write outcome")
                backup_ref = intent.get("backup_ref")
                if not permissions and backup_ref is not None and snapshot(Path(backup_ref["path"])) != backup_ref["state"]:
                    _fail("preservation-failed", "an original backup no longer matches its recorded state", exit_code=3)
                if disposal is not None:
                    _require_upgrade_disposal(disposal, target, vault, plan_id)
                return {"verb": "record", "row": {**recorded, "result": "reconciled", "reason": None}}
        if live == resource["desired"]:
            _fail(
                "state-conflict",
                "an interrupted target has no proven write outcome; preserve the target, "
                "plan, latest receipt and private backup vault for manual reconciliation",
            )
        if live != resource["before"]:
            _fail(
                "state-conflict",
                "an interrupted write left an unknown live state; reconcile manually",
            )
        return {"verb": "write", "resource": resource}
    if live != resource["before"]:
        _fail(
            "state-conflict",
            "an upgrade target changed since the plan was sealed",
        )
    return {"verb": "write", "resource": resource}


def _fresh_notices(fresh: Mapping[str, Any], package_root: Path | None) -> dict[str, Path]:
    # Only freshly derived inventory may select files, never caller-supplied plan paths.
    root = package_root or _trusted_package_root()
    return {dest: root / path for dest, path in fresh["details"].get("notice_sources", {}).items()}


def _mechanical_install_state(fresh: Mapping[str, Any], root: Path | None, *, recovery: bool = False) -> dict[str, Any]:
    path = Path(fresh["source"]["path"])
    overlay = _fresh_notices(fresh, root)
    project = fresh["kind"] == "skill" and fresh["source"]["state"] != fresh["desired"]
    if recovery or overlay or project:
        layout = skill_layout(path, root or _trusted_package_root()) if project else "physical"
        return _cacheless_mechanical_state(path, overlay, layout=layout)
    return snapshot(path)


def _retirement_file_state(path: Path) -> dict[str, Any]:
    # Do not walk unexpected directories when a resource can only be a file.
    target = _canonical(path)
    info = _lstat(target)
    if info is None:
        return dict(_ABSENT)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        _fail("unsafe-path", "the selected retirement target is not a singly linked regular file")
    return {"type": "file", "checksum": _hash_file(target)}


def _observe_retirement_file(path: Path) -> tuple[dict[str, Any], dict[str, Any], list[int] | str | None]:
    """Bind bytes, permissions and identity to one open file."""
    target = _canonical(path)
    before = _lstat(target)
    access_key = _WINDOWS_ACL_AFTER if os.name == "nt" else _POSIX_OWNER_AFTER
    if before is None:
        _require_same_observation(before, _lstat(_canonical(target)))
        access = {"mode_after": None, access_key: None}
        if sys.platform == "darwin":
            access[_DARWIN_PROVENANCE_AFTER] = None
        return dict(_ABSENT), access, None
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or (os.name != "nt" and not before.st_ino):
        _fail("unsafe-path", "the selected retirement target is not a singly linked regular file")
    provenance = {}
    if os.name == "nt":
        from sbtd_migration_files import _windows_handle_checksum
        import sbtd_retirement_permissions as native

        with native._file(target, native._READ_DATA, share=1) as (handle, fd):
            info = os.fstat(fd)
            identity = native._file_identity(handle)
            raw = native._capture_file_permissions(handle)
            checksum = _windows_handle_checksum(fd)
            if native._capture_file_permissions(handle) != raw:
                _fail("state-conflict", "the file ACL or attributes changed during retirement observation")
            value = native.digest(raw)
            _require_same_observation(info, os.fstat(fd))
            _require_same_observation(before, _lstat(_canonical(target)))
    else:
        try:
            with open_regular_file(target, "retirement file") as handle:
                info = os.fstat(handle.fileno())
                _require_same_observation(before, info)
                checksum = _hash_stream(handle)
                if sys.platform == "darwin":
                    provenance[_DARWIN_PROVENANCE_AFTER] = _require_plain_posix_permissions(handle.fileno(), info)
                elif sys.platform.startswith("linux"):
                    _require_plain_linux_file_acl(target, info)
                _require_same_observation(info, os.fstat(handle.fileno()))
                _require_same_observation(info, _lstat(_canonical(target)))
        except TaskDataError:
            _fail("read-failed", "retirement file cannot be read safely")
        identity = [info.st_dev, info.st_ino]
        value = [info.st_uid, info.st_gid]
    return {"type": "file", "checksum": checksum}, {
        "mode_after": f"{stat.S_IMODE(info.st_mode):04o}", access_key: value, **provenance,
    }, identity


def _posix_mode(path: Path) -> str | None:
    try:
        info = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return format(stat.S_IMODE(info.st_mode), "04o")


def _require_retirement_identity(
    target: Path, expected: Any, mode: str | None, owner: list[int] | None = None,
) -> os.stat_result:
    identity, info = _hosts_module()._retirement_file_identity(target)
    if (
        identity != expected or format(stat.S_IMODE(info.st_mode), "04o") != mode
        or (owner is not None and [info.st_uid, info.st_gid] != owner)
    ):
        _fail("state-conflict", "retirement target identity or permissions changed since planning")
    if sys.platform.startswith("linux"):
        _require_plain_linux_file_acl(target, info)
    return info


def _matches_binding(record: Mapping[str, Any], binding: Mapping[str, Any]) -> bool:
    return all(key in record and record[key] == value for key, value in binding.items())


def _retirement_binding(
    resource: Mapping[str, Any], *, allow_unrecorded_posix: bool = False,
) -> dict[str, Any]:
    if resource["kind"] != "retirement" or resource.get("decision") not in _WRITABLE:
        return {}
    details = resource["details"]
    mode = details.get("mode_before")
    if not isinstance(mode, str) or len(mode) != 4 or any(bit not in "01234567" for bit in mode):
        _fail("invalid-document", "retirement lacks a recorded file mode")
    action = details.get("action")
    if resource["before"]["type"] != "file" or resource["desired"] is None or (
        (action, resource["desired"]["type"]) not in {("edit", "file"), ("remove-file", "absent")}
    ):
        _fail("invalid-document", "retirement does not bind a supported file operation")
    binding = {"mode_before": mode, "mode_after": mode if action == "edit" else None}
    if os.name == "nt":
        if _WINDOWS_ACL not in details:
            _fail("windows-acl-unrecorded", "Windows retirement requires a new plan with native ACL proof")
        acl = _expect_hex(details[_WINDOWS_ACL], "retirement Windows ACL digest")
        binding.update({_WINDOWS_ACL: acl, _WINDOWS_ACL_AFTER: acl if action == "edit" else None})
    elif os.name == "posix":
        if _POSIX_OWNER in details:
            owner = details[_POSIX_OWNER]
            binding.update({_POSIX_OWNER: owner, _POSIX_OWNER_AFTER: owner if action == "edit" else None})
        elif not allow_unrecorded_posix:
            _fail("posix-ownership-unrecorded", "POSIX retirement requires a new plan recording owner and group")
        if sys.platform == "darwin":
            if _DARWIN_PROVENANCE in details:
                mark = details[_DARWIN_PROVENANCE]
                if mark is not None:
                    _expect_hex(mark, "retirement Darwin provenance")
                binding.update({_DARWIN_PROVENANCE: mark, _DARWIN_PROVENANCE_AFTER: mark if action == "edit" else None})
            elif not allow_unrecorded_posix:
                _fail("darwin-metadata-unrecorded", "Darwin retirement requires a plan with bound native file metadata")
    return binding


def _check_retirement_intent(
    resource: Mapping[str, Any], intent: Mapping[str, Any] | None, binding: Mapping[str, Any], plan_id: str,
) -> None:
    if intent is None:
        _fail("intent-missing", "retirement outcome requires the bound write intent")
    if "backup_ref" not in intent or not _matches_binding(intent, {
        "intent_schema": "upgrade-write-intent", "plan_id": plan_id, "resource_id": resource["id"],
        "target": resource["target"], "before": resource["before"], "desired": resource["desired"],
        "mechanical_before": resource["before"], "mechanical_desired": resource["desired"], **binding,
        "identity_before": resource["details"]["identity_before"],
    }):
        _fail("intent-mismatch", "retirement intent contradicts the canonical write or permissions")


def _check_retirement_row(
    resource: Mapping[str, Any], row: Mapping[str, Any] | None, intent: Mapping[str, Any],
    binding: Mapping[str, Any],
) -> None:
    if row is None or not _matches_binding(row, {
        **{key: resource[key] for key in ("id", "kind", "target", "decision", "before", "desired")},
        "backup_ref": intent["backup_ref"], "mechanical_before": intent["mechanical_before"],
    }):
        _fail("receipt-mismatch", "retirement outcome is not bound to its plan and intent")
    if row["result"] in _RETIREMENT_WRITES and (
        row["mutated"] is not True or (row["result"] == "reconciled" and "commit_identity" not in row)
        or not _matches_binding(row, {"after": resource["desired"], "mechanical_after": resource["desired"], **binding})
    ):
        _fail("receipt-mismatch", "completed retirement lacks its sealed outcome")


def _windows_recovery_binding(step: Mapping[str, Any]) -> dict[str, Any]:
    if os.name != "nt" or step.get("kind") != "retirement":
        return {}
    keys = (_WINDOWS_ACL, _WINDOWS_ACL_AFTER, "mode_before", "mode_after")
    if any(key not in step for key in keys) or step[_WINDOWS_ACL] is None:
        _fail("windows-acl-unrecorded", "Windows retirement recovery lacks native ACL proof")
    return {key: step[key] for key in keys}


def _recovery_permission_binding(step: Mapping[str, Any]) -> dict[str, Any]:
    if step.get("kind") != "retirement":
        return {}
    windows = _windows_recovery_binding(step)
    if windows:
        return windows
    keys = ("mode_before", "mode_after", _POSIX_OWNER, _POSIX_OWNER_AFTER)
    if sys.platform == "darwin":
        keys += (_DARWIN_PROVENANCE, _DARWIN_PROVENANCE_AFTER)
    return {key: step[key] for key in keys}


def _expected_retirement_access(permissions: Mapping[str, Any], *, after: bool) -> dict[str, Any]:
    result = {"mode_after": permissions["mode_after" if after else "mode_before"]}
    for before_key, after_key in _RETIREMENT_ACCESS:
        if before_key in permissions:
            result[after_key] = permissions[after_key if after else before_key]
    return result


def _retirement_permissions_match(
    path: Path, measured: Mapping[str, Any], permissions: Mapping[str, Any], *, after: bool = False,
) -> bool:
    try:
        state, access, _identity = _observe_retirement_file(path)
        return state == measured and _matches_binding(access, _expected_retirement_access(permissions, after=after))
    except (ContractError, OSError):
        return False


def _record_retirement_access(
    row: dict[str, Any], after: Mapping[str, Any] | None, permissions: Mapping[str, Any],
) -> None:
    for key, _ in _RETIREMENT_ACCESS:
        if key in permissions:
            row[key] = permissions[key]
    if not permissions or after is None:
        return
    try:
        state, access, _identity = _observe_retirement_file(Path(row["target"]))
        if state == after:
            row.update(access)
    except (ContractError, OSError):
        # Missing means unmeasured; null is proof of absence, not unknown.
        pass


def _retirement_permission_drift(row: Mapping[str, Any], permissions: Mapping[str, Any]) -> str:
    if _WINDOWS_ACL in permissions:
        return "windows-acl-drift"
    if _DARWIN_PROVENANCE_AFTER in permissions and row.get(_DARWIN_PROVENANCE_AFTER) != permissions[_DARWIN_PROVENANCE_AFTER]:
        return "darwin-metadata-drift"
    return "mode-drift" if row.get("mode_after") != permissions["mode_after"] else "posix-ownership-drift"


def _retirement_posix_options(permissions: Mapping[str, Any]) -> dict[str, Any]:
    if sys.platform.startswith("linux"):
        return {"require_plain_linux_acl": True}
    if _DARWIN_PROVENANCE in permissions:
        return {"expected_darwin_provenance": (permissions[_DARWIN_PROVENANCE],)}
    return {}


def _require_retirement_original_metadata(path: Path, state: Mapping[str, Any], binding: Mapping[str, Any]) -> None:
    if sys.platform.startswith("linux"):
        _require_plain_linux_file_acl(path)
    if _DARWIN_PROVENANCE in binding and _snapshot_darwin_file_provenance(path, state) != binding[_DARWIN_PROVENANCE]:
        _fail("tree-permissions-unproven", "the retirement original's Darwin metadata differs from its sealed state")


def _upgrade_original_path(vault: Path, plan_id: str, resource_id: str) -> Path:
    name = _bytes_digest(resource_id.encode("utf-8"))[:32]
    return vault / "originals" / plan_id[:16] / name


def _acl_sidecar(original: Path) -> Path:
    return original.with_name(f"{original.name}.windows-acl")


def _assert_private_upgrade_original(path: Path) -> None:
    from sbtd_migration_files import assert_private_file

    assert_private_file(path)


def _read_upgrade_acl(backup: Mapping[str, Any] | None, vault: Path, digest: str) -> bytes:
    from sbtd_retirement import read_windows_permissions

    if backup is None:
        _fail("preservation-failed", "Windows retirement has no private original", exit_code=3)
    original = Path(backup["path"])
    _assert_private_upgrade_original(original)
    return read_windows_permissions(_acl_sidecar(original), digest, private_root=vault)


def _bound_retirement_original(
    resource: Mapping[str, Any], backup: Mapping[str, Any] | None, vault: Path, plan_id: str,
) -> Mapping[str, Any]:
    path = _upgrade_original_path(vault, plan_id, resource["id"])
    if not isinstance(backup, Mapping) or backup.get("path") != str(path) or backup.get("state") != resource["before"]:
        _fail("preservation-failed", "retirement original has no authorized backup", exit_code=3)
    return backup


def _check_retirement_original(
    backup: Mapping[str, Any], vault: Path, binding: Mapping[str, Any],
) -> None:
    path, before = Path(backup["path"]), backup["state"]
    if _WINDOWS_ACL in binding:
        _read_upgrade_acl(backup, vault, binding[_WINDOWS_ACL])
    if _retirement_file_state(path) != before or _posix_mode(path) != binding["mode_before"]:
        _fail("preservation-failed", "retirement original bytes or mode changed", exit_code=3)
    _require_retirement_original_metadata(path, before, binding)


def _check_linux_retirement_original(
    backup: Mapping[str, Any], vault: Path, mode: str, preserved: os.stat_result,
) -> None:
    path = Path(backup["path"])
    private_chain = (vault, path.parent.parent, path.parent)
    for directory in private_chain:
        require_private_directory(directory)
    state, access, _identity = _observe_retirement_file(path)
    if state != backup["state"] or access["mode_after"] != mode:
        _fail("preservation-failed", "retirement original bytes or mode changed", exit_code=3)
    for directory in reversed(private_chain):
        require_private_directory(directory)
    # The private copy need not have the live file's owner or group.
    _require_same_observation(preserved, _lstat(_canonical(path)))


def _check_darwin_retirement_cutover(
    backup: Mapping[str, Any], original: os.stat_result, vault: Path, binding: Mapping[str, Any],
    intent_path: Path, intent_state: Mapping[str, Any],
) -> None:
    from sbtd_migration_files import (
        _open_private_darwin_file,
        _require_private_darwin_parents,
        _snapshot_private_darwin_file,
    )

    path = Path(backup["path"])
    intent_info = _lstat(_canonical(intent_path))
    if intent_info is None:
        _fail("intent-missing", "retirement requires the durable write intent")
    with _open_private_darwin_file(path, vault) as stream:
        fd = stream.fileno()
        _require_same_observation(original, os.fstat(fd))
        if (
            f"{stat.S_IMODE(original.st_mode):04o}" != binding["mode_before"]
            or _hash_stream(stream) != backup["state"]["checksum"]
            or _require_plain_posix_permissions(fd, original) != binding[_DARWIN_PROVENANCE]
        ):
            _fail("preservation-failed", "the private retirement original no longer matches its seal", exit_code=3)
        if _snapshot_private_darwin_file(intent_path, vault) != intent_state:
            _fail("intent-mismatch", "the durable retirement intent changed before cutover")
    _require_private_darwin_parents(intent_path, vault)
    _require_same_observation(intent_info, _lstat(_canonical(intent_path)))
    _require_same_observation(original, _lstat(_canonical(path)))


def _check_windows_retirement_original(
    path: Path, vault: Path, checksum: str, mode: int,
    identities: tuple[str, str], sidecar_checksum: str,
) -> None:
    import sbtd_retirement_permissions as native
    from sbtd_migration_files import (
        _FILE_SHARE_READ, _open_private_windows_file, _private_windows_file_acl_proven,
        _windows_handle_checksum,
    )

    sidecar = _acl_sidecar(path)
    private_chain = (vault, path.parent.parent, path.parent)
    for directory in private_chain:
        require_private_directory(directory)
    # Bind the two files together while checking their bytes. The read sharing
    # mode denies data writes and deletion, not metadata-only ACL changes.
    with (
        _open_private_windows_file(path, native._READ_DATA, share=_FILE_SHARE_READ) as (original, fd),
        _open_private_windows_file(sidecar, native._READ_DATA, share=_FILE_SHARE_READ) as (acl, acl_fd),
    ):
        if (native._file_identity(original), native._file_identity(acl)) != identities:
            _fail("state-conflict", "the retained Windows original or ACL sidecar was replaced")
        if _windows_handle_checksum(fd) != checksum:
            _fail("preservation-failed", "retirement original bytes changed", exit_code=3)
        if _windows_handle_checksum(acl_fd) != sidecar_checksum:
            _fail("backup-conflict", "the Windows ACL sidecar changed before retirement")
        for directory in reversed(private_chain):
            require_private_directory(directory)
        if stat.S_IMODE(os.fstat(fd).st_mode) != mode:
            _fail("preservation-failed", "retirement original mode changed", exit_code=3)
        if not (_private_windows_file_acl_proven(original) and _private_windows_file_acl_proven(acl)):
            _fail("privacy-unproven", "the retained Windows original or ACL sidecar is no longer private")


@contextmanager
def _hold_upgrade_retirement_publication(
    mutation: Mapping[str, Any], check_original: Callable[[], None],
) -> Iterator[Callable[[], None]]:
    """Persist the native write witness before any guarded retirement disposal."""
    from sbtd_migration_files import _hold_private_windows_evidence

    intent_document, intent_path, vault = mutation["retirement_intent"]
    intent = intent_document["payload"]
    path = _upgrade_pre_disposal_path(intent_path)
    published = mutation["published"]
    # Match the durable retirement identity consumed by retry and recovery.
    identity = [published.st_dev, published.st_ino] if isinstance(published, os.stat_result) else published
    proof = {
        "schema_version": 1, "intent_id": _digest(intent),
        "identity": _digest(identity), "created_parents": mutation["created_parents"],
    }
    save_document(path, proof, private_root=vault, darwin_acl=True)
    original = Path(mutation["backup_ref"]["path"])
    evidence = (intent_path, path, original)
    native = nullcontext()
    if os.name == "nt":
        evidence += (_acl_sidecar(original),)
        native = _hold_private_windows_evidence(vault, evidence)
    identities = tuple(_lstat(_canonical(member)) for member in evidence)
    if any(observed is None for observed in identities):
        _fail("preservation-failed", "upgrade retirement evidence disappeared before disposal", exit_code=3)
    with native as native_recheck:
        check_original()
        for journal, document in ((intent_path, intent_document), (path, proof)):
            if read_file(journal, darwin_private_root=vault) != canonical_json_bytes(document):
                _fail("intent-mismatch", "upgrade retirement publication or intent changed before disposal")

        def recheck() -> None:
            for member, observed in zip(evidence, identities):
                _require_same_observation(observed, _lstat(_canonical(member)))
            if native_recheck is not None:
                native_recheck()

        yield recheck


def _removed_graft_operation(resource: Mapping[str, Any]) -> bool:
    if resource.get("kind") not in {"mcp", "shell"}:
        return False
    details = resource.get("details")
    text = json.dumps(details if isinstance(details, Mapping) else {}, default=str)
    return any(
        marker in text
        for marker in (
            "sbtd-graft",
            "sbtd_graft_entry",
            "graft-mcp",
            "graft-hooks",
            "graft-omp-mcp",
        )
    )


def _attributed_mutation(
    action: Mapping[str, Any], row: Mapping[str, Any], intent: Mapping[str, Any]
) -> bool | None:
    """Attribute only outcomes that match the sealed bytes and permissions."""
    if row.get("result") in _COMPLETED_TOKENS:
        return True
    if "mode_before" in intent:
        if not action.get("mutation_started"):
            return False
        if "published" in action:
            return True if "commit_identity" in row else None
        if row.get("mechanical_after") == intent["mechanical_before"] and (
            row.get("mode_after") == intent["mode_before"]
            and (_WINDOWS_ACL not in intent or row.get(_WINDOWS_ACL_AFTER) == intent[_WINDOWS_ACL])
            and (_POSIX_OWNER not in intent or row.get(_POSIX_OWNER_AFTER) == intent[_POSIX_OWNER])
            and (_DARWIN_PROVENANCE not in intent or row.get(_DARWIN_PROVENANCE_AFTER) == intent[_DARWIN_PROVENANCE])
        ):
            try:
                _require_retirement_identity(
                    Path(intent["target"]), intent["identity_before"], intent["mode_before"], intent.get(_POSIX_OWNER),
                )
            except ContractError:
                return None
            return False
        return None
    if not action.get("mutation_started"):
        return False
    if action.get("published") is not None:
        return True if "commit_identity" in row else None
    if row.get("reason") in ("state-conflict", "plan-stale", "render-drift", "invalid-inventory"):
        return False
    return None


def _write_resource(
    sealed: Mapping[str, Any],
    fresh: Mapping[str, Any],
    backup_ref: dict[str, Any] | None,
    package_root: Path | None,
    expected: Mapping[str, Any],
    mutation: dict[str, Any],
    before_withdrawal: Callable[[], None] | None = None,
) -> None:
    target = Path(sealed["target"])
    scope = target.parent
    mechanical = _retirement_file_state(target) if sealed["kind"] == "retirement" else snapshot(target)
    if mechanical != expected or (
        (mechanical if sealed["kind"] == "retirement" else _payload_state(target)) != sealed["before"]
    ):
        _fail("state-conflict", "a target changed immediately before its write")
    if sealed["kind"] == "retirement":
        mode_before = sealed["details"].get("mode_before")
        identity = sealed["details"].get("identity_before")
        owner = sealed["details"].get(_POSIX_OWNER)
        observed = _require_retirement_identity(target, identity, mode_before, owner)
        permissions = _retirement_binding(sealed)
        guard: dict[str, Any] = {"expected_posix_identity": observed}
        replay: dict[str, Any]
        if os.name == "nt":
            if _WINDOWS_ACL not in permissions:
                _fail("windows-acl-unrecorded", "Windows retirement requires a sealed native ACL")
            if backup_ref is None or snapshot(Path(backup_ref["path"])) != expected:
                _fail("preservation-failed", "retirement original changed before its write", exit_code=3)
            vault = mutation["windows_vault"]
            mode = int(mode_before, 8)
            raw = _read_upgrade_acl(backup_ref, vault, permissions[_WINDOWS_ACL])
            guard = {
                "expected_windows_digest": permissions[_WINDOWS_ACL],
                "expected_windows_identity": identity,
                "expected_windows_mode": mode,
                "before_cutover": partial(
                    _check_windows_retirement_original, Path(backup_ref["path"]), vault,
                    expected["checksum"], mode, mutation["windows_original_ids"], _bytes_digest(raw),
                ),
            }
            replay = {"windows_permissions": raw, "windows_mode": mode}
        else:
            replay = {"posix_mode": int(mode_before, 8), "posix_owner": tuple(permissions[_POSIX_OWNER])}
            guard.update(_retirement_posix_options(permissions))
        if sys.platform.startswith("linux"):
            guard["before_cutover"] = mutation["preserve_linux_original"]
        elif _DARWIN_PROVENANCE in permissions:
            guard["before_cutover"] = mutation["preserve_darwin_retirement"]
        if "retirement_intent" in mutation:
            intent_document, intent_path, vault = mutation["retirement_intent"]
            check_original = guard.get("before_cutover") or partial(_check_retirement_original, backup_ref, vault, permissions)

            def check_cutover() -> None:
                check_original()
                _require_saved(intent_path, intent_document)

            guard.update(
                before_cutover=check_cutover,
                before_dispose=partial(_hold_upgrade_retirement_publication, mutation, check_original),
            )
        if sealed["details"].get("action") == "remove-file":
            mutation["mutation_started"] = True
            remove_reference(
                target, expected, scope=scope, **guard,
                on_commit=lambda: mutation.update(published=None),
            )
            return
        content = _hosts_module().render_resource(fresh, package_root=package_root)
        if not isinstance(content, (bytes, bytearray)):
            _fail("invalid-inventory", "rendered retirement content must be bytes")
        if _bytes_digest(bytes(content)) != sealed["desired"]["checksum"]:
            _fail("render-drift", "freshly rendered retirement content differs from the sealed desired state")
        mutation["mutation_started"] = True
        write_file(
            target, bytes(content), expected, scope=scope, **guard, **replay,
            on_commit=lambda observation: mutation.update(published=observation),
        )
        return
    if _removed_graft_operation(sealed):
        _fail(
            "unsupported-in-rc.3",
            "a sealed plan still contains Graft operations; regenerate the plan",
        )
    if sealed["kind"] in ("mcp", "shell"):
        content = _hosts_module().render_resource(fresh, package_root=package_root)
        if not isinstance(content, (bytes, bytearray)):
            _fail("invalid-inventory", "rendered host content must be bytes")
        if _bytes_digest(bytes(content)) != sealed["desired"]["checksum"]:
            _fail(
                "render-drift",
                "freshly rendered host content differs from the sealed desired state",
            )
        mutation["mutation_started"] = True
        write_file(
            target, bytes(content), expected, scope=scope,
            on_commit=lambda observation: mutation.update(published=observation),
        )
        return
    source_path = Path(fresh["source"]["path"])
    overlay = _fresh_notices(fresh, package_root)
    project = sealed["kind"] == "skill" and fresh["source"]["state"] != sealed["desired"]
    if overlay or project:
        # Assemble one unit before the guarded replacement. Never add notices to a live target.
        with tempfile.TemporaryDirectory(prefix="sbtd-upgrade-skill-") as directory:
            candidate = Path(directory).resolve() / "payload"
            layout = skill_layout(source_path, package_root or _trusted_package_root())
            copy_skill_tree(source_path, candidate, layout, symlinks=True)
            _purge_stage_caches(candidate)
            if overlay:
                copy_notices(candidate, overlay)
            _install_verified_payload(candidate, sealed, target, expected, scope, backup_ref, mutation, before_withdrawal)
        return
    _install_verified_payload(source_path, sealed, target, expected, scope, backup_ref, mutation, before_withdrawal)


def _install_verified_payload(
    source_path: Path, sealed: Mapping[str, Any], target: Path, expected: Mapping[str, Any],
    scope: Path, backup_ref: dict[str, Any] | None, mutation: dict[str, Any],
    before_withdrawal: Callable[[], None] | None,
) -> None:
    if _payload_state(source_path) != sealed["desired"]:
        _fail(
            "plan-stale",
            "a payload source changed since the plan was sealed",
        )
    mutation["mutation_started"] = True
    install_reference(
        {"path": str(source_path), "state": mutation["mechanical_desired"]},
        target,
        expected,
        scope=scope,
        backup_ref=backup_ref,
        replacement_backup=mutation.get("replacement_backup"),
        before_withdrawal=before_withdrawal,
        before_publish=mutation.get("before_package_publish"),
        on_commit=lambda observation: mutation.update(published=observation),
    )


# ---------------------------------------------------------------------------
# verify_upgrade
# ---------------------------------------------------------------------------


def _validate_link_authorizations(
    link_authorizations: Sequence[Mapping[str, Any]] | None,
    *,
    plan_id: str,
    payload: Mapping[str, Any],
    probe: bool,
) -> list[dict[str, Any]] | None:
    """Bind precise linked-Skill authorizations to this plan before any probe."""
    if link_authorizations is None:
        return None
    if not probe:
        _fail(
            "invalid-argument",
            "link authorizations are only meaningful for an explicit probe verification",
        )
    if isinstance(link_authorizations, (str, bytes)) or not isinstance(
        link_authorizations, Sequence
    ):
        _fail("invalid-argument", "link authorizations must be a sequence of documents")
    from sbtd_probe_links import validate_link_authorization

    hosts = payload["scope"].get("hosts") or []
    sealed = []
    for document in link_authorizations:
        sealed_payload = validate_link_authorization(document, plan_id=plan_id, hosts=hosts)
        sealed.append(
            {
                "authorization_id": document["authorization_id"],
                "payload": sealed_payload,
            }
        )
    seen: set[tuple[str, str]] = set()
    for item in sealed:
        key = (item["payload"]["host_id"], os.path.normpath(item["payload"]["skill_path"]))
        if key in seen:
            _fail(
                "authorization-conflict",
                "duplicate link authorizations for one host and Skill path",
            )
        seen.add(key)
    return sealed


def verify_upgrade(
    plan: Mapping[str, Any],
    *,
    receipt: Mapping[str, Any] | None = None,
    probe: bool = False,
    link_authorizations: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Read-only verification: managed payload state plus separate host evidence."""
    plan_id, payload = _validate_plan(plan)
    if any(row["kind"] in ("mcp", "shell") for row in payload["resources"]):
        _fail("unsupported-in-rc.3", "a sealed plan still contains Graft operations; regenerate the plan")
    vault = require_private_directory(Path(payload["backup_root"]))
    stored = vault / f"upgrade-plan-{plan_id}.json"
    saved = snapshot(stored)["type"] != "absent"
    if saved:
        _require_saved(stored, plan)
    if saved and any(
        row["kind"] == "retirement" and row["decision"] in _WRITABLE for row in payload["resources"]
    ):
        if receipt is not None:
            _bound_upgrade_receipt(plan, receipt, vault)
        # A pre-write checkpoint may predate a durable retirement outcome.
        receipt = _latest_receipt(vault, "upgrade-receipt-", "plan_id", plan_id, None, _validate_upgrade_receipt)
    receipt_rows: dict[str, dict[str, Any]] = {}
    receipt_id: str | None = None
    if receipt is not None:
        receipt_id, receipt_payload = _validate_upgrade_receipt(receipt)
        if receipt_payload["plan_id"] != plan_id:
            _fail("receipt-mismatch", "the receipt belongs to a different plan")
        for row in receipt_payload["resources"]:
            if isinstance(row, Mapping) and isinstance(row.get("id"), str):
                receipt_rows[row["id"]] = dict(row)
    if not isinstance(probe, bool):
        _fail("invalid-argument", "probe must be a boolean")
    completed, retirement_faults = (
        _verify_completed_retirements(plan, vault, receipt, receipt_rows) if saved else ({}, {})
    )
    completed_targets = sorted(row["target"] for row in completed.values())
    directory_faults: set[str] = set()
    domain_faults: dict[str, tuple[str, str]] = {}
    observed_hosts = (
        _hosts_module()._read_only_scope_hosts(payload["scope"], completed_targets, domain_faults)
        if payload["scope"].get("hosts") else None
    )
    if saved:
        # Verification observes registrations, not a hypothetical write footprint.
        fresh, disclosure, _config_paths = _derive_retirement(
            payload["scope"], payload["resources"], vault,
            {row["target"]: row["backup_ref"] for row in completed.values()},
            observe=True, directory_faults=directory_faults,
            domain_faults=domain_faults, observed_hosts=observed_hosts,
        )
    else:
        baseline, fresh, _domains, disclosure, _config_paths = _derive_resources(
            payload["scope"], None, vault=vault, observe_retirement=True,
            directory_faults=directory_faults, domain_faults=domain_faults, observed_hosts=observed_hosts,
        )
    disclosure = _observe_upgrade_receipt_domains(payload, disclosure)
    returned_registrations = _observe_recreated_retirements(payload["resources"], completed, disclosure)
    if not saved:
        _check_plan_fresh(
            [row for row in payload["resources"] if row["kind"] != "retirement"],
            [row for row in fresh if row["kind"] != "retirement"],
            payload["baseline"], baseline,
        )
    sealed_links = _validate_link_authorizations(
        link_authorizations, plan_id=plan_id, payload=payload, probe=probe
    )
    sealed = {row["id"]: row for row in payload["resources"] if row["kind"] == "retirement"}
    if probe and not {row["path"] for row in payload.get("graftRetirement", {}).get("candidates", [])}.issubset(
        row["target"] for row in sealed.values() if row["decision"] in _WRITABLE
    ):
        _fail("plan-stale", "retirement disclosure names writes omitted from the sealed resource set")
    # Unverified originals block host execution, not independent disk observations.
    probe_refused = probe and bool(retirement_faults)
    hosts_report = _verify_host_domains(
        payload["scope"], probe and not probe_refused, None if probe_refused else sealed_links,
        completed_targets, domain_faults, returned_registrations,
    )
    if probe_refused:
        hosts_report["probe"] = True
        hosts_report["probe_refusal"] = {"status": "blocked", "reason": "retirement-original-unverified"}

    resources: list[dict[str, Any]] = []
    exceptions: list[str] = []
    drifted = False
    observed = {row["id"]: row for row in fresh if row["kind"] == "retirement"}
    package = payload["baseline"]["source"]["path"]
    for identifier, row in sealed.items():
        if identifier not in completed and identifier not in retirement_faults and (
            identifier not in observed or _identity_view(row, package) != _identity_view(observed[identifier], package)
        ):
            retirement_faults[identifier] = "retirement-unverified"
    blocked = bool(directory_faults) or disclosure["stop"] or bool(observed.keys() - sealed.keys())
    blocked = blocked or "probe_refusal" in hosts_report
    if probe:
        normalize_platform = getattr(
            _inventory_module(), "normalize_host_platform", None
        )
        if normalize_platform is None:
            _fail(
                "inventory-unavailable",
                "the upgrade inventory module does not expose platform normalization",
            )
        required_hosts = {
            host["id"] for host in payload["scope"].get("hosts", [])
            if normalize_platform(host["platform"]) in ("codex", "omp")
        }
        reported_hosts = {
            row.get("id") for row in hosts_report.get("hosts", []) if isinstance(row, Mapping)
        }
        required_profiles = {
            str(Path(profile["path"])) for profile in payload["scope"].get("shell_profiles", [])
        }
        reported_profiles = {
            str(Path(row["path"])) for row in hosts_report.get("shell_profiles", [])
            if isinstance(row, Mapping) and isinstance(row.get("path"), str)
        }
        blocked = blocked or bool(required_hosts - reported_hosts or required_profiles - reported_profiles)
        blocked = blocked or any(
            row.get("id") in required_hosts and row.get("applicability", "supported") != "supported"
            for row in hosts_report.get("hosts", []) if isinstance(row, Mapping)
        )
    for resource in payload["resources"]:
        row = _verify_resource(
            resource, completed.get(resource["id"], receipt_rows.get(resource["id"])),
            blocked_reason=retirement_faults.get(resource["id"]),
        )
        resources.append(row)
        if row["result"] == "preserved":
            exceptions.append(row["id"])
        elif row["result"] in ("drift", "missing"):
            drifted = True
        elif row["result"] == "blocked":
            blocked = True
    host_verdict, host_exceptions = _host_verdict(hosts_report, probe=probe)
    if host_verdict == "blocked":
        blocked = True
    elif host_verdict == "drift":
        drifted = True
    for resource_id in host_exceptions:
        if resource_id not in exceptions:
            exceptions.append(resource_id)
    resource_targets = {row["target"] for row in resources}
    exceptions.extend(
        target for target, decision in sorted(_scope_decisions(payload["scope"]).items())
        if decision == "preserve" and target not in resource_targets and target not in exceptions
    )

    if blocked:
        status = "blocked"
    elif drifted:
        status = "drift"
    elif exceptions:
        status = "exceptions"
    else:
        status = "aligned"
    verification_payload = {
        "verification_schema": VERIFICATION_SCHEMA,
        "plan_id": plan_id,
        "receipt_id": receipt_id,
        "baseline_id": payload["baseline"]["baseline_id"],
        "status": status,
        "probe": probe,
        "resources": resources,
        "exceptions": exceptions,
        "domains": payload["domains"],
        "hosts": dict(hosts_report),
    }
    if "graftRetirement" in payload or disclosure["stop"] or disclosure.get("candidates"):
        verification_payload["graftRetirement"] = disclosure
    return {
        "schema_version": 1,
        "status": status,
        "verification_id": _digest(verification_payload),
        "payload": verification_payload,
    }


def _observe_recreated_retirements(
    resources: Sequence[Mapping[str, Any]], completed: Mapping[str, Mapping[str, Any]],
    disclosure: dict[str, Any],
) -> set[str]:
    """A live registration that reverses a completed retirement is not ordinary drift."""
    targets = {
        resource["target"] for resource in resources
        if resource["id"] in completed and any(
            item["role"] != "agents-fence" for item in resource["details"]["items"]
        )
    }
    if not targets:
        return set()
    blocked = disclosure["blocked"]
    existing = {row.get("id") for row in blocked}
    returned = set()
    for key in ("preserved", "candidates", "blocked"):
        for row in disclosure.get(key, []):
            path = row.get("path")
            if path not in targets or row.get("launcher") is None:
                continue
            returned.add(path)
            if row["id"] not in existing:
                blocked.append({**row, "write_authority": False, "reason": "retired-registration-reappeared"})
                existing.add(row["id"])
    if returned:
        disclosure["stop"] = True
        disclosure["stop_reason"] = disclosure.get("stop_reason") or "retired-registration-reappeared"
    return returned


def _observe_upgrade_receipt_domains(
    payload: Mapping[str, Any], disclosure: dict[str, Any],
) -> dict[str, Any]:
    bindings = payload.get("graftRetirement", {}).get("launcher_bindings", [])
    if not bindings:
        return disclosure
    from sbtd_launcher_retirement import observe_launcher_domain

    pairs = {tuple(pair) for pair in payload["scope"].get("retirement_bindings", [])}
    seen = set()
    hosts = _hosts_module()
    for binding in bindings:
        for raw_domain in binding.get("domains", []):
            try:
                domain = _expect_mapping(raw_domain, "receipt-selected domain")
                retirement = domain.get("retirement")
                if retirement is None:
                    continue
                pair = tuple(retirement[key]["path"] for key in ("plan_ref", "receipt_ref"))
                scope_id = _digest([list(pair), domain["configs"], domain["projects"], domain.get("context")])
                if scope_id in seen:
                    continue
                seen.add(scope_id)
                if pair not in pairs:
                    _fail("binding-violation", "the receipt domain is not selected by the upgrade scope")
                report, _paths = observe_launcher_domain(domain, environ=os.environ)
                observed = hosts._retirement().render_candidates(report, purpose="upgrade")
            except (ContractError, OSError, KeyError, TypeError) as error:
                reason = error.code if isinstance(error, ContractError) else "receipt-domain-unverified"
                observed = {
                    "stop": True, "stop_reason": reason, "blocked": [{
                        "path": None, "classification": "blocked", "verification": "unproven",
                        "write_authority": False, "global_effect": False, "reason": reason,
                    }],
                }
            if observed["stop"]:
                disclosure["stop"] = True
                disclosure["stop_reason"] = disclosure.get("stop_reason") or observed["stop_reason"]
            for key in ("blocked", "preserved"):
                rows = hosts._public_rows(observed.get(key, []))
                for row in rows:
                    row["write_authority"] = False
                    if not any((item.get("id"), item.get("path"), item.get("reason")) ==
                               (row["id"], row["path"], row["reason"]) for item in disclosure.get(key, [])):
                        disclosure.setdefault(key, []).append(row)
    return disclosure


def _verify_host_domains(
    scope: Mapping[str, Any], probe: bool, links: Sequence[Mapping[str, Any]] | None,
    completed_targets: Sequence[str],
    domain_faults: Mapping[str, tuple[str, str]],
    returned_registrations: set[str],
) -> dict[str, Any]:
    verify = _hosts_module().verify_hosts
    hosts = scope.get("hosts", [])
    if probe and not hosts and scope.get("retirement_bindings"):
        report = verify(scope, package_root=None, probe=probe, link_authorizations=links,
                        completed_targets=completed_targets)
        return {
            **_expect_mapping(report, "host verification"),
            "probe_refusal": {"status": "blocked", "reason": "receipt-scope-observation-only"},
        }
    if not hosts:
        report = verify(scope, package_root=None, probe=probe, link_authorizations=links,
                        completed_targets=completed_targets)
        return _expect_mapping(report, "host verification")

    result: dict[str, Any] = {"probe": probe, "hosts": [], "shell_profiles": []}
    for host in hosts:
        if fault := domain_faults.get(host["id"]):
            path, reason = fault
            result["hosts"].append({
                "id": host["id"], "platform": host["platform"], "status": "blocked",
                "disk": {"status": "blocked", "problems": [{"path": path, "reason": reason}]},
                "host": {"status": "unverified"}, "legacy": {"status": "unknown"},
            })
            continue
        observed_configs = [host["config"]]
        if host["platform"] == "codex":
            observed_configs.append(str(Path(host["config_home"]) / "hooks.json"))
        if probe and any(
            same_file_entry(Path(path), Path(config))
            for path in returned_registrations for config in observed_configs
        ):
            result["hosts"].append({
                "id": host["id"], "platform": host["platform"], "applicability": "supported",
                "status": "blocked", "disk": {"status": "not-applicable"}, "runtime": {"status": "not-applicable"},
                "host": {"status": "unverified", "reason": "retired-registration-reappeared"},
                "legacy": {"status": "present"},
            })
            continue
        try:
            report = _expect_mapping(verify(
                {**scope, "hosts": [host], "shell_profiles": []}, package_root=None, probe=probe,
                link_authorizations=None if links is None else [
                    item for item in links if item["payload"]["host_id"] == host["id"]
                ], completed_targets=completed_targets,
            ), "host verification")
        except (ContractError, OSError) as error:
            reason = error.code if isinstance(error, ContractError) else "read-failed"
            result["hosts"].append({
                "id": host["id"], "platform": host["platform"], "status": "blocked",
                "disk": {"status": "blocked", "reason": reason}, "host": {"status": "unverified"},
            })
        else:
            result["hosts"].extend(report.get("hosts", []))
    if scope.get("shell_profiles"):
        report = _expect_mapping(verify(
            {**scope, "hosts": []}, package_root=None, probe=probe, completed_targets=completed_targets,
        ), "shell verification")
        result["shell_profiles"] = report.get("shell_profiles", [])
    return result


def _verify_completed_retirements(
    plan: Mapping[str, Any], vault: Path, receipt: Mapping[str, Any] | None,
    rows: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, Mapping[str, Any]], dict[str, str]]:
    selected = {
        resource["id"]: resource for resource in plan["payload"]["resources"]
        if resource["kind"] == "retirement" and resource["decision"] in _WRITABLE
        and (row := rows.get(resource["id"])) is not None and (
            row["result"] in (*_RETIREMENT_WRITES, "pending") or row["mutated"] is True and "commit_identity" in row
        )
    }
    if receipt is None or not selected:
        return {}, {}
    _bound_upgrade_receipt(plan, receipt, vault)
    intents = _upgrade_intents(vault, plan["plan_id"], [rows[identifier] for identifier in selected])
    completed = {}
    faults = {}
    for identifier, resource in selected.items():
        row = rows[identifier]
        binding = _retirement_binding(resource, allow_unrecorded_posix=True)
        intent = intents.get(identifier)
        if row["result"] == "pending" and intent is None:
            continue
        _check_retirement_intent(resource, intent, binding, plan["plan_id"])
        _check_retirement_row(resource, row, intent, binding)
        if row["result"] == "pending" or "commit_identity" in row:
            proof = _read_upgrade_commit(vault, plan["plan_id"], row, intent, permissions=binding)
            if row["result"] == "pending":
                if proof is None:
                    continue
                row = proof[0]
            elif proof is None or not _matches_binding(row, {
                "commit_identity": proof[0]["commit_identity"], "after": resource["desired"],
                "mechanical_after": resource["desired"], **binding,
            }):
                _fail("receipt-mismatch", "retirement outcome does not bind its verified publication")
        # Binding failures are fatal; only a bound original's disk evidence may block one row.
        backup = _bound_retirement_original(resource, intent["backup_ref"], vault, plan["plan_id"])
        try:
            _check_retirement_original(backup, vault, binding)
        except (ContractError, OSError) as error:
            faults[identifier] = error.code if isinstance(error, ContractError) else "read-failed"
        else:
            completed[identifier] = row
    return completed, faults


def _verify_resource(
    resource: Mapping[str, Any], receipt_row: Mapping[str, Any] | None, *, blocked_reason: str | None = None,
) -> dict[str, Any]:
    base = {
        "id": resource["id"],
        "kind": resource["kind"],
        "target": resource["target"],
        "classification": resource["classification"],
        "decision": resource["decision"],
        "desired": resource["desired"],
    }
    if blocked_reason is not None:
        return {
            **base, "measured": _measured(resource["target"], retirement=True),
            "result": "blocked", "reason": blocked_reason,
        }
    if resource["decision"] == "blocked":
        return {
            **base,
            "measured": _measured(resource["target"], retirement=resource["kind"] == "retirement"),
            "result": "blocked",
            "reason": "decision-blocked",
        }
    permissions = _retirement_binding(resource, allow_unrecorded_posix=True)
    try:
        target = Path(resource["target"])
        access = {}
        if permissions:
            measured, access, identity = _observe_retirement_file(target)
        else:
            measured = _retirement_file_state(target) if resource["kind"] == "retirement" else _payload_state(target)
    except (ContractError, OSError) as error:
        return {
            **base,
            "measured": None,
            "result": "blocked",
            "reason": error.code if isinstance(error, ContractError) else "read-failed",
        }
    result: str
    reason: str | None = None
    if resource["decision"] == "preserve":
        result = "preserved"
    elif measured == resource["desired"]:
        result = "aligned"
    elif measured["type"] == "absent":
        result = "missing"
    else:
        result = "drift"
        if measured == resource["before"]:
            reason = "not-applied"
    if result == "aligned" and permissions:
        if os.name == "posix" and _POSIX_OWNER not in permissions:
            reason, result = "posix-ownership-unrecorded", "blocked"
        elif sys.platform == "darwin" and _DARWIN_PROVENANCE not in permissions:
            reason, result = "darwin-metadata-unrecorded", "blocked"
        elif not _matches_binding(access, _expected_retirement_access(permissions, after=True)):
            reason = ("windows-permissions-drift" if _WINDOWS_ACL in permissions
                      else _retirement_permission_drift(access, permissions))
            result = "drift"
        elif receipt_row is not None and (recorded := receipt_row.get("commit_identity")) is not None and (
            (identity is None and measured["type"] != "absent") or _digest(identity) != recorded
        ):
            reason, result = "receipt-outcome-diverged", "drift"
    if (
        result == "aligned" and receipt_row is not None
        and receipt_row.get("result") == "failed" and receipt_row.get("commit_identity") is not None
    ):
        # A measured live write does not discharge a failed retained-object disposal.
        reason, result = receipt_row["reason"], "blocked"
    if (
        receipt_row is not None
        and receipt_row.get("result") in _COMPLETED_TOKENS
        and measured != receipt_row.get("after")
    ):
        result = "drift"
        reason = "receipt-outcome-diverged"
    return {**base, "measured": measured, "result": result, "reason": reason}


def _host_verdict(
    report: Mapping[str, Any], *, probe: bool = False
) -> tuple[str | None, list[str]]:
    """Readonly alignment is disk-only; explicitly requested probes must finish."""
    blocked = False
    failed = False
    exceptions: list[str] = []

    def status(value: Any) -> str | None:
        token = value.get("status") if isinstance(value, Mapping) else value
        return token if isinstance(token, str) else None

    for collection in ("hosts", "shell_profiles"):
        rows = report.get(collection, [])
        for entry in rows:
            if not isinstance(entry, Mapping):
                blocked = True
                continue
            disk_record = entry.get("disk")
            disk = status(disk_record)
            decision = disk_record.get("decision") if isinstance(disk_record, Mapping) else entry.get("decision")
            if disk == "blocked":
                blocked = True
            elif disk in ("drifted", "missing"):
                if decision == "preserve":
                    identifier = entry.get("id", entry.get("path"))
                    if isinstance(identifier, str):
                        exceptions.append(identifier)
                else:
                    failed = True
            if entry.get("applicability") == "unsupported":
                continue
            required: list[str | None] = []
            if collection == "hosts":
                required.append(status(entry.get("runtime")))
            host = entry.get("host")
            checks = host.get("checks") if isinstance(host, Mapping) else None
            if isinstance(checks, Mapping):
                keys = ("binding", "protocol", "host_load", "skills") if collection == "hosts" else ("command_resolution",)
                for key in keys:
                    token = status(checks.get(key))
                    # Only binding may be inapplicable for a supported host probe.
                    if collection == "hosts" and key != "binding" and token == "not-applicable":
                        token = None
                    required.append(token)
            else:
                required.append(status(host))
                if probe and collection == "hosts":
                    required.append(None)  # A summary without check results is not execution evidence.
            if "failed" in required:
                failed = True
            elif probe and any(token not in {"verified", "not-applicable"} for token in required):
                blocked = True
            # live_reload and legacy are separate, nonrequested dimensions.
    # Blocked evidence always outranks drift: one blocked domain must never
    # be hidden by another domain's drift, and per-domain rows stay intact.
    return ("blocked" if blocked else "drift" if failed else None), exceptions


# ---------------------------------------------------------------------------
# Recovery
# ---------------------------------------------------------------------------


def _require_saved(path: Path, document: Mapping[str, Any]) -> None:
    if canonical_json_bytes(_load_document_file(path)) != canonical_json_bytes(document):
        _fail("evidence-mismatch", "a document differs from the immutable vault evidence")


def _cacheless_mechanical_state(
    path: Path, overlay: Mapping[str, Path] | None = None, *, layout: str = "physical",
) -> dict[str, Any]:
    state = snapshot(path)
    if state["type"] != "directory":
        return state
    _state, entries = directory_snapshot(path)
    caches = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"}
    payload_entries = [
        entry for entry in entries
        if not any(part in caches for part in Path(entry["path"]).parts)
        and not (entry["type"] == "file" and entry["path"].endswith((".pyc", ".pyo")))
    ]
    if layout != "physical":
        for entry in payload_entries:
            if entry["type"] == "file":
                entry["path"] = layout_path(entry["path"], layout)
    if overlay:
        payload_entries.append({"path": NOTICE_DIR, "type": "directory", "checksum": None})
        payload_entries.extend({"path": relative, **snapshot(source)} for relative, source in overlay.items())
    if overlay or layout != "physical":
        payload_entries.sort(key=lambda entry: entry["path"])
    return {"type": "directory", "checksum": _digest(payload_entries)}


def _authorize_recovery_evidence(
    plan: Mapping[str, Any], rows: Sequence[Mapping[str, Any]], vault: Path,
) -> None:
    """Writable JSON is evidence, never authority: rederive trusted goals first."""
    payload = plan["payload"]
    trusted = _trusted_package_root()
    source = Path(payload["baseline"]["source"]["path"])
    isolated = trusted.parent == vault / "self"
    if not isolated:
        trusted = _trusted_upgrade_source(payload, vault)
    sealed = {row["id"]: row for row in payload["resources"]}
    completed_retirements = {
        row["id"] for row in rows
        if (resource := sealed.get(row["id"])) is not None
        and resource["kind"] == "retirement"
        and resource["decision"] in _WRITABLE
        and resource["before"]["type"] == "file"
        and resource["desired"]["type"] in {"file", "absent"}
        and (row.get("result") in _RETIREMENT_WRITES or "commit_identity" in row)
        and row.get("mutated") is True
        and all(row.get(key) == resource[key] for key in ("kind", "target", "decision", "before", "desired"))
        and row.get("after") == row.get("mechanical_after") == resource["desired"]
    }
    baseline, fresh, _domains, disclosure, _config_paths = _derive_resources(
        payload["scope"], trusted, host_package_root=trusted, vault=vault,
        completed_originals={
            sealed[identifier]["target"]: {
                "path": str(_upgrade_original_path(vault, plan["plan_id"], identifier)),
                "state": sealed[identifier]["before"],
            }
            for identifier in completed_retirements
        },
    )
    expected = {row["id"]: row for row in fresh}
    missing = set(sealed) - set(expected)
    if not missing.issubset(completed_retirements) or set(expected) - set(sealed):
        _fail("plan-stale", "recovery resource identities do not derive from the trusted catalog")
    if not _same_retirement(payload, disclosure, completed_paths={sealed[identifier]["target"] for identifier in missing}):
        _fail("plan-stale", "retirement disclosure differs from a fresh derivation")
    if baseline["baseline_id"] != payload["baseline"]["baseline_id"] or baseline["source"]["state"] != payload["baseline"]["source"]["state"]:
        _fail("source-stale", "the trusted recovery package no longer matches the batch baseline")
    expected.update({identifier: sealed[identifier] for identifier in missing})
    _check_decisions(payload)
    for identifier, resource in sealed.items():
        if identifier in missing:
            continue
        actual = _identity_view(resource, str(source))
        derived = _identity_view(expected[identifier], baseline["source"]["path"])
        if identifier in completed_retirements:
            # Restoration republishes the original bytes, not the retired object.
            # The upgrade intent, checked below, still binds the original identity.
            actual["bindings"]["retirement"].pop("identity_before")
            derived["bindings"]["retirement"].pop("identity_before")
        if resource["kind"] in ("mcp", "shell"):
            # Bind managed intent independently from unrelated live file bytes.
            actual["desired"] = derived["desired"] = None
            actual["managed_goal"] = resource["details"].get("managed_digest")
            derived["managed_goal"] = expected[identifier]["details"].get("managed_digest")
        if canonical_json_bytes(actual) != canonical_json_bytes(derived):
            _fail("plan-stale", "recovery content or source pins do not derive from the trusted package")
    intents = _upgrade_intents(vault, plan["plan_id"], rows)
    checkpoints = _scan_documents(vault, "upgrade-receipt-")
    initial_rows: set[str] = set()
    for document in checkpoints:
        _identifier, checkpoint = _validate_upgrade_receipt(document)
        if checkpoint["plan_id"] == plan["plan_id"]:
            for item in checkpoint["resources"]:
                if item["result"] == "pending" and item["after"] is None:
                    initial_rows.add(_digest([
                        item["id"], item["before"], item["desired"], item.get("backup_ref"), item.get(_WINDOWS_ACL),
                        item.get(_POSIX_OWNER), item.get("attempt_id"),
                    ]))
    for row in rows:
        if row.get("mutated") is False and row.get("result") != "pending":
            continue
        resource = sealed.get(row["id"])
        intent = intents.get(row["id"])
        if resource is None or resource["decision"] not in _WRITABLE:
            _fail("receipt-mismatch", "recovery row has no permitted catalog write")
        if intent is None:
            if row["result"] == "pending":
                continue
            _fail("intent-missing", "recovery requires the bound write intent")
        if intent.get("plan_id") != plan["plan_id"] or intent.get("resource_id") != row["id"] or any(
            intent.get(key) != resource.get(key) for key in ("target", "before", "desired")
        ):
            _fail("intent-mismatch", "recovery intent contradicts the canonical write")
        permissions = _retirement_binding(resource)
        if permissions:
            _check_retirement_intent(resource, intent, permissions, plan["plan_id"])
            _check_retirement_row(resource, row, intent, permissions)
            if row.get("mutated") is True and not _matches_binding(row, permissions):
                _fail("receipt-mismatch", "a completed retirement does not match its sealed permissions outcome")
        canonical_goal = (
            _mechanical_install_state(expected[row["id"]], trusted, recovery=True)
            if resource["kind"] in ("skill", "agents") else resource["desired"]
        )
        if intent.get("mechanical_desired") != canonical_goal:
            _fail("intent-mismatch", "intent goal does not match trusted payload bytes")
        if row.get("mutated") is True and (
            row.get("after") != resource["desired"]
            or row.get("mechanical_after") != canonical_goal
        ):
            _fail("receipt-mismatch", "a completed write does not match its intended canonical goal")
        if "commit_identity" in row:
            proof = _read_upgrade_commit(vault, plan["plan_id"], row, intent, permissions=permissions)
            if proof is None or proof[0]["commit_identity"] != row["commit_identity"]:
                _fail("receipt-mismatch", "the receipt does not bind its write completion proof")
        initial = _digest([
            row["id"], resource["before"], resource["desired"], intent.get("backup_ref"), intent.get(_WINDOWS_ACL),
            intent.get(_POSIX_OWNER), intent.get("attempt_id"),
        ]) in initial_rows
        if not initial:
            _fail("checkpoint-missing", "recovery requires a bound pre-write checkpoint")
        backup = intent.get("backup_ref")
        if permissions:
            _check_retirement_original(_bound_retirement_original(resource, backup, vault, plan["plan_id"]), vault, permissions)
        elif resource["before"]["type"] != "absent":
            if backup is None or Path(backup["path"]) != _upgrade_original_path(vault, plan["plan_id"], row["id"]):
                _fail("preservation-failed", "recovery original has no authorized backup", exit_code=3)
            if snapshot(Path(backup["path"])) != backup["state"] or _payload_state(Path(backup["path"])) != resource["before"]:
                _fail("preservation-failed", "recovery backup differs from the original pre-state", exit_code=3)
        if row.get("backup_ref") != backup or intent.get("mechanical_before") != row.get("mechanical_before"):
            _fail("receipt-mismatch", "receipt preservation evidence differs from its intent")


def _recovery_step_binding(step: Mapping[str, Any]) -> dict[str, Any]:
    return {key: step[key] for key in ("step_id", "resource_id", "target", "action", "expected_current", "restore_state")}


def _recovery_intent_path(vault: Path, recovery_id: str, step_id: str, attempt_id: str | None = None) -> Path:
    suffix = f"-{attempt_id}" if attempt_id is not None else ""
    return vault / "intents" / f"rintent-{recovery_id[:16]}-{step_id[:32]}{suffix}.json"


def _recovery_intent_binding(recovery_id: str, step: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "intent_schema": "upgrade-recovery-intent", "recovery_id": recovery_id,
        **{key: step[key] for key in ("step_id", "target", "action", "expected_current", "restore_state")},
        **({"expected_file_identity": step["expected_file_identity"]} if "expected_file_identity" in step else {}),
        **_recovery_permission_binding(step),
    }


def _read_recovery_intent(path: Path, recovery_id: str, step: Mapping[str, Any]) -> dict[str, Any]:
    require_private_directory(path.parent)
    document = _load_document_file(path)
    intent = _expect_mapping(document.get("payload"), "recovery intent")
    if document.get("schema_version") != 1 or not _matches_binding(intent, _recovery_intent_binding(recovery_id, step)):
        _fail("intent-mismatch", "recovery continuation intent contradicts its step")
    return intent


def _recovery_publication(
    vault: Path, recovery_id: str, step: Mapping[str, Any], prior: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    if prior is None:
        return None
    binding = _recovery_step_binding(step)
    if not _matches_binding(prior, binding):
        _fail("receipt-mismatch", "a recovery result differs from its confirmed step")
    attempt_id = prior.get("attempt_id")
    if attempt_id is None:
        return None
    intent_path = _recovery_intent_path(vault, recovery_id, step["step_id"], attempt_id)
    path = _upgrade_commit_path(intent_path)
    if _lstat(path) is None:
        return None
    intent = _read_recovery_intent(intent_path, recovery_id, step)
    if intent.get("attempt_id") != attempt_id or intent.get("step_digest") != _digest(step):
        _fail("intent-mismatch", "recovery publication belongs to a different attempt or step")
    if step["expected_mechanical"]["type"] == "directory" and intent.get("directory_cutover") != _directory_cutover_witness(step):
        _fail("intent-mismatch", "recovery directory permissions differ from the native attempt")
    checkpoint_id = _expect_hex(intent.get("checkpoint_id"), "recovery pre-write checkpoint ID")
    observed_id, checkpoint = _validate_recovery_receipt(
        _load_document_file(vault / f"upgrade-recovery-receipt-{checkpoint_id}.json"),
    )
    if observed_id != checkpoint_id or checkpoint["recovery_id"] != recovery_id or not any(
        _matches_binding(row, {**binding, "attempt_id": attempt_id, "result": "pending", "after": None, "mechanical_after": None})
        for row in checkpoint["steps"]
    ):
        _fail("checkpoint-missing", "recovery publication has no bound pre-write checkpoint")
    if os.name == "nt":
        _assert_private_upgrade_original(path)
    proof = _load_document_file(path)
    if set(proof) != {"schema_version", "intent_id", "identity"} or (
        proof["schema_version"] != 1 or proof["intent_id"] != _digest(intent)
        or ("publication_id" in prior and prior["publication_id"] != _digest(proof))
    ):
        _fail("intent-mismatch", "recovery completion proof does not match its attempt")
    if step["action"] == "restore":
        _expect_hex(proof["identity"], "restored object identity")
    elif proof["identity"] is not None:
        _fail("intent-mismatch", "a recovery removal proof cannot name a live object")
    return proof


def _record_recovery_publication(
    witness: os.stat_result | str | None, step: Mapping[str, Any], intent: Mapping[str, Any],
    intent_path: Path, vault: Path,
) -> dict[str, Any]:
    identity = _digest(witness) if isinstance(witness, str) else _upgrade_object_identity(witness)
    if (witness is None) != (step["action"] == "remove") or (witness is not None and identity is None):
        _fail("preservation-failed", "recovery lacks a verified native publication identity", exit_code=3)
    proof = {"schema_version": 1, "intent_id": _digest(intent), "identity": identity}
    _save_once(_upgrade_commit_path(intent_path), proof, vault)
    return proof


def _recovery_publication_matches(step: Mapping[str, Any], proof: Mapping[str, Any]) -> bool:
    try:
        target = _canonical(Path(step["target"]))
        observation = _lstat(target)
        if observation is None:
            return step["action"] == "remove" and proof["identity"] is None
        if proof["identity"] is None:
            return False
        goal = step["backup_ref"]["state"]
        permissions = _recovery_permission_binding(step)
        identity = _upgrade_object_identity(observation)
        if permissions:
            measured, access, file_identity = _observe_retirement_file(target)
            if measured != goal or not _matches_binding(access, _expected_retirement_access(permissions, after=False)):
                return False
            if isinstance(file_identity, str):
                identity = _digest(file_identity)
        elif snapshot(target) != goal or _payload_state(target) != step["restore_state"]:
            return False
        if step["expected_mechanical"]["type"] == "directory":
            mode = _directory_cutover_witness(step)["root_mode"]
            if mode is not None and stat.S_IMODE(observation.st_mode) != mode:
                return False
        _require_same_observation(observation, _lstat(_canonical(target)))
        return identity is not None and identity == proof["identity"]
    except (ContractError, OSError):
        return False


def _recovery_disposal_path(intent_path: Path) -> Path:
    return intent_path.with_name(f"disposal-{intent_path.name}")


def _require_recovery_disposal(
    vault: Path, recovery_id: str, step: Mapping[str, Any], prior: Mapping[str, Any], proof: Mapping[str, Any],
) -> None:
    intent_path = _recovery_intent_path(vault, recovery_id, step["step_id"], prior["attempt_id"])
    path = _recovery_disposal_path(intent_path)
    if _lstat(path) is None:
        _fail("state-conflict", "recovery publication is verified but disposal was not recorded; reconcile manually")
    if os.name == "nt":
        _assert_private_upgrade_original(path)
    disposal = _load_document_file(path)
    refs = disposal.get("retained_refs")
    error = disposal.get("disposal_error")
    if (
        disposal.get("schema_version") != 1 or disposal.get("publication_id") != _digest(proof)
        or not isinstance(refs, list) or (error is None and refs)
        or (error is not None and not isinstance(error, str))
        or ("disposal_error" in prior and prior["disposal_error"] != error)
    ):
        _fail("intent-mismatch", "recovery disposal evidence does not match its publication")
    if error is None:
        return
    if not refs:
        _fail("state-conflict", "a recovery disposal failure requires manual reconciliation")
    parent = Path(step["target"]).parent
    held = []
    for item in refs:
        ref = _expect_mapping(item, "retained recovery reference")
        artifact = Path(_expect_abs_path(ref.get("path"), "retained recovery path"))
        parts = relative_to_directory(artifact, parent)
        if not parts or not parts[0].startswith(
            (".sbtd-recovery-retired-", ".sbtd-retirement-stage-", ".sbtd-migration-held-", ".sbtd-migration-stage-")
        ):
            _fail("receipt-mismatch", "a retained recovery path is outside its staging scope")
        if _lstat(artifact) is not None:
            held.append(artifact)
    if held:
        raise RetainedObjectError(*held)


def _legacy_absent_restore(
    vault: Path, recovery_id: str, step: Mapping[str, Any], prior: Mapping[str, Any] | None,
) -> bool:
    # Only a legacy checkpoint can use an intent without an attempt ID.
    # A newer attempt must prove its own publication, even if the old intent remains.
    if (
        prior is None or "attempt_id" in prior or "publication_id" in prior
        or prior["result"] not in ("pending", "failed")
        or step["action"] != "restore" or step["kind"] == "retirement"
        or snapshot(Path(step["target"])) != _ABSENT
    ):
        return False
    path = _recovery_intent_path(vault, recovery_id, step["step_id"])
    if _lstat(path) is None:
        return False
    intent = _read_recovery_intent(path, recovery_id, step)
    return "attempt_id" not in intent


def _check_recovery_binding(recovery_plan: Mapping[str, Any]) -> dict[str, os.stat_result]:
    payload = recovery_plan["payload"]
    original = payload.get("upgrade_plan")
    receipt = payload.get("upgrade_receipt")
    if not isinstance(original, Mapping) or not isinstance(receipt, Mapping):
        _fail("evidence-missing", "recovery requires its bound upgrade evidence")
    derived, observations = _plan_recovery(original, receipt)
    expected = derived["payload"]
    vault = Path(payload["backup_root"])
    recovery_id = recovery_plan["recovery_id"]
    previous = _latest_receipt(
        vault, "upgrade-recovery-receipt-", "recovery_id", recovery_id,
        None, _validate_recovery_receipt,
    )
    outcomes = {
        row["step_id"]: row for row in previous["payload"]["steps"]
    } if previous is not None else {}
    sealed = {step["step_id"]: step for step in payload["steps"]}
    restored_registrations = []
    for step in expected["steps"]:
        # A blocked attribution or missing backup is never a retry exception.
        if step["reason"] != "live-drift":
            continue
        approved = sealed.get(step["step_id"])
        if approved is None:
            continue
        prior = outcomes.get(step["step_id"])
        proof = _recovery_publication(vault, recovery_id, approved, prior)
        if proof is not None:
            accepted = _recovery_publication_matches(approved, proof)
        else:
            accepted = _legacy_absent_restore(vault, recovery_id, approved, prior)
        if accepted:
            step.update(status="actionable", reason=None)
            if "expected_file_identity" in approved:
                step["expected_file_identity"] = approved["expected_file_identity"]
            if approved["kind"] == "retirement":
                restored_registrations.append(approved)
    expected["status"] = "blocked" if any(step["status"] == "blocked" for step in expected["steps"]) else "planned"
    if payload != expected:
        _fail("plan-stale", "recovery effects or eligibility differ from the trusted evidence")
    if restored_registrations:
        resources = {row["id"]: row for row in original["payload"]["resources"]}
        for step in restored_registrations:
            _require_recovery_launchers(resources[step["resource_id"]], step, payload["steps"])
    return observations


def plan_recovery(
    plan: Mapping[str, Any], receipt: Mapping[str, Any]
) -> dict[str, Any]:
    """Read-only recovery plan over measured writes, including interrupted intents."""
    _require_isolated_dependencies()
    document, _ = _plan_recovery(plan, receipt)
    return document


def _bound_recovery_rows(
    receipt: Mapping[str, Any], resources: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    rows = {row["id"]: row for row in receipt["payload"]["resources"]}
    if rows.keys() != resources.keys():
        _fail("receipt-mismatch", "a cumulative receipt must cover the exact upgrade resource set")
    for identifier, row in rows.items():
        resource = resources[identifier]
        binding = {key: resource[key] for key in ("kind", "target", "decision", "before", "desired")}
        if not _matches_binding(row, binding):
            _fail("receipt-mismatch", "a cumulative receipt row differs from its sealed resource")
        result, mutated = row["result"], row["mutated"]
        read_only_result = {"keep": "kept", "preserve": "preserved"}.get(resource["decision"])
        if read_only_result is not None:
            valid = result == read_only_result and mutated is False
        else:
            valid = resource["decision"] in _WRITABLE and (
                result == "failed"
                or (result in _COMPLETED_TOKENS and mutated is True)
                or (result == "pending" and mutated is False
                    and row.get("after") is None and row.get("mechanical_after") is None)
            )
        if not valid:
            _fail("receipt-mismatch", "a cumulative receipt outcome contradicts its sealed decision")
    return rows


def _legacy_skipped_publications(
    receipt: Mapping[str, Any], rows: Mapping[str, Mapping[str, Any]],
    resources: Mapping[str, Mapping[str, Any]], vault: Path,
) -> set[str]:
    """Follow unchanged legacy retry rows back to a recorded execution."""
    carried = {
        identifier for identifier, row in rows.items()
        if row["kind"] in ("agents", "skill", "retirement")
        and row["result"] == "skipped-complete"
        and "attempt_id" not in row and "commit_identity" not in row
    }
    succeeded: set[str] = set()
    current = receipt["payload"]
    while carried and (previous_id := current.get("previous_receipt_id")) is not None:
        path = vault / f"upgrade-receipt-{previous_id}.json"
        if _lstat(path) is None:
            break
        predecessor = _load_document_file(path)
        predecessor_id, previous = _validate_upgrade_receipt(predecessor)
        if predecessor_id != previous_id:
            _fail("receipt-mismatch", "an upgrade predecessor differs from its receipt link")
        if previous["sequence"] + 1 != current["sequence"] or any(
            previous.get(key) != current.get(key) for key in ("plan_id", "baseline_id", "backup_root")
        ):
            break
        previous_rows = _bound_recovery_rows(predecessor, resources)
        next_carried: set[str] = set()
        for identifier in carried:
            row, earlier = rows[identifier], previous_rows[identifier]
            result = earlier["result"]
            if result not in ("succeeded", "skipped-complete") or earlier.keys() != row.keys() or any(
                earlier[key] != value for key, value in row.items() if key != "result"
            ):
                continue
            if result == "succeeded":
                succeeded.add(identifier)
            else:
                next_carried.add(identifier)
        carried, current = next_carried, previous
    return succeeded


def _recovery_rows(
    plan: Mapping[str, Any], receipt: Mapping[str, Any], vault: Path,
) -> tuple[list[dict[str, Any]], set[str]]:
    payload = plan["payload"]
    resources = {resource["id"]: resource for resource in payload["resources"]}
    latest = _latest_receipt(
        vault, "upgrade-receipt-", "plan_id", plan["plan_id"],
        None, _validate_upgrade_receipt,
    )
    if latest is None:
        _fail("evidence-missing", "recovery requires a persisted upgrade checkpoint")
    original_rows = _bound_recovery_rows(receipt, resources)
    if latest == receipt:
        latest_rows = original_rows
    else:
        _bound_upgrade_receipt(plan, latest, vault)
        latest_rows = _bound_recovery_rows(latest, resources)
    intents = _upgrade_intents(vault, plan["plan_id"], list(latest_rows.values()))
    rows: list[dict[str, Any]] = []
    for identifier, original in original_rows.items():
        # Later bound outcomes replace failed and pending rows alike. Keep the
        # original order so a retry without changed effects does not stale recovery.
        row = dict(latest_rows[identifier])
        if original["mutated"] is True and row["mutated"] is not True:
            _fail("receipt-mismatch", "a cumulative receipt omitted a proven write")
        resource = resources[identifier]
        intent = intents.get(identifier)
        if row["result"] == "pending" and intent is not None:
            if any(
                intent.get(key) != resource.get(key) for key in ("target", "before", "desired")
            ) or intent.get("plan_id") != plan["plan_id"]:
                _fail("corrupt-evidence", "an interruption intent leaves the sealed resource set")
            target = Path(row["target"])
            permissions = _retirement_binding(resource)
            if permissions:
                _check_retirement_intent(resource, intent, permissions, plan["plan_id"])
            proof = _read_upgrade_commit(vault, plan["plan_id"], row, intent, permissions=permissions)
            if proof is not None:
                rows.append(proof[0])
                continue
            measured = _retirement_file_state(target) if permissions else snapshot(target)
            if measured != intent["mechanical_before"] or (
                permissions and not _retirement_permissions_match(target, measured, permissions)
            ):
                row.update({
                    "result": "failed", "after": measured if permissions else _measured(row["target"]),
                    "mutated": None, "mechanical_after": measured,
                    "mechanical_before": intent["mechanical_before"],
                    "backup_ref": intent["backup_ref"],
                    "created_parents": intent.get("created_parents", []),
                    "reason": "unattributed-outcome",
                })
        rows.append(row)
    return rows, _legacy_skipped_publications(latest, latest_rows, resources, vault)


def _plan_recovery(
    plan: Mapping[str, Any], receipt: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, os.stat_result]]:
    plan_id, plan_payload = _validate_plan(plan)
    vault = require_private_directory(Path(plan_payload["backup_root"]))
    receipt_id = _bound_upgrade_receipt(plan, receipt, vault)
    _require_saved(vault / f"upgrade-plan-{plan_id}.json", plan)
    recovery_rows, legacy_publications = _recovery_rows(plan, receipt, vault)
    _authorize_recovery_evidence(plan, recovery_rows, vault)
    allowed = {resource["id"]: resource for resource in plan_payload["resources"]}
    steps: list[dict[str, Any]] = []
    observations: dict[str, os.stat_result] = {}
    blocked = False
    for row in recovery_rows:
        if row.get("result") not in ("succeeded", "reconciled", "skipped-complete", "failed"):
            continue
        if row.get("mutated") is False:
            continue
        if row.get("after") is None or row.get("mechanical_after") is None:
            _fail("unmeasured-outcome", "recovery cannot authorize an unmeasured resource outcome")
        if row.get("mechanical_after") == row.get("mechanical_before") and row.get("mutated") is not None:
            continue
        resource = allowed[row["id"]]
        resource_id = row["id"]
        target = row["target"]
        path = Path(target)
        retirement = row["kind"] == "retirement"
        observed = _lstat(_canonical(path)) if row["kind"] in ("agents", "skill") else None
        live = None if retirement else _payload_state(path)
        step_id = _digest(["upgrade-recovery-step", plan_id, receipt_id, resource_id])
        base = {
            "step_id": step_id,
            "resource_id": resource_id,
            "kind": row["kind"],
            "target": target,
            "expected_current": row["after"],
            "created_parents": list(row.get("created_parents", [])),
            "expected_mechanical": row["mechanical_after"],
        }
        if row["kind"] in {"mcp", "shell"}:
            was_present = row["before"]["type"] != "absent"
            steps.append({
                **base,
                "action": "restore" if was_present else "remove",
                "restore_state": row["before"] if was_present else None,
                "backup_ref": row.get("backup_ref"),
                "status": "blocked",
                "reason": "unsupported-in-rc.3",
            })
            blocked = True
            continue
        was_present = row["before"]["type"] != "absent"
        identity = row.get("commit_identity")
        # rc.2 also marked byte-only reconciliations as complete. A retry
        # carries that outcome forward without adding a publication witness.
        legacy_success = "attempt_id" not in row and (
            row["result"] == "succeeded" or resource_id in legacy_publications
        )
        if row.get("mutated") is not True or (identity is None and not legacy_success):
            steps.append({
                **base, "action": "restore" if was_present else "remove",
                "restore_state": row["before"] if was_present else None,
                "backup_ref": row.get("backup_ref"), "status": "blocked",
                "reason": "unattributed-outcome",
            })
            blocked = True
            continue
        if retirement:
            permissions = _retirement_binding(resource)
            base.update(permissions)
            try:
                live, access, observed_identity = _observe_retirement_file(Path(target))
            except (ContractError, OSError):
                live, access, observed_identity = None, {}, None
            if live != row["mechanical_after"] or not _matches_binding(
                access, _expected_retirement_access(permissions, after=True)
            ):
                steps.append({
                    **base, "action": "restore" if was_present else "remove",
                    "restore_state": row["before"] if was_present else None,
                    "backup_ref": row.get("backup_ref"), "status": "blocked",
                    "reason": "live-drift",
                })
                blocked = True
                continue
        if identity is not None:
            if retirement:
                current_identity = _digest(observed_identity) if live["type"] == "absent" or observed_identity is not None else None
            else:
                current_identity = _upgrade_object_identity(observed)
        else:
            current_identity = None
        if live != row["after"] or identity != current_identity or (
            not retirement and (observed is None or not observed.st_ino or snapshot(path) != row["mechanical_after"])
        ):
            steps.append(
                {
                    **base,
                    "action": "restore" if was_present else "remove",
                    "restore_state": row["before"] if was_present else None,
                    "backup_ref": row.get("backup_ref"),
                    "status": "blocked",
                    "reason": "live-drift",
                }
            )
            blocked = True
            continue
        if observed is not None:
            # Carry the exact object matched against the trusted endpoint into
            # the executor, rather than re-adopting matching bytes at cutover.
            _require_same_observation(observed, _lstat(_canonical(path)))
            observations[step_id] = observed
        if not was_present:
            steps.append(
                {
                    **base,
                    "action": "remove",
                    "restore_state": None,
                    "backup_ref": None,
                    "status": "actionable",
                    "reason": None,
                }
            )
            continue
        backup_ref = row.get("backup_ref")
        if backup_ref is not None:
            if Path(backup_ref["path"]) != _upgrade_original_path(vault, plan_id, resource_id):
                _fail("receipt-mismatch", "an original backup has an unauthorized path")
        if backup_ref is None or (
            snapshot(Path(backup_ref["path"])) != backup_ref["state"]
        ):
            steps.append(
                {
                    **base,
                    "action": "restore",
                    "restore_state": row["before"],
                    "backup_ref": backup_ref,
                    "status": "blocked",
                    "reason": "backup-missing",
                }
            )
            blocked = True
            continue
        if row["kind"] == "retirement" and live["type"] == "file":
            base["expected_file_identity"] = observed_identity
        steps.append(
            {
                **base,
                "action": "restore",
                "restore_state": row["before"],
                "backup_ref": backup_ref,
                "status": "actionable",
                "reason": None,
            }
        )
    for step in steps:
        if step["kind"] == "retirement" and step["status"] == "actionable":
            try:
                _require_recovery_launchers(allowed[step["resource_id"]], step, steps, allow_scheduled=True)
            except ContractError as error:
                if error.code != "launcher-dependency-conflict":
                    raise
                step.update(status="blocked", reason=error.code)
                blocked = True
    payload = {
        "recovery_schema": RECOVERY_PLAN_SCHEMA,
        "plan_id": plan_id,
        "receipt_id": receipt_id,
        "backup_root": str(vault),
        "status": "blocked" if blocked else "planned",
        "steps": steps,
        "upgrade_plan": dict(plan),
        "upgrade_receipt": dict(receipt),
    }
    return {"schema_version": 1, "recovery_id": _digest(payload), "payload": payload}, observations


def apply_recovery(
    recovery_plan: Mapping[str, Any],
    *,
    confirmed: str | None,
    receipt: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Guarded recovery via the staged, digest-bound isolated executor."""
    recovery_id, payload = _validate_recovery_plan(recovery_plan)
    _require_confirmation(confirmed, recovery_id)
    _require_isolated_dependencies()
    if payload["status"] != "planned" or any(
        step["status"] != "actionable" for step in payload["steps"]
    ):
        _fail(
            "blocked-recovery-step",
            "the recovery plan seals blocked steps; reconcile and re-plan first",
        )
    vault = require_private_directory(Path(payload["backup_root"]))
    with _upgrade_execution_lock(vault, payload["plan_id"]) as handoff:
        return _apply_recovery_locked(recovery_plan, recovery_id, payload, vault, receipt, handoff)


def _apply_recovery_locked(
    recovery_plan: Mapping[str, Any], recovery_id: str, payload: Mapping[str, Any],
    vault: Path, receipt: Mapping[str, Any] | None, handoff: str,
) -> dict[str, Any]:
    _check_recovery_binding(recovery_plan)
    previous: dict[str, Any] | None = None
    if receipt is not None:
        _validate_recovery_receipt(receipt)
        _require_saved(vault / f"upgrade-recovery-receipt-{receipt['recovery_receipt_id']}.json", receipt)
        previous = dict(receipt)
    stage = _upgrade_execution_stage(payload["upgrade_plan"], vault)
    plan_ref = _save_once(
        vault / f"upgrade-recovery-plan-{recovery_id}.json", recovery_plan, vault
    )
    argv = [
        "--internal-apply-recovery",
        "--recovery-id",
        recovery_id,
        "--plan-file",
        plan_ref["path"],
    ]
    if previous is not None:
        previous_id = previous["recovery_receipt_id"]
        receipt_ref = _save_once(
            vault / f"upgrade-recovery-receipt-{previous_id}.json", previous, vault
        )
        argv += ["--receipt-file", receipt_ref["path"]]
    try:
        document = _run_isolated(stage["runner"], argv, handoff=handoff)
    except ContractError as error:
        raise _isolated_batch_evidence(
            error,
            vault,
            phase="recovery",
            plan_id=payload["plan_id"],
            recovery_id=recovery_id,
            intent_prefix=f"rintent-{recovery_id[:16]}-",
            id_field="step_id",
        ) from error
    _validate_recovery_receipt(document)
    if document["payload"]["recovery_id"] != recovery_id:
        _fail(
            "self-upgrade-failed",
            "the isolated executor returned a receipt for a different plan",
            exit_code=3,
        )
    return document

def _apply_recovery_local(
    recovery_plan: Mapping[str, Any],
    *,
    confirmed: str | None,
    receipt: Mapping[str, Any] | None,
    package_root: Path | None,
    executor_isolated: bool = False,
) -> dict[str, Any]:
    recovery_id, payload = _validate_recovery_plan(recovery_plan)
    _require_confirmation(confirmed, recovery_id)
    if payload["status"] != "planned" or any(
        step["status"] != "actionable" for step in payload["steps"]
    ):
        _fail(
            "blocked-recovery-step",
            "the recovery plan seals blocked steps; reconcile and re-plan first",
        )
    vault = require_private_directory(Path(payload["backup_root"]))
    observations = _check_recovery_binding(recovery_plan)
    if receipt is not None:
        _validate_recovery_receipt(receipt)
        _require_saved(vault / f"upgrade-recovery-receipt-{receipt['recovery_receipt_id']}.json", receipt)
        if receipt["payload"]["recovery_id"] != recovery_id:  # type: ignore[index]
            _fail(
                "receipt-mismatch",
                "the receipt belongs to a different recovery plan",
            )

    previous = _latest_receipt(
        vault,
        "upgrade-recovery-receipt-",
        "recovery_id",
        recovery_id,
        dict(receipt) if receipt is not None else None,
        _validate_recovery_receipt,
    )
    prior_steps: dict[str, dict[str, Any]] = {}
    previous_id: str | None = None
    sequence = 0
    if previous is not None:
        previous_id = previous["recovery_receipt_id"]
        sequence = previous["payload"]["sequence"] + 1
        for row in previous["payload"]["steps"]:
            if isinstance(row, Mapping) and isinstance(row.get("step_id"), str):
                prior_steps[row["step_id"]] = dict(row)

    actions: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    for step in payload["steps"]:
        try:
            action = _reconcile_step(
                step, prior_steps.get(step["step_id"]), vault, recovery_id, observations.get(step["step_id"]),
            )
        except RetainedObjectError as error:
            _retain_preflight_error(error, vault, "recovery", plan_id=payload["plan_id"],
                                    recovery_id=recovery_id, step_id=step["step_id"])
        if action["verb"] == "write":
            actions.append(action)
        else:
            results.append(action["row"])

    for action in actions:
        step = action["step"]
        if _POSIX_OWNER in step:
            try:
                preflight_posix_permissions(
                    Path(step["target"]), tuple(step[_POSIX_OWNER]), int(step["mode_before"], 8),
                    **_retirement_posix_options(step),
                )
            except RetainedObjectError as error:
                _retain_preflight_error(error, vault, "recovery", plan_id=payload["plan_id"],
                                        recovery_id=recovery_id, step_id=step["step_id"])

    _ensure_private_subdir(vault, "intents")
    executor = {
        "isolated": executor_isolated,
        "runner": str(Path(__file__).resolve()),
        "package_state": None,
    }
    # Restore the payloads before reactivating any of their retired callers.
    actions.sort(key=lambda action: action["step"]["kind"] == "retirement")
    attempt_id = secrets.token_hex(32) if actions else None
    for action in actions:
        _record_result(results, {**_step_row(action["step"], "pending", None), "attempt_id": attempt_id})
    try:
        # Close forward execution for the original plan even if recovery is
        # interrupted before its first write. This marker grants no authority.
        plan_id = payload["plan_id"]
        _save_once(_recovery_started_path(vault, plan_id), {"schema_version": 1, "plan_id": plan_id}, vault)
        initial_payload = _recovery_receipt_payload(
            recovery_id, payload, vault, previous_id, sequence, results, None, executor
        )
        initial = _receipt_document(initial_payload, "recovery_receipt_id")
        _save_once(
            vault / f"upgrade-recovery-receipt-{initial['recovery_receipt_id']}.json", initial, vault
        )
        failure: dict[str, Any] | None = None
        for action in actions:
            if failure is not None:
                break
            step = action["step"]
            intent = {
                **_recovery_intent_binding(recovery_id, step),
                "attempt_id": attempt_id,
                "step_digest": _digest(step),
                "checkpoint_id": initial["recovery_receipt_id"],
            }
            if step["expected_mechanical"]["type"] == "directory":
                intent["directory_cutover"] = _directory_cutover_witness(step)
            intent_path = _recovery_intent_path(vault, recovery_id, step["step_id"], attempt_id)
            _save_once(intent_path, {"schema_version": 1, "payload": intent}, vault)
            publication = None

            def published(witness: os.stat_result | str | None) -> None:
                nonlocal publication
                publication = _record_recovery_publication(witness, step, intent, intent_path, vault)

            error_code = None
            retained = None
            try:
                _execute_step(
                    step, action["mechanical_before"], vault=vault, on_commit=published,
                    expected_live=action.get("expected_live"),
                    before_publish=partial(_require_recovery_reactivation, recovery_plan, step)
                    if step["kind"] == "retirement" else None,
                )
            except (ContractError, OSError) as error:
                error_code = error.code if isinstance(error, ContractError) else "write-failed"
                retained = getattr(error, "retained_refs", None)
            publication_id = _digest(publication) if publication is not None else None
            disposal_error = error_code if publication is not None else None
            if publication_id is not None:
                # Keep disposal independent of both the native witness and the cumulative receipt.
                _save_once(_recovery_disposal_path(intent_path), {
                    "schema_version": 1, "publication_id": publication_id,
                    "disposal_error": disposal_error, "retained_refs": retained or [],
                }, vault)
            goal = _ABSENT if step["action"] == "remove" else step["backup_ref"]["state"]
            expected_after = _ABSENT if step["action"] == "remove" else step["restore_state"]
            row = _step_row(
                step, "failed" if error_code is not None else "succeeded",
                _measured(step["target"], retirement=step["kind"] == "retirement"), reason=error_code,
            )
            permissions = _recovery_permission_binding(step)
            if error_code is None and (
                publication is None or row["after"] != expected_after or row["mechanical_after"] != goal
                or (permissions and not _matches_binding(row, _expected_retirement_access(permissions, after=False)))
                or not _recovery_publication_matches(step, publication)
            ):
                error_code = "state-conflict"
                row.update(result="failed", reason=error_code)
            row["attempt_id"] = attempt_id
            if publication_id is not None:
                row["publication_id"] = publication_id
            if disposal_error is not None:
                row["disposal_error"] = disposal_error
            if error_code is not None:
                failure = {"step_id": step["step_id"], "code": error_code}
                if retained:
                    failure["retained_refs"] = retained
            _record_result(results, row)
            receipt_payload = _recovery_receipt_payload(
                recovery_id,
                payload,
                vault,
                previous_id,
                sequence,
                results,
                failure,
                executor,
            )
            document = _receipt_document(receipt_payload, "recovery_receipt_id")
            _save_once(
                vault / f"upgrade-recovery-receipt-{document['recovery_receipt_id']}.json",
                document,
                vault,
            )

        receipt_payload = _recovery_receipt_payload(
            recovery_id, payload, vault, previous_id, sequence, results, failure, executor
        )
        document = _receipt_document(receipt_payload, "recovery_receipt_id")
        _save_once(
            vault / f"upgrade-recovery-receipt-{document['recovery_receipt_id']}.json",
            document,
            vault,
        )
    except (ContractError, OSError) as error:
        raise _batch_halt(
            error,
            vault,
            phase="recovery",
            plan_id=payload["plan_id"],
            recovery_id=recovery_id,
            intent_prefix=f"rintent-{recovery_id[:16]}-",
            id_field="step_id",
        ) from error
    return document


def _recovery_receipt_payload(
    recovery_id: str,
    plan_payload: Mapping[str, Any],
    vault: Path,
    previous_id: str | None,
    sequence: int,
    results: list[dict[str, Any]],
    failure: dict[str, Any] | None,
    executor: Mapping[str, Any],
) -> dict[str, Any]:
    failed = any(row["result"] == "failed" for row in results)
    succeeded = any(row["result"] in _COMPLETED_TOKENS for row in results)
    if failed and succeeded:
        status = "partial"
    elif failed:
        status = "failed"
    elif any(row["result"] == "pending" for row in results):
        status = "partial"
    else:
        status = "complete"
    return {
        "receipt_schema": RECOVERY_RECEIPT_SCHEMA,
        "recovery_id": recovery_id,
        "plan_id": plan_payload["plan_id"],
        "upgrade_receipt_id": plan_payload["receipt_id"],
        "backup_root": str(vault),
        "previous_receipt_id": previous_id,
        "sequence": sequence,
        "status": status,
        "executor": dict(executor),
        "steps": list(results),
        "failure": failure,
    }


def _step_row(
    step: Mapping[str, Any],
    result: str,
    after: dict[str, Any] | None,
    *,
    reason: str | None = None,
) -> dict[str, Any]:
    if result not in _STEP_RESULT_TOKENS:
        _fail("invalid-argument", "unknown step result token")
    row = {
        **_recovery_step_binding(step),
        "result": result,
        "after": after,
        "mechanical_after": _mechanical_measured(step["target"]) if after is not None else None,
        "reason": reason,
    }
    _record_retirement_access(row, after, _recovery_permission_binding(step))
    return row


def _recovery_retired_path(step: Mapping[str, Any]) -> Path:
    # Derived from the revalidated plan, not a path supplied by a receipt.
    ident = _expect_hex(step["step_id"], "directory recovery step ID")
    return Path(step["target"]).with_name(f".sbtd-recovery-retired-{ident}")


def _directory_cutover_witness(step: Mapping[str, Any]) -> dict[str, Any]:
    mode = None
    if os.name == "posix" and step["action"] == "restore" and step["restore_state"]["type"] == "directory":
        mode = stat.S_IMODE(_canonical(Path(step["backup_ref"]["path"])).lstat().st_mode)
    return {"version": 1, "root_mode": mode}


def _check_recovery_cutover(step: Mapping[str, Any], live: Mapping[str, Any]) -> None:
    retired = _recovery_retired_path(step)
    if _lstat(retired) is not None:
        # Matching bytes (or an absent target) cannot authorize disposal of a remnant.
        raise RetainedObjectError(retired)
    witness = _directory_cutover_witness(step)
    if (witness["root_mode"] is not None and live == step["restore_state"]
            and stat.S_IMODE(_canonical(Path(step["target"])).lstat().st_mode) != witness["root_mode"]):
        _fail("state-conflict", "restored directory mode differs from its private original")


def _reconcile_step(
    step: dict[str, Any], prior: dict[str, Any] | None, vault: Path, recovery_id: str,
    expected_live: os.stat_result | None,
) -> dict[str, Any]:
    target = Path(step["target"])
    live = _payload_state(target)
    mechanical = snapshot(target)
    if step["expected_mechanical"]["type"] == "directory":
        _check_recovery_cutover(step, live)
    proof = _recovery_publication(vault, recovery_id, step, prior)
    completed = prior is not None and prior["result"] in _COMPLETED_TOKENS
    if proof is not None and prior is not None:
        if not _recovery_publication_matches(step, proof):
            _fail("state-conflict", "a recovery publication no longer matches its verified object")
        _require_recovery_disposal(vault, recovery_id, step, prior, proof)
        row = _step_row(step, "skipped-complete" if completed else "reconciled", live)
        row.update(attempt_id=prior["attempt_id"], publication_id=_digest(proof))
        return {"verb": "record", "row": row}
    if completed or (prior is not None and "publication_id" in prior):
        _fail("state-conflict", "a recovery outcome has no bound native publication proof")
    current = live == step["expected_current"] and mechanical == step["expected_mechanical"]
    permissions = _recovery_permission_binding(step)
    if current and permissions:
        current = _retirement_permissions_match(target, live, permissions, after=True)
    if current:
        if step["kind"] in ("agents", "skill"):
            if expected_live is None:
                _fail("state-conflict", "the recovery target has no bound live observation")
            _require_same_observation(expected_live, _lstat(_canonical(target)))
        return {"verb": "write", "step": step, "mechanical_before": mechanical, "expected_live": expected_live}
    if _legacy_absent_restore(vault, recovery_id, step, prior):
        return {"verb": "write", "step": step, "mechanical_before": dict(_ABSENT)}
    _fail("state-conflict", "a recovery target changed since the recovery plan was sealed")


def _retired_registrations(resource: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Per-entry observations for this file, without any unrelated report rows."""
    report = resource["details"].get("report")
    rows = report.get("items") if isinstance(report, Mapping) else None
    if not isinstance(rows, list):
        return []
    return [
        {key: item.get(key) for key in ("role", "entry", "action", "before", "status", "launcher")}
        for item in rows
        if isinstance(item, Mapping) and item.get("path") == resource["target"]
        and item.get("write_authority") is True
    ]


def _require_recovery_launchers(
    resource: Mapping[str, Any], step: Mapping[str, Any], steps: Sequence[Mapping[str, Any]],
    *, allow_scheduled: bool = False,
) -> None:
    items = resource["details"]["items"]
    if (
        Path(resource["target"]).name.casefold() == "agents.md"
        and items and all(item["role"] == "agents-fence" for item in items)
    ):
        return
    from sbtd_retirement import _watch, launcher_availability_matches

    # The retained original, not the live registration or an untrusted
    # locator on the recovery document, determines the restored operands.
    roles = {item["role"] for item in items}
    if "fixed-root-mcp" in roles:
        # Historical fixed-root items encode the host through the actual
        # selected config format, not through the common item role.
        roles.remove("fixed-root-mcp")
        roles.add("codex-mcp" if Path(resource["target"]).suffix.casefold() == ".toml" else "omp-mcp")
    role = next(iter(roles)) if len(roles) == 1 and roles <= {"codex-mcp", "codex-hooks", "omp-mcp"} else None
    if role is None or step["action"] != "restore":
        _fail("launcher-dependency-conflict", "the recovery lacks a known launcher registration")
    raw = read_file(Path(step["backup_ref"]["path"]), step["backup_ref"]["state"])
    recognized, _ = _watch(raw, role, set())
    observations = _retired_registrations(resource)
    entry_set = [{"role": row["role"], "entry": row["entry"]} for row in observations]
    candidate_id = _digest([resource["target"], entry_set])
    if not observations or any(item["id"] != candidate_id for item in items):
        _fail("launcher-dependency-conflict", "the recovered registrations lack sealed entry observations")
    recognized_by_entry = dict(recognized)
    launchers = set()
    for row in observations:
        entry, launcher = row["entry"], row["launcher"]
        presence = launcher.get("presence") if isinstance(launcher, Mapping) else None
        if (
            row["before"] != step["backup_ref"]["state"] or row["action"] != resource["details"]["action"]
            or presence not in ("absent", "present")
            or launcher.get("present") is not (presence == "present")
            or row["status"] != ("dangling" if presence == "absent" else "proven")
            or not isinstance(entry, str) or entry not in recognized_by_entry
            or launcher.get("path") != recognized_by_entry[entry]
        ):
            _fail("launcher-dependency-conflict", "the recovered registration's launcher is not proven")
        launchers.add((recognized_by_entry[entry], presence))
    for launcher, presence in sorted(launchers):
        if presence == "absent" and not launcher_availability_matches(launcher, presence):
            _fail("launcher-dependency-conflict", "the originally dangling launcher is no longer absent")
        path = Path(launcher)
        provider = next((row for row in steps if row["kind"] == "skill"
                         and path_contains(path, Path(row["target"]))), None)
        if provider is not None and not (presence == "absent" and provider["action"] == "remove"):
            root = Path(provider["target"])
            backup = provider.get("backup_ref")
            relative = relative_to_directory(path, root)
            if (
                provider["action"] != "restore" or backup is None or not relative
                or snapshot(Path(backup["path"])) != backup["state"]
            ):
                _fail("launcher-dependency-conflict", "the launcher Skill original is not proven")
            if allow_scheduled:
                if not launcher_availability_matches(str(Path(backup["path"]).joinpath(*relative)), presence):
                    _fail("launcher-dependency-conflict", "the Skill original changes launcher availability")
                continue
            if snapshot(root) != backup["state"] or _payload_state(root) != provider["restore_state"]:
                _fail("launcher-dependency-conflict", "the restored launcher Skill changed before reactivation")
            _check_recovery_cutover(provider, provider["restore_state"])
        if not launcher_availability_matches(launcher, presence):
            _fail("launcher-dependency-conflict", "the registration's original launcher availability changed")


def _require_recovery_reactivation(recovery_plan: Mapping[str, Any], step: Mapping[str, Any]) -> None:
    _check_recovery_binding(recovery_plan)
    payload = recovery_plan["payload"]
    resource = next(row for row in payload["upgrade_plan"]["payload"]["resources"] if row["id"] == step["resource_id"])
    _require_recovery_launchers(resource, step, payload["steps"])


def _execute_step(
    step: Mapping[str, Any], expected: Mapping[str, Any], *, vault: Path | None = None,
    expected_live: os.stat_result | None = None,
    before_publish: Callable[[], None] | None = None,
    on_commit: Callable[[os.stat_result | str | None], None] | None = None,
) -> None:
    target = Path(step["target"])
    scope = target.parent
    if snapshot(target) != expected:
        _fail("state-conflict", "a recovery target changed immediately before its write")
    if expected_live is not None:
        _require_same_observation(expected_live, _lstat(_canonical(target)))
    if step.get("kind") in {"mcp", "shell"}:
        _fail(
            "unsupported-in-rc.3",
            "a sealed plan still contains Graft operations; regenerate the plan",
        )
    permissions = _recovery_permission_binding(step)
    windows = _windows_recovery_binding(step)
    if permissions and (
        expected != step["expected_mechanical"]
        or not _retirement_permissions_match(target, expected, permissions, after=True)
    ):
        _fail("state-conflict", "retirement bytes or permissions changed before recovery")
    identity = step.get("expected_file_identity")
    observed = None
    if step.get("kind") == "retirement" or "mode_before" in step or "mode_after" in step:
        if "mode_before" not in step or "mode_after" not in step:
            _fail("state-conflict", "retirement recovery lacks a proven after-state mode")
        if expected["type"] == "file" and step.get("kind") == "retirement":
            observed = _require_retirement_identity(target, identity, step["mode_after"], step.get(_POSIX_OWNER_AFTER))
        elif _posix_mode(target) != step["mode_after"]:
            _fail("state-conflict", "retirement target mode changed before recovery")
    if step["action"] == "remove":
        if windows:
            _fail("invalid-document", "Windows retirement recovery requires an original file")
        withdrawn = partial(on_commit, None) if on_commit is not None else None
        if expected["type"] == "directory":
            withdraw_directory_reference(
                target, expected, scope=scope, retired_path=_recovery_retired_path(step), on_commit=withdrawn,
                expected_live=expected_live,
            )
            return
        remove_reference(target, expected, scope=scope, on_commit=withdrawn, expected_live=expected_live)
        return
    backup_ref = step["backup_ref"]
    if backup_ref is None:
        _fail(
            "preservation-failed",
            "a restore step has no original backup",
            exit_code=3,
        )
    if snapshot(Path(backup_ref["path"])) != backup_ref["state"]:
        _fail(
            "preservation-failed",
            "an original backup no longer matches its recorded state",
            exit_code=3,
        )
    if windows:
        if vault is None or step["restore_state"]["type"] != "file" or backup_ref["state"] != step["restore_state"]:
            _fail("preservation-failed", "Windows recovery lacks a bound private original", exit_code=3)
        original = read_file(Path(backup_ref["path"]), backup_ref["state"])
        raw = _read_upgrade_acl(backup_ref, vault, windows[_WINDOWS_ACL])
        write_file(
            target, original, expected, scope=scope, windows_permissions=raw,
            expected_windows_digest=windows[_WINDOWS_ACL_AFTER], windows_mode=int(windows["mode_before"], 8),
            expected_windows_identity=identity,
            expected_windows_mode=None if observed is None else int(step["mode_after"], 8),
            before_publish=before_publish, on_commit=on_commit,
        )
    elif step.get("kind") == "retirement":
        original_path = Path(backup_ref["path"])
        original = read_file(original_path, backup_ref["state"])
        _require_retirement_original_metadata(original_path, backup_ref["state"], permissions)
        if _posix_mode(original_path) != step["mode_before"]:
            _fail("preservation-failed", "original retirement mode changed before recovery", exit_code=3)
        write_file(
            target, original, expected, scope=scope, expected_posix_identity=observed,
            posix_mode=int(step["mode_before"], 8), posix_owner=tuple(step[_POSIX_OWNER]),
            **_retirement_posix_options(permissions),
            before_publish=before_publish, on_commit=on_commit,
        )
    elif step["restore_state"]["type"] == "file":
        install_reference(backup_ref, target, expected, scope=scope, on_commit=on_commit, expected_live=expected_live)
    elif expected["type"] == "directory":
        restore_directory_reference(
            backup_ref, target, expected, scope=scope, retired_path=_recovery_retired_path(step),
            on_commit=on_commit, expected_live=expected_live,
        )
    else:
        if expected["type"] != "absent":
            remove_reference(target, expected, scope=scope, expected_live=expected_live)
        install_reference(backup_ref, target, dict(_ABSENT), scope=scope, on_commit=on_commit)


# ---------------------------------------------------------------------------
# Internal isolated executor dispatch (private argv; never a public CLI)
# ---------------------------------------------------------------------------


def _internal_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sbtd_upgrade",
        description="private isolated upgrade executor; not a public interface",
    )
    phase = parser.add_mutually_exclusive_group(required=True)
    phase.add_argument("--internal-apply", action="store_true")
    phase.add_argument("--internal-apply-recovery", action="store_true")
    parser.add_argument("--plan-id")
    parser.add_argument("--recovery-id")
    parser.add_argument("--plan-file", required=True)
    parser.add_argument("--receipt-file")
    args = parser.parse_args(argv)
    try:
        plan = _load_document_file(Path(args.plan_file))
        receipt = (
            _load_document_file(Path(args.receipt_file))
            if args.receipt_file
            else None
        )
        if args.internal_apply:
            plan_id, plan_payload = _validate_plan(plan)
            _require_confirmation(args.plan_id, plan_id)
            package_root = Path(plan_payload["baseline"]["source"]["path"])
            staged = _trusted_package_root()
            vault = require_private_directory(Path(plan_payload["backup_root"]))
            if staged.parent != vault / "self" or _payload_state(staged) != plan_payload["baseline"]["source"]["state"]:
                _fail("source-untrusted", "the internal executor is not a validated vault stage")
            _claim_upgrade_lock(vault, plan_id)
            document = _apply_upgrade_local(
                plan,
                confirmed=args.plan_id,
                receipt=receipt,
                package_root=package_root,
                executor_isolated=True,
            )
        else:
            recovery_id, recovery_payload = _validate_recovery_plan(plan)
            _require_confirmation(args.recovery_id, recovery_id)
            vault = require_private_directory(Path(recovery_payload["backup_root"]))
            if _trusted_package_root().parent != vault / "self":
                _fail("source-untrusted", "the internal executor is not a validated vault stage")
            _claim_upgrade_lock(vault, recovery_payload["plan_id"])
            document = _apply_recovery_local(
                plan,
                confirmed=args.recovery_id,
                receipt=receipt,
                package_root=None,
                executor_isolated=True,
            )
    except ContractError as error:
        exit_code = error.exit_code if error.exit_code in (2, 3) else 2
        surface: dict[str, Any] = {
            "code": error.code,
            "message": error.message,
            "exit_code": exit_code,
        }
        if isinstance(error.details, Mapping):
            surface["details"] = dict(error.details)
        _emit_internal({"error": surface})
        return exit_code
    _emit_internal(document)
    return 0


def _emit_internal(document: Mapping[str, Any]) -> None:
    payload = json.dumps(document, ensure_ascii=False, allow_nan=False) + "\n"
    sys.stdout.buffer.write(payload.encode("utf-8"))
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    raise SystemExit(_internal_main())
