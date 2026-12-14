"""Cleanup-time trust continuation from one native Onboard self-upgrade hop.

Internal adapter for the legacy migration cleanup path. When an explicitly
approved native Onboard upgrade replaced exactly the canonical installed
Onboard package, its sealed plan and complete receipt prove which package
ran before the hop. ``validate_cleanup_upgrade`` re-proves that hop against
live filesystem state and returns an immutable :class:`CleanupUpgradeContext`
pinning every evidence reference, so the caller can bind cleanup receipts to
the upgrade provenance and re-check the same pins immediately before its
first mutation and again before receipt publication.

Trust model, matching the upgrade engine:

- The private backup vault is operator-controlled trusted history, not an
  unforgeable journal. Every document is digest-bound (``plan_id`` and
  ``receipt_id`` are SHA-256 over the canonical payload), the vault must
  still prove private, and every recorded state is re-measured live.
- This module never imports, executes or shells out to the historical
  package. The previous package is only hashed (semantic payload digest and
  mechanical snapshot); no public key, interpreter or dependency trust is
  derived here — the consumer owns the historical pairing/observer checks
  and the frozen runtime fingerprint inputs.
- There is no trust-key or bypass input: the only authority accepted is one
  complete, direct, native replacement of the canonical package, evidenced
  end to end.

A hop qualifies only when all of the following hold; anything else fails
closed with ``ContractError``:

1. The plan and receipt are strict native documents whose digest-bound
   identities validate; the receipt belongs to the plan, names the same
   package baseline, is complete and records no failure, and covers exactly
   the sealed resources.
2. Both documents are the canonical immutable vault files
   (``upgrade-plan-<plan_id>.json`` / ``upgrade-receipt-<receipt_id>.json``)
   inside the still-private sealed backup root. Each is pinned to the exact
   bytes that were parsed (one nofollow read, hashed and strict-parsed),
   and the same pins are rechecked before the context is returned — a
   mutation during validation fails instead of binding unparsed bytes.
3. The plan seals exactly one writable resource: a ``replace`` of the
   canonical ``skill:sbtd-workflow-onboard`` package; every other sealed
   resource is keep/preserve and its receipt row proves it stayed inert
   (``kept`` for keep, ``preserved`` for preserve, never mutated).
4. The sealed replacement target is literally the supplied current package
   path (canonical, no link components), disjoint from the vault.
5. The installed package still matches the successful outcome: its live
   semantic payload state equals the receipt ``after``, the sealed
   ``desired`` state and the sealed baseline source state — the source
   baseline is the same trusted package that is now installed.
6. The original package survives intact: the receipt's ``backup_ref`` is
   the batch's native vault copy, its recorded mechanical state matches the
   receipt ``mechanical_before``, and the backup still matches both that
   mechanical state and the semantic ``before`` state.
7. The batch ran through the staged, digest-bound isolated executor whose
   recorded package state equals the sealed baseline source state.

``revalidate_cleanup_upgrade`` (also ``context.revalidate()``)
re-measures every pinned reference: vault privacy, both document files
byte-identical, the current package payload state, and the backup's
mechanical and payload states. Any drift raises; it never weakens.
"""
from __future__ import annotations

import ctypes
import hashlib
import os
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from onboard_contracts import ContractError, canonical_json_bytes
from sbtd_migration_files import (
    RetainedObjectError,
    _canonical,
    _entry_at,
    _open_darwin_observation_parent,
    _open_private_darwin_directory,
    _preflight_posix_tree_permissions,
    _read_private_windows_file,
    _release_removal_holder,
    _replay_posix_tree_permissions,
    _require_absent_cleanup_destination,
    _require_plain_posix_permissions,
    _require_same_observation,
    _restore_posix_directory,
    _save_private_windows_file,
    _snapshot_posix_tree_permissions,
    _snapshot_private_darwin_backup,
    _target_in_scope,
    backup_reference,
    read_file,
    require_custody_outside_checkout,
    require_private_directory,
    save_document,
    snapshot,
    write_file,
)
from sbtd_upgrade import (
    _COMPLETED_TOKENS,
    _WRITABLE,
    _check_decisions,
    _payload_state,
    _strict_loads,
    _validate_plan,
    _validate_upgrade_receipt,
    _verify_self_stage,
)
from sbtd_upgrade_paths import path_contains, paths_overlap

__all__ = [
    "PROVENANCE_SCHEMA",
    "CleanupUpgradeContext",
    "revalidate_cleanup_upgrade",
    "validate_cleanup_upgrade",
]

INSTALLER_WRITE_CONTRACT = 3

PROVENANCE_SCHEMA = "cleanup-upgrade-provenance"

_ONBOARD_ID = "skill:sbtd-workflow-onboard"
_INERT_DECISIONS = ("keep", "preserve")
_ROW_BINDING_KEYS = ("kind", "target", "decision", "before", "desired")


def _fail(code: str, message: str, *, exit_code: int = 2) -> NoReturn:
    raise ContractError(code, message, exit_code=exit_code)


@dataclass(frozen=True)
class CleanupUpgradeContext:
    """Immutable pinned proof of one native Onboard package replacement hop.

    ``provenance`` is a JSON-safe document the cleanup receipt can cite
    verbatim. Its ``current_package`` state is the semantic payload digest
    (stable under interpreter cache churn, equal to the receipt ``after``);
    ``previous_package`` carries the mechanical vault-backup state (equal to
    the receipt ``backup_ref`` state) plus ``previous_payload_state``, the
    semantic digest equal to the receipt ``before``.
    """

    plan_id: str
    receipt_id: str
    baseline_id: str
    resource_id: str
    backup_root: Path
    current_package: Path
    previous_package: Path
    provenance: dict[str, Any]
    mechanical_after: Mapping[str, Any]

    def revalidate(self) -> "CleanupUpgradeContext":
        """Re-measure every pinned reference before mutations or publication."""
        return revalidate_cleanup_upgrade(self)


def _pinned_document(path: Path, what: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Strictly parsed document pinned to the exact bytes that were parsed.

    One nofollow read is hashed and parsed, so the pin and the document can
    never diverge; the pin is rechecked before the context is returned and
    again on revalidation, never resnapshot-accepted as new evidence.
    """
    canonical = _canonical(Path(path))
    state = snapshot(canonical)
    if state["type"] != "file":
        _fail("invalid-document", f"{what} is not a regular file")
    raw = read_file(canonical, state)
    document = _strict_loads(raw)
    if raw != canonical_json_bytes(document):
        _fail("invalid-json", f"{what} is not the canonical native document")
    return document, {"path": str(canonical), "state": state}


def _require_canonical_vault_document(
    vault: Path, pin: Mapping[str, Any], name: str, what: str
) -> None:
    """The supplied document must be the native digest-named vault file."""
    if pin["path"] != str(vault / name):
        _fail("upgrade-hop-binding", f"{what} is not the canonical vault document")


def _require_unchanged(pin: Mapping[str, Any]) -> None:
    """Recheck a pinned document ref; never accept a fresh state in its place."""
    if snapshot(Path(pin["path"])) != pin["state"]:
        _fail("evidence-mismatch", "the upgrade evidence changed during validation")


def _check_executor(receipt_payload: Mapping[str, Any], source_state: Mapping[str, Any]) -> None:
    executor = receipt_payload.get("executor")
    if not isinstance(executor, Mapping):
        _fail("invalid-document", "the upgrade receipt executor is malformed")
    if executor.get("isolated") is not True:
        _fail(
            "upgrade-hop-binding",
            "the upgrade batch was not executed by the isolated staged executor",
        )
    if executor.get("package_state") != dict(source_state):
        _fail(
            "upgrade-hop-binding",
            "the upgrade executor package differs from the sealed baseline source",
        )


def _select_replacement(resources: list[dict[str, Any]]) -> dict[str, Any]:
    """Exactly one writable resource: the canonical Onboard package replace."""
    writable = [resource for resource in resources if resource["decision"] in _WRITABLE]
    if len(writable) != 1:
        _fail(
            "upgrade-hop-scope",
            "the upgrade batch must replace exactly the canonical Onboard package",
        )
    replacement = writable[0]
    if replacement["kind"] != "skill" or replacement["decision"] != "replace":
        _fail(
            "upgrade-hop-scope",
            "the upgrade batch write is not a package replacement",
        )
    if replacement["id"] != f"{_ONBOARD_ID}@{replacement['target']}":
        _fail(
            "upgrade-hop-scope",
            "the replaced resource is not the canonical Onboard package",
        )
    if (
        replacement["before"]["type"] != "directory"
        or replacement["desired"]["type"] != "directory"
    ):
        _fail(
            "upgrade-hop-scope",
            "the replaced package states must describe complete directories",
        )
    for resource in resources:
        if resource["decision"] in _WRITABLE:
            continue
        if resource["decision"] not in _INERT_DECISIONS:
            _fail(
                "upgrade-hop-scope",
                "the upgrade batch seals a non-conforming resource decision",
            )
    return replacement


def _check_rows(
    replacement: Mapping[str, Any],
    resources: list[dict[str, Any]],
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """The receipt must cover exactly the sealed set and mutate only the hop."""
    plan_by_id = {resource["id"]: resource for resource in resources}
    row_by_id = {row["id"]: row for row in rows}
    if set(row_by_id) != set(plan_by_id):
        _fail(
            "upgrade-hop-incomplete",
            "the upgrade receipt does not cover exactly the sealed resources",
        )
    row = row_by_id[replacement["id"]]
    if row["result"] not in _COMPLETED_TOKENS or row["mutated"] is not True:
        _fail(
            "upgrade-hop-incomplete",
            "the package replacement did not complete in this receipt",
        )
    for key in _ROW_BINDING_KEYS:
        if row[key] != replacement[key]:
            _fail(
                "upgrade-hop-binding",
                "the replacement receipt row contradicts the sealed plan",
            )
    if row["after"] != replacement["desired"]:
        _fail(
            "upgrade-hop-binding",
            "the replacement outcome differs from the sealed desired state",
        )
    if row["backup_ref"] is None:
        _fail(
            "upgrade-hop-incomplete",
            "the package replacement preserved no original backup",
        )
    if row["mechanical_after"] is None:
        _fail(
            "upgrade-hop-incomplete",
            "the package replacement recorded no measured after state",
        )
    for other in rows:
        if other["id"] == row["id"]:
            continue
        sealed = plan_by_id[other["id"]]
        for key in _ROW_BINDING_KEYS:
            if other[key] != sealed[key]:
                _fail(
                    "upgrade-hop-binding",
                    "a receipt row contradicts the sealed plan",
                )
        expected_inert = "kept" if sealed["decision"] == "keep" else "preserved"
        if (
            other["result"] != expected_inert
            or other["mutated"] is not False
            or other["backup_ref"] is not None
            or other["after"] != other["before"]
        ):
            _fail(
                "upgrade-hop-scope",
                "the upgrade batch mutated an unrelated resource",
            )
    return row


def validate_cleanup_upgrade(
    plan_path: Path,
    receipt_path: Path,
    *,
    current_package: Path,
) -> CleanupUpgradeContext:
    """Prove one complete direct-hop native upgrade of the current package.

    ``plan_path`` and ``receipt_path`` must be the canonical immutable
    documents inside the sealed private backup root; ``current_package`` is
    the installed canonical Onboard package now running. On success returns
    an immutable context whose ``previous_package`` is the intact original
    backup of the replaced package. Raises ``ContractError`` on any
    incomplete, wrong, unsafe or drifted evidence.
    """
    plan_document, plan_pin = _pinned_document(plan_path, "the upgrade plan")
    plan_id, plan_payload = _validate_plan(plan_document)
    if plan_payload["status"] != "planned":
        _fail(
            "upgrade-hop-incomplete",
            "the sealed upgrade plan is not an executable planned batch",
        )
    _check_decisions(plan_payload)

    receipt_document, receipt_pin = _pinned_document(
        receipt_path, "the upgrade receipt"
    )
    receipt_id, receipt_payload = _validate_upgrade_receipt(receipt_document)
    if receipt_payload["plan_id"] != plan_id:
        _fail(
            "upgrade-hop-binding",
            "the upgrade receipt belongs to a different plan",
        )
    if receipt_payload.get("baseline_id") != plan_payload["baseline"]["baseline_id"]:
        _fail(
            "upgrade-hop-binding",
            "the upgrade receipt names a different package baseline",
        )
    if receipt_payload["status"] != "complete":
        _fail(
            "upgrade-hop-incomplete",
            "the upgrade receipt is not a complete batch",
        )
    if receipt_payload["failure"] is not None:
        _fail(
            "upgrade-hop-incomplete",
            "the upgrade receipt records a batch failure",
        )
    if receipt_payload["backup_root"] != plan_payload["backup_root"]:
        _fail(
            "upgrade-hop-binding",
            "the upgrade receipt names a different private backup root",
        )
    _check_executor(receipt_payload, plan_payload["baseline"]["source"]["state"])

    vault = require_private_directory(Path(plan_payload["backup_root"]))
    _require_canonical_vault_document(
        vault, plan_pin, f"upgrade-plan-{plan_id}.json", "the upgrade plan"
    )
    _require_canonical_vault_document(
        vault, receipt_pin, f"upgrade-receipt-{receipt_id}.json", "the upgrade receipt"
    )

    replacement = _select_replacement(plan_payload["resources"])
    row = _check_rows(replacement, plan_payload["resources"], receipt_payload["resources"])

    current = _canonical(Path(current_package))
    if str(current) != replacement["target"]:
        _fail(
            "upgrade-hop-binding",
            "the current package is not the sealed replacement target",
        )
    if paths_overlap(current, vault):
        _fail(
            "backup-root-overlap",
            "the current package overlaps the private backup root",
        )

    source_state = plan_payload["baseline"]["source"]["state"]
    desired = replacement["desired"]
    if desired != source_state:
        from sbtd_upgrade_inventory import payload_directory_state

        # The immutable executor retains the physical source. Re-derive the
        # publication goal from that source instead of trusting a new receipt field.
        staged = vault / "self" / f"package-{source_state['checksum']}"
        _verify_self_stage(staged, source_state)
        if replacement["source"] != plan_payload["baseline"]["source"] or (
            payload_directory_state(staged, layout="package") != desired
        ):
            _fail("upgrade-hop-binding", "the sealed package source differs from the replacement goal")
    backup_ref = row["backup_ref"]
    previous = _canonical(Path(backup_ref["path"]))
    expected_backup = (
        vault
        / "originals"
        / plan_id[:16]
        / hashlib.sha256(replacement["id"].encode("utf-8")).hexdigest()[:32]
    )
    if previous == vault or not path_contains(previous, vault):
        _fail(
            "upgrade-hop-binding",
            "the original backup is not contained in the private vault",
        )
    if previous != expected_backup:
        _fail(
            "upgrade-hop-binding",
            "the original backup is not the batch's native vault copy",
        )
    if paths_overlap(previous, current):
        _fail(
            "upgrade-hop-binding",
            "the original backup overlaps the current package",
        )
    if row["mechanical_before"] != backup_ref["state"]:
        _fail(
            "upgrade-hop-binding",
            "the original backup does not match the recorded pre-write state",
        )

    current_state = _payload_state(current)
    if current_state != desired or current_state != row["after"]:
        _fail(
            "upgrade-hop-drift",
            "the installed package no longer matches the upgrade outcome",
        )
    previous_mechanical = snapshot(previous)
    if previous_mechanical != backup_ref["state"]:
        _fail(
            "preservation-failed",
            "the original package backup changed since the upgrade",
            exit_code=3,
        )
    previous_payload = _payload_state(previous)
    if previous_payload != row["before"]:
        _fail(
            "preservation-failed",
            "the original package backup payload differs from the replaced state",
            exit_code=3,
        )

    # Last gate: the parsed evidence bytes must still be the pinned bytes.
    _require_unchanged(plan_pin)
    _require_unchanged(receipt_pin)

    provenance = {
        "schema": PROVENANCE_SCHEMA,
        "schema_version": 1,
        "plan_id": plan_id,
        "receipt_id": receipt_id,
        "baseline_id": plan_payload["baseline"]["baseline_id"],
        "resource_id": replacement["id"],
        "backup_root": str(vault),
        "plan_ref": plan_pin,
        "receipt_ref": receipt_pin,
        "current_package": {"path": str(current), "state": current_state},
        "previous_package": {"path": str(previous), "state": previous_mechanical},
        "previous_payload_state": previous_payload,
    }
    return CleanupUpgradeContext(
        plan_id=plan_id,
        receipt_id=receipt_id,
        baseline_id=plan_payload["baseline"]["baseline_id"],
        resource_id=replacement["id"],
        backup_root=vault,
        current_package=current,
        previous_package=previous,
        provenance=provenance,
        mechanical_after=row["mechanical_after"],
    )


def revalidate_cleanup_upgrade(context: CleanupUpgradeContext) -> CleanupUpgradeContext:
    """Re-measure every pinned reference; raise on any drift, never weaken.

    Intended for immediately before the cleanup's first mutation and again
    before receipt publication, so late drift of the vault documents, the
    installed package or the original backup still fails closed.
    """
    if not isinstance(context, CleanupUpgradeContext):
        _fail("invalid-argument", "revalidation requires a cleanup upgrade context")
    provenance = context.provenance
    vault = require_private_directory(Path(provenance["backup_root"]))
    for key in ("plan_ref", "receipt_ref"):
        reference = provenance[key]
        path = _canonical(Path(reference["path"]))
        if snapshot(path) != reference["state"]:
            _fail(
                "evidence-mismatch",
                "the upgrade evidence changed since validation",
            )
    current = _canonical(Path(provenance["current_package"]["path"]))
    if current != context.current_package:
        _fail(
            "upgrade-hop-binding",
            "the context current package is inconsistent with its provenance",
        )
    if _payload_state(current) != provenance["current_package"]["state"]:
        _fail(
            "upgrade-hop-drift",
            "the installed package drifted since validation",
        )
    previous = _canonical(Path(provenance["previous_package"]["path"]))
    if (
        previous != context.previous_package
        or previous == vault
        or not path_contains(previous, vault)
        or paths_overlap(previous, current)
        or paths_overlap(current, vault)
    ):
        _fail(
            "upgrade-hop-binding",
            "the context package paths are inconsistent with their provenance",
        )
    if snapshot(previous) != provenance["previous_package"]["state"]:
        _fail(
            "preservation-failed",
            "the original package backup changed since validation",
            exit_code=3,
        )
    if _payload_state(previous) != provenance["previous_payload_state"]:
        _fail(
            "preservation-failed",
            "the original package backup payload changed since validation",
            exit_code=3,
        )
    return CleanupUpgradeContext(
        plan_id=context.plan_id,
        receipt_id=context.receipt_id,
        baseline_id=context.baseline_id,
        resource_id=context.resource_id,
        backup_root=vault,
        current_package=current,
        previous_package=previous,
        provenance=context.provenance,
        mechanical_after=context.mechanical_after,
    )


@contextmanager
def cleanup_transition_gate(vault: Path, manifest_id: str) -> Iterator[None]:
    """Serialize v2 progress and recovery in the same private manifest scope."""
    from sbtd_cleanup_legacy import _cleanup_execution_lock

    key = hashlib.sha256(f"migration-cleanup-transition:{manifest_id}".encode()).hexdigest()
    vault = require_private_directory(vault, darwin_acl=True)
    with _cleanup_execution_lock(vault, key):
        yield


def cleanup_transition_state(vault: Path, manifest_id: str) -> tuple[Path, dict[str, Any], dict[str, Any] | None]:
    journal = require_private_directory(vault, darwin_acl=True) / f"cleanup-transition-{manifest_id}.json"
    if os.name == "nt":
        raw = _read_private_windows_file(journal)
        if raw is None:
            return journal, {"type": "absent", "checksum": None}, None
        state = {"type": "file", "checksum": hashlib.sha256(raw).hexdigest()}
    else:
        state = snapshot(journal)
        if state["type"] == "absent":
            return journal, state, None
        raw = read_file(journal, state)
    if os.name == "nt" or sys.platform == "darwin":
        require_private_directory(vault, darwin_acl=True)
    data = _strict_loads(raw)
    fields = {
        "pending": {"transition_id"},
        "ready": {"cleanup_hash"},
        "recovery-pending": {"cleanup_hash", "plan_id"},
        "recovery": {"cleanup_hash", "plan_id", "recovery_hash"},
    }
    status = data.get("status") if isinstance(data, dict) else None
    # The receipt digest is armed before saving it, after any native
    # publication witnesses have bound the original pending state.
    if status in ("pending", "recovery-pending") and "receipt_hash" in data:
        fields[status].add("receipt_hash")
    if not isinstance(status, str) or status not in fields or (
        data.get("manifest_id") != manifest_id
        or set(data) != {"manifest_id", "status", *fields[status]}
        or any(
            not isinstance(value := data[key], str) or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)
            for key in fields[status]
        )
    ):
        _fail("binding-violation", "the cleanup transition journal is not bound to its manifest")
    return journal, state, data


def matches_pending_transition_receipt(
    saved: Mapping[str, Any] | None, raw: bytes | None, **pending: str,
) -> bool:
    """Accept only the bytes pinned before this pending receipt was published."""
    if saved is None or "receipt_hash" not in saved:
        return False
    return raw is not None and saved == {**pending, "receipt_hash": hashlib.sha256(raw).hexdigest()}


def set_cleanup_transition_state(
    journal: Path, state: Mapping[str, Any], manifest_id: str, **data: Any,
) -> dict[str, Any]:
    raw = canonical_json_bytes({"manifest_id": manifest_id, **data})
    if os.name == "nt":
        return _save_private_windows_file(journal, raw, expected=state)["state"]

    def check_vault() -> None:
        require_private_directory(journal.parent, darwin_acl=True)

    guard = check_vault if sys.platform == "darwin" else None
    if guard is not None:
        guard()
    write_file(journal, raw, state, scope=journal.parent, before_publish=guard)
    return {"type": "file", "checksum": hashlib.sha256(raw).hexdigest()}


def cleanup_transition_originals(
    cleanup: Mapping[str, Any],
) -> dict[Path, tuple[Mapping[str, Any] | None, Mapping[str, Any] | None]]:
    """Exact originals from the checkpoint-bound V2 attempt, never the apply vault."""
    from onboard_contracts import _collect_stage_results, _unresolved_cleanup_result

    payload = cleanup["payload"]
    effects = {row["resource_id"]: row for row in payload["cleanup_transition"]["payload"]["effects"]}
    originals = {}
    for row in _collect_stage_results(payload).values():
        if _unresolved_cleanup_result(row) or row["status"] == "succeeded" and row["before"] != row["after"]:
            effect = effects[row["resource_id"]]
            originals[Path(effect["target"])] = row["backup_ref"], effect["permissions_before"]
    return originals


def observe_cleanup_tree(
    target: Path, state: Mapping[str, Any], *, for_withdrawal: bool = False, for_vendor: bool = False,
) -> dict[str, Any]:
    if os.name == "nt":
        from sbtd_windows_cleanup_tree import observe_tree

        current, permissions = observe_tree(target, for_withdrawal=for_withdrawal, for_vendor=for_vendor)
        proof = {"kind": "windows-dacl", "entries": permissions}
    else:
        identities: dict[str, str] = {}
        current, permissions, provenance = _snapshot_posix_tree_permissions(
            target, for_withdrawal=for_withdrawal, member_identities=identities,
        )
        proof = {"kind": "posix-mode-owner", "entries": permissions, "provenance": provenance, "identities": identities}
    if current != state:
        _fail("state-conflict", "cleanup bytes changed during permission observation")
    return proof


def check_cleanup_tree(
    target: Path, state: Mapping[str, Any], proof: Mapping[str, Any], *, for_withdrawal: bool = False, for_vendor: bool = False,
) -> None:
    if observe_cleanup_tree(target, state, for_withdrawal=for_withdrawal, for_vendor=for_vendor) != proof:
        _fail("state-conflict", "cleanup directory identity, owner, mode or native metadata changed after preview")


@contextmanager
def _private_posix_original_path(
    path: Path, private_root: Path,
) -> Iterator[tuple[Path, Callable[[], None] | None]]:
    root = require_private_directory(private_root, darwin_acl=True)
    path = _target_in_scope(path, root)
    if sys.platform == "darwin":
        with _open_private_darwin_directory(path.parent, root) as (fd, recheck):
            _require_plain_posix_permissions(fd, os.fstat(fd))
            yield path, recheck
        return
    parent = require_private_directory(path.parent)
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        _require_plain_posix_permissions(fd, info)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077 or not os.path.samestat(info, parent.lstat()):
            _fail("privacy-unproven", "the pre-cleanup original's private directory changed")
    finally:
        os.close(fd)
    yield path, None


def _check_posix_cleanup_original(
    backup_ref: Mapping[str, Any], proof: Mapping[str, Any], *, private_root: Path,
    identities: dict[str, str] | None = None,
) -> None:
    with _private_posix_original_path(Path(backup_ref["path"]), private_root) as (path, recheck):
        observed = _snapshot_posix_tree_permissions(path, member_identities=identities)
        if observed != (backup_ref["state"], proof["entries"], proof["provenance"]):
            _fail("preservation-failed", "the private pre-cleanup original bytes or permissions changed", exit_code=3)
        if recheck is not None:
            recheck()


def check_cleanup_original(
    backup_ref: Mapping[str, Any], proof: Mapping[str, Any], *, private_root: Path,
) -> None:
    if os.name == "nt" and proof["kind"] == "windows-dacl":
        from sbtd_windows_cleanup_tree import check_original

        check_original(backup_ref, proof["entries"], private_root=private_root)
    elif os.name == "posix" and proof["kind"] == "posix-mode-owner":
        # Original live identities bind withdrawal, not a private copy or restore.
        _check_posix_cleanup_original(backup_ref, proof, private_root=private_root)
    else:
        _fail("tree-permissions-unproven", "the pre-cleanup permission evidence is not native to this platform")


def create_cleanup_original(
    target: Path, destination: Path, state: Mapping[str, Any], proof: Mapping[str, Any], *, private_root: Path,
) -> dict[str, Any]:
    check_cleanup_tree(target, state, proof)
    if os.name == "nt":
        from sbtd_windows_cleanup_tree import create_original

        original = create_original(target, destination, state, proof["entries"], private_root=private_root)
    else:
        with _private_posix_original_path(destination, private_root) as (destination, recheck):
            _preflight_posix_tree_permissions(target, proof["entries"], provenance=proof["provenance"])
            original = backup_reference(
                {"path": str(target), "state": state}, destination, private_root=private_root, require_absent=True,
                darwin_acl=sys.platform == "darwin",
            )
            _replay_posix_tree_permissions(destination, proof["entries"], before_mode=recheck)
    check_cleanup_original(original, proof, private_root=private_root)
    check_cleanup_tree(target, state, proof)
    return original


@contextmanager
def _cleanup_custody(
    target: Path, backup_ref: Mapping[str, Any], private_root: Path,
) -> Iterator[tuple[Path, Path, Callable[[], None]]]:
    """Give the exact attempt one private custody name and a durable locator."""
    original = _target_in_scope(Path(backup_ref["path"]), private_root)
    if paths_overlap(target, original):
        _fail("scope-conflict", "cleanup custody overlaps the live tree")
    locator = original.with_name(original.name + "-custody.json")
    _require_absent_cleanup_destination(locator)
    holder_info = None
    if target.stat().st_dev == original.parent.stat().st_dev:
        held, custody_root = original.with_name(original.name + "-held"), private_root
    else:
        # Rename is only safe on the live filesystem. Never allocate another
        # holding name for the same attempt or adopt a preexisting directory.
        require_custody_outside_checkout(target.parent)
        key = hashlib.sha256(canonical_json_bytes([str(target), backup_ref])).hexdigest()
        custody_root = target.parent / f".sbtd-cleanup-held-{key}"
        held = custody_root / "original"
        if os.name == "nt":
            from sbtd_windows_cleanup_tree import create_private_custody_parent

            holder_info = create_private_custody_parent(custody_root)
        else:
            os.mkdir(custody_root, 0o700)
            holder_info = custody_root.lstat()
    try:
        _require_absent_cleanup_destination(held)
        require_private_directory(held.parent, darwin_acl=True)
        ref = save_document(
            locator, {"target": str(target), "original": backup_ref, "held": str(held), "status": "intended"},
            private_root=private_root, darwin_acl=True,
        )

        def recheck() -> None:
            if holder_info is not None:
                _require_same_observation(holder_info, custody_root.lstat(), identity_only=True)
                require_private_directory(custody_root, darwin_acl=True)
            if os.name == "nt":
                raw = _read_private_windows_file(locator)
                unchanged = raw is not None and hashlib.sha256(raw).hexdigest() == ref["state"]["checksum"]
            else:
                unchanged = _snapshot_private_darwin_backup(locator, private_root) == ref["state"]
            if not unchanged:
                _fail("state-conflict", "the private cleanup custody locator changed")
            if holder_info is not None:
                require_custody_outside_checkout(custody_root.parent)

        yield held, custody_root, recheck
    except (ContractError, OSError, RuntimeError) as error:
        if holder_info is not None and not isinstance(error, RetainedObjectError):
            try:
                _release_removal_holder(custody_root, holder_info)
            except RetainedObjectError as retained:
                raise retained from error
        raise


def _rename_darwin_cleanup(source_parent: int, source: str, custody_parent: int, held: str) -> None:
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameatx_np", None)
    if rename is None:
        _fail("tree-permissions-unproven", "exclusive Darwin cleanup withdrawal is unavailable")
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    if rename(source_parent, os.fsencode(source), custody_parent, os.fsencode(held), 0x4):  # RENAME_EXCL
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def remove_cleanup_tree(
    target: Path, state: Mapping[str, Any], proof: Mapping[str, Any], backup_ref: Mapping[str, Any], *,
    scope: Path, private_root: Path, before_withdrawal: Callable[[], None],
) -> None:
    """Withdraw a v2 live tree intact; only the canonical backup grants recovery."""
    if backup_ref["state"] != state:
        _fail("preservation-failed", "the cleanup original does not describe the confirmed pre-cleanup state", exit_code=3)
    target = _target_in_scope(target, scope)
    custody = _cleanup_custody(target, backup_ref, private_root)
    if os.name == "nt" and proof["kind"] == "windows-dacl":
        from sbtd_windows_cleanup_tree import remove_tree

        remove_tree(
            target, state, proof["entries"], backup_ref, private_root=private_root,
            custody=custody, before_withdrawal=before_withdrawal,
        )
        return
    if sys.platform != "darwin" or proof["kind"] != "posix-mode-owner":
        _fail("tree-permissions-unproven", "cleanup withdrawal requires a native preservable directory; preserve the directory")
    check_cleanup_tree(target, state, proof, for_withdrawal=True)
    original_ids: dict[str, str] = {}
    _check_posix_cleanup_original(backup_ref, proof, private_root=private_root, identities=original_ids)

    def check_original() -> None:
        ids: dict[str, str] = {}
        _check_posix_cleanup_original(backup_ref, proof, private_root=private_root, identities=ids)
        if ids != original_ids:
            _fail("state-conflict", "a bound pre-cleanup original changed identity")

    with (
        custody as (held, custody_root, recheck_custody),
        _open_darwin_observation_parent(target, None) as (parent, _),
        _open_private_darwin_directory(held.parent, custody_root) as (destination, recheck_destination),
    ):
        before_withdrawal()
        identity = _entry_at(parent, target.name)
        check_original()
        recheck_destination()
        check_cleanup_tree(target, state, proof, for_withdrawal=True)
        recheck_custody()
        _require_same_observation(os.fstat(parent), target.parent.lstat(), identity_only=True)
        _require_same_observation(identity, _entry_at(parent, target.name))
        _rename_darwin_cleanup(parent, target.name, destination, held.name)
        try:
            _require_same_observation(identity, _entry_at(destination, held.name), identity_only=True)
            check_cleanup_tree(held, state, proof)
            check_original()
            recheck_custody()
            recheck_destination()
            _require_same_observation(os.fstat(parent), target.parent.lstat(), identity_only=True)
            _require_absent_cleanup_destination(target)
        except (ContractError, OSError, RuntimeError) as error:
            raise RetainedObjectError(held) from error


def restore_cleanup_tree(
    backup_ref: Mapping[str, Any], target: Path, proof: Mapping[str, Any],
    *, scope: Path, private_root: Path, before_publish: Callable[[], None], on_commit: Callable[[str], None],
) -> None:
    """Restore a sealed, natively replayable tree for batch or standalone cleanup."""
    check_cleanup_original(backup_ref, proof, private_root=private_root)
    _require_absent_cleanup_destination(target)
    try:
        target = _target_in_scope(target, scope)
    except ContractError:
        _require_absent_cleanup_destination(target)
        raise
    if os.name == "nt":
        from sbtd_windows_cleanup_tree import restore_tree

        restore_tree(
            backup_ref, target, proof["entries"], private_root=private_root, before_publish=before_publish, on_commit=on_commit,
        )
    else:
        _restore_posix_directory(
            backup_ref, target, proof["entries"], before_publish=before_publish, on_commit=on_commit,
            provenance=proof["provenance"], darwin_private_root=private_root,
        )


def check_restored_cleanup_tree(
    target: Path, backup_ref: Mapping[str, Any], proof: Mapping[str, Any], *,
    private_root: Path, expected_identity: str,
) -> None:
    if os.name == "nt" and proof["kind"] == "windows-dacl":
        from sbtd_windows_cleanup_tree import check_restored

        check_restored(target, backup_ref, proof["entries"], private_root=private_root, expected_identity=expected_identity)
    elif _snapshot_posix_tree_permissions(target, expected_identity=expected_identity) != (
        backup_ref["state"], proof["entries"], proof["provenance"],
    ):
        _fail("state-conflict", "the previously restored cleanup directory bytes or permissions changed")
