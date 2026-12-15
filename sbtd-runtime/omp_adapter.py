"""OMP host adapter (R1.2b): session JSONL -> R1.0 observation events.

Reads an omp session JSONL file the caller explicitly passes. The adapter
never writes the session file and never scans HOME. Before reading a file whose
name carries a session id (<timestamp>Z_<uuid>.jsonl), the CLI probes
`omp session lease --json` and
refuses the read while a running omp owns that session; a failed probe fails
closed. `--no-lease-check` opts out explicitly. Observed record shapes come
from real omp 18.11.1 sessions; omp 18.18.8 was also smoke-tested on 2026-11-11
and omp 18.19.0 on 2026-11-12 (云主机实测), and the 18.19.0 shape was checked
against 16 real session files (2751 records) on 2026-11-13:

- {"type": "session", "id": ..., "timestamp": ...}         -> context
  (18.19.0 headers carry version 3 and no runtime key; only id is consumed,
  version is not validated)
- assistant message content item {"type": "toolCall", "id", "name",
  "arguments"}                                             -> invocation.started
  (name == "read" with arguments.path "skill://<name>"     -> skill.loaded)
  (18.19.0 toolCall items carry an extra "intent" key; sibling text blocks
  and thinking blocks with thinkingSignature are ignored, not counted)
- toolResult message {"toolCallId", "toolName", "isError"} -> invocation.finished
  (18.19.0 toolResult messages carry extra content/details/timestamp keys)

These record types are skipped and counted by design (18.19.0 shapes
confirmed on 2026-11-13; none carries a consumable execution fact):

- {"type": "title", "v": 1, ...} (no id): session title only.
- {"type": "model_change"} / {"type": "thinking_level_change"}: host
  configuration facts with no R1.0 event type; their runtime.version still
  feeds host_version.
- {"type": "custom"} (customType tool_execution_start / session_exit /
  date-cwd-reminder / system-prompt-digest): duplicates the toolCall record
  or carries prompt-internal reminders with no R1.0 event type.
- {"type": "custom_message"}: host display-layer message.
- role=user messages: metadata observation never collects prompt text.

Other record types and malformed tail lines are skipped and counted.
Arguments, outputs and message text are never copied into events
(observation.level=metadata). parser_version pins this mapping.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from host_adapter import (
    IngestReceipt,
    ParseOutcome,
    base_event,
    ingest_events,
    utc_now,
)

PARSER_VERSION = "omp-session-jsonl-1"
SOURCE_ID = "omp-session"
_HOST_KIND = "omp"
_SKILL_PREFIX = "skill://"
# contracts/event.schema.json: occurred_at must be RFC 3339 with timezone.
_OCCURRED_AT = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)
# contracts/event.schema.json: component_id maxLength.
_MAX_COMPONENT_ID = 128
# omp session files are named <timestamp>Z_<session-uuid>.jsonl.
_SESSION_FILE_ID = re.compile(
    r"_([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})\.jsonl$"
)
_LEASE_TIMEOUT_S = 10.0


class LeaseCheckError(RuntimeError):
    """The `omp session lease` probe failed, so no-writer is unproven."""


class HostVersionError(ValueError):
    """An explicit host version cannot be verified from the session."""


def normalize_host_version(value: str) -> str:
    """Accept a bare version or an OMP banner without interpreting suffixes."""
    version = value.strip().removeprefix("omp/")
    if version in ("", "unknown"):
        raise HostVersionError("invalid --host-version: expected a concrete OMP version")
    return version


def session_id_from_filename(name: str) -> str | None:
    """Extract the session uuid from an omp-style session file name."""
    match = _SESSION_FILE_ID.search(name)
    return match.group(1) if match else None


def query_held_session(
    session_id: str, *, omp_command: str = "omp", timeout: float = _LEASE_TIMEOUT_S
) -> bool:
    """True when a running omp owns (may write) the session; fail-closed.

    Any CLI/transport/output failure raises LeaseCheckError: a guard that
    cannot prove its negative must not silently pass.
    """
    try:
        completed = subprocess.run(
            [omp_command, "session", "lease", "--json", "--", session_id],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise LeaseCheckError(f"omp session lease failed: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()[:200]
        raise LeaseCheckError(
            f"omp session lease exited {completed.returncode}: {detail}"
        )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise LeaseCheckError(
            f"omp session lease returned non-JSON output: {exc}"
        ) from exc
    held = payload.get("held") if isinstance(payload, dict) else None
    unknown = payload.get("unknown") if isinstance(payload, dict) else None
    if not isinstance(held, list) or not all(isinstance(value, str) for value in held):
        raise LeaseCheckError("omp session lease output has an invalid held list")
    if not isinstance(unknown, list) or not all(isinstance(value, str) for value in unknown):
        raise LeaseCheckError("omp session lease output has an invalid unknown list")
    if session_id in unknown:
        raise LeaseCheckError("omp could not determine the target session's lease")
    return session_id in held


def check_session_lease(path: Path | str, *, omp_command: str = "omp") -> str | None:
    """Return the held session id for an omp-named session file, else None.

    Files whose names carry no session id are foreign (packed/copied) input;
    no lease question exists for them, so the guard does not apply.
    """
    session_id = session_id_from_filename(Path(path).name)
    if session_id is None:
        return None
    if query_held_session(session_id, omp_command=omp_command):
        return session_id
    return None


def _valid_instant(value: Any) -> str | None:
    """Keep only schema-valid instants; anything else becomes null."""
    if isinstance(value, str) and _OCCURRED_AT.match(value):
        return value
    return None


def _parse_instant_ms(value: str) -> int:
    parsed = datetime.fromisoformat(value)
    return int(parsed.timestamp() * 1000)


def _skill_name(path: str) -> str:
    return path[len(_SKILL_PREFIX) :].split("/", 1)[0]


def _host_version(record: dict[str, Any], fallback: str) -> str:
    runtime = record.get("runtime")
    if isinstance(runtime, dict) and isinstance(runtime.get("version"), str):
        return str(runtime["version"])
    return fallback


def parse_session_records(
    lines: Iterable[tuple[int, str]],
    *,
    installation_id: str,
    device_id: str,
    segment_id: str,
    host_version: str | None = None,
) -> ParseOutcome:
    """Translate records, verifying their version when explicitly requested."""
    expected = normalize_host_version(host_version) if host_version is not None else None
    events: list[dict[str, Any]] = []
    records_read = 0
    records_skipped = 0
    session_id: str | None = None
    current_version = "unknown"
    started: dict[str, tuple[str, str]] = {}  # toolCallId -> (timestamp, name)
    denied_calls: set[str] = set()
    recorded_at = utc_now()
    for offset, line in lines:
        text = line.strip()
        if not text:
            continue
        records_read += 1
        try:
            record = json.loads(text)
        except json.JSONDecodeError:
            records_skipped += 1
            continue
        if not isinstance(record, dict):
            records_skipped += 1
            continue
        if expected is not None:
            runtime = record.get("runtime")
            if isinstance(runtime, dict) and "version" in runtime:
                version = runtime["version"]
                version = version.strip() if isinstance(version, str) else ""
                if not version:
                    raise HostVersionError(f"invalid runtime.version at record {records_read}")
                if version != expected:
                    raise HostVersionError(
                        f"runtime.version at record {records_read} does not match --host-version"
                    )
                current_version = version
        record_type = record.get("type")
        if record_type == "session":
            if isinstance(record.get("id"), str):
                session_id = record["id"]
            continue
        if expected is None:
            current_version = _host_version(record, current_version)
        if record_type == "custom" and record.get("customType") == "tool_approval_resolved":
            decision = record.get("data")
            if isinstance(decision, dict):
                call_id = decision.get("toolCallId")
                start = started.get(call_id) if isinstance(call_id, str) else None
                if start is not None and start[1] == decision.get("toolName"):
                    if decision.get("approved") is False and decision.get("reason") == "denied by user":
                        denied_calls.add(call_id)
                    else:
                        denied_calls.discard(call_id)
        if record_type != "message" or not isinstance(record.get("message"), dict):
            records_skipped += 1
            continue
        message = record["message"]
        occurred_at = _valid_instant(record.get("timestamp"))
        host = {"host_kind": _HOST_KIND, "host_version": current_version}
        role = message.get("role")
        if role == "assistant":
            content = message.get("content")
            if not isinstance(content, list):
                records_skipped += 1
                continue
            for item in content:
                if not isinstance(item, dict) or item.get("type") != "toolCall":
                    continue
                call_id = item.get("id")
                name = item.get("name")
                if not isinstance(call_id, str) or not isinstance(name, str):
                    records_skipped += 1
                    continue
                component_id = f"tool:{name}"
                if len(component_id) > _MAX_COMPONENT_ID:
                    records_skipped += 1
                    continue
                arguments = item.get("arguments")
                skill_path = (
                    arguments.get("path") if isinstance(arguments, dict) else None
                )
                if (
                    name == "read"
                    and isinstance(skill_path, str)
                    and skill_path.startswith(_SKILL_PREFIX)
                    and _skill_name(skill_path)
                ):
                    skill_component_id = f"skill:{_skill_name(skill_path)}"
                    # A skill read is both a real `read` invocation (tracked
                    # below) and a skill load fact. skill.loaded only states
                    # the host read the skill resource, not that it passed.
                    if len(skill_component_id) <= _MAX_COMPONENT_ID:
                        events.append(
                            base_event(
                                event_type="skill.loaded",
                                occurred_at=occurred_at,
                                recorded_at=recorded_at,
                                installation_id=installation_id,
                                device_id=device_id,
                                source_id=SOURCE_ID,
                                source_event_id=f"{call_id}:skill-loaded",
                                parser_version=PARSER_VERSION,
                                segment_id=segment_id,
                                offset=offset,
                                observation_level="loaded",
                                session_id=session_id,
                                component={
                                    "component_id": skill_component_id,
                                    "kind": "skill",
                                },
                                host=host,
                            )
                        )
                started[call_id] = (occurred_at or "", name)
                denied_calls.discard(call_id)
                events.append(
                    base_event(
                        event_type="invocation.started",
                        occurred_at=occurred_at,
                        recorded_at=recorded_at,
                        installation_id=installation_id,
                        device_id=device_id,
                        source_id=SOURCE_ID,
                        source_event_id=call_id,
                        parser_version=PARSER_VERSION,
                        segment_id=segment_id,
                        offset=offset,
                        session_id=session_id,
                        component={
                            "component_id": component_id,
                            "kind": "tool",
                            "name": name,
                        },
                        host=host,
                        state={"previous": None, "current": "running"},
                        correlation={"invocation_id": call_id, "attempt_id": "1"},
                    )
                )
            continue
        if role == "toolResult":
            call_id = message.get("toolCallId")
            result_id = record.get("id")
            if not isinstance(call_id, str) or not isinstance(result_id, str):
                records_skipped += 1
                continue
            failed = message.get("isError") is True
            measurement = None
            start = started.get(call_id)
            result = "failed" if failed else "succeeded"
            if failed and call_id in denied_calls and start is not None and start[1] == message.get("toolName"):
                result = "declined"
            denied_calls.discard(call_id)
            if start is not None and start[0] and occurred_at:
                try:
                    duration = _parse_instant_ms(occurred_at) - (
                        _parse_instant_ms(start[0])
                    )
                except ValueError:
                    duration = None
                if duration is not None and duration >= 0:
                    measurement = {
                        "duration_ms": duration,
                        "duration_basis": "wall",
                    }
            events.append(
                base_event(
                    event_type="invocation.finished",
                    occurred_at=occurred_at,
                    recorded_at=recorded_at,
                    installation_id=installation_id,
                    device_id=device_id,
                    source_id=SOURCE_ID,
                    source_event_id=result_id,
                    parser_version=PARSER_VERSION,
                    segment_id=segment_id,
                    offset=offset,
                    session_id=session_id,
                    component={
                        "component_id": f"tool:{message.get('toolName') or call_id}",
                        "kind": "tool",
                        "name": str(message.get("toolName") or call_id),
                    },
                    host=host,
                    state={
                        # previous=running only when this session observed the
                        # start; an orphan result must not invent it.
                        "previous": "running" if start is not None else None,
                        "current": result,
                    },
                    measurement=measurement,
                    correlation={"invocation_id": call_id, "attempt_id": "1"},
                )
            )
            continue
        records_skipped += 1
    if expected is not None:
        if current_version == "unknown":
            raise HostVersionError("session has no runtime.version to verify --host-version")
        if any(event["host"]["host_version"] != expected for event in events):
            raise HostVersionError("session emitted events before runtime.version was known")
    return ParseOutcome(
        events=tuple(events),
        records_read=records_read,
        records_skipped=records_skipped,
        host_version=current_version,
    )


def parse_session_file(
    path: Path | str,
    *,
    installation_id: str,
    device_id: str,
    host_version: str | None = None,
) -> ParseOutcome:
    source = Path(path)
    raw = source.read_bytes()
    lines: list[tuple[int, str]] = []
    offset = 0
    for chunk in raw.split(b"\n"):
        offset += len(chunk) + 1
        try:
            text = chunk.decode("utf-8")
        except UnicodeDecodeError:
            lines.append((offset, ""))
            continue
        lines.append((offset, text))
    return parse_session_records(
        lines,
        installation_id=installation_id,
        device_id=device_id,
        segment_id=source.name,
        host_version=host_version,
    )


def ingest_session(
    store: Any,
    path: Path | str,
    *,
    installation_id: str,
    device_id: str,
    host_version: str | None = None,
) -> IngestReceipt:
    outcome = parse_session_file(
        path, installation_id=installation_id, device_id=device_id,
        host_version=host_version,
    )
    return ingest_events(
        store,
        outcome,
        source_id=SOURCE_ID,
        host_kind=_HOST_KIND,
        parser_version=PARSER_VERSION,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Ingest one omp session JSONL into the R1.2a event store."
    )
    parser.add_argument("session_file", help="path to the omp session JSONL")
    parser.add_argument("--runtime-home", required=True, help="SBTD_RUNTIME_HOME")
    parser.add_argument("--installation-id", required=True)
    parser.add_argument("--device-id", required=True)
    parser.add_argument("--host-version", help="verify the OMP version against the session")
    parser.add_argument(
        "--confirmed",
        action="store_true",
        help="confirm opening the store for writing (creates audit.db)",
    )
    parser.add_argument(
        "--no-lease-check",
        action="store_true",
        help="skip the `omp session lease` guard that proves no running omp "
        "owns the session file before it is read",
    )
    args = parser.parse_args(argv)
    if not args.installation_id or not args.device_id:
        print(json.dumps({"error": "installation_id and device_id are required"}))
        return 2
    if not args.no_lease_check:
        try:
            held = check_session_lease(args.session_file)
        except LeaseCheckError as exc:
            print(json.dumps({"error": f"session lease check failed: {exc}"}))
            return 2
        if held is not None:
            print(
                json.dumps(
                    {
                        "error": f"session {held} is held by a running omp; "
                        "refusing to read it"
                    }
                )
            )
            return 2
    from event_store import EventStore, StoreError

    try:
        outcome = parse_session_file(
            args.session_file,
            installation_id=args.installation_id,
            device_id=args.device_id,
            host_version=args.host_version,
        )
        with EventStore.open(
            Path(args.runtime_home), confirmed=args.confirmed
        ) as store:
            receipt = ingest_events(
                store,
                outcome,
                source_id=SOURCE_ID,
                host_kind=_HOST_KIND,
                parser_version=PARSER_VERSION,
            )
    except HostVersionError as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    except StoreError as exc:
        print(json.dumps({"error": exc.reason}, ensure_ascii=False))
        return 2
    except OSError as exc:
        print(json.dumps({"error": f"session file unreadable: {exc}"}))
        return 2
    print(json.dumps(receipt.as_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
