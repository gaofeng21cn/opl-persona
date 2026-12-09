"""Connection provider adapter for opl-connect-provider-invoke.v1."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
from typing import Any

from .bindings import list_resource_bindings
from .core import build_obsidian_note_proposals
from .knowledge import list_knowledge_sources, read_knowledge_source
from .paths import PersonaPaths
from .proposals import ProposalStore


INVOKE_SCHEMA = "opl-connect-provider-invoke.v1"


def _find_mailx_launcher() -> Path | None:
    found = shutil.which("opl-mailx-cloud-mcp")
    return Path(found) if found else None


def _invoke_mcp_stdio_tool(
    launcher: Path,
    tool_name: str,
    arguments: dict[str, Any],
    timeout_sec: float = 12.0,
) -> dict[str, Any]:
    frames = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "opl-persona-provider", "version": "1.0.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        },
    ]
    payload = "\n".join(json.dumps(f, ensure_ascii=False) for f in frames) + "\n"
    completed = subprocess.run(
        [str(launcher)],
        input=payload,
        text=True,
        capture_output=True,
        timeout=timeout_sec,
        check=False,
    )
    for raw_line in completed.stdout.splitlines():
        line = raw_line.strip()
        if not line.startswith("{"):
            continue
        try:
            frame = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(frame, dict) and frame.get("id") == 2:
            if "error" in frame:
                err = frame["error"]
                msg = err.get("message") if isinstance(err, dict) else str(err)
                raise RuntimeError(f"mailx_mcp_error: {msg}")
            result = frame.get("result")
            return result if isinstance(result, dict) else {"result": result}
    tail = (completed.stderr or "").strip().splitlines()[-1:] or ["missing MCP response"]
    raise RuntimeError(f"mailx_mcp_unavailable (exit={completed.returncode}): {tail[0]}")


def _dispatch_mailx(
    capability_id: str,
    connection: dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any]:
    launcher = _find_mailx_launcher()
    endpoint = str(connection.get("endpoint") or "configured-mailx-mcp")
    if capability_id == "mailbox.status":
        return {
            "ok": True,
            "provider_type": "mailx.mcp",
            "capability_id": capability_id,
            "bridge_available": launcher is not None,
            "endpoint": endpoint,
            "send_confirmation_boundary": "mailx_owner_required",
        }
    if launcher is None:
        raise RuntimeError("opl-mailx-cloud-mcp launcher is not available in PATH")
    if capability_id == "mailbox.search":
        query = str(payload.get("query") or "").strip()
        limit = int(payload.get("limit") or 10)
        if limit < 1 or limit > 50:
            raise ValueError("mailbox.search limit must be between 1 and 50")
        args: dict[str, Any] = {"limit": limit}
        if query:
            args["query"] = query
        if isinstance(payload.get("account_id"), str) and payload["account_id"].strip():
            args["account_id"] = payload["account_id"].strip()
        return {"ok": True, "data": _invoke_mcp_stdio_tool(launcher, "mailx_mail_search", args)}
    if capability_id == "mailbox.read":
        message_id = str(payload.get("message_id") or "").strip()
        if not message_id:
            raise ValueError("mailbox.read requires message_id")
        args = {"message_id": message_id}
        if isinstance(payload.get("account_id"), str) and payload["account_id"].strip():
            args["account_id"] = payload["account_id"].strip()
        return {"ok": True, "data": _invoke_mcp_stdio_tool(launcher, "mailx_mail_read", args)}
    if capability_id == "draft.create":
        subject = str(payload.get("subject") or "").strip()
        body = str(payload.get("body") or "")
        to_list = payload.get("to")
        if not subject or not isinstance(to_list, list) or not to_list:
            raise ValueError("draft.create requires non-empty 'to' list and 'subject'")
        args = {
            "to": [str(addr).strip() for addr in to_list if str(addr).strip()],
            "subject": subject,
            "body": body,
        }
        if isinstance(payload.get("account_id"), str) and payload["account_id"].strip():
            args["account_id"] = payload["account_id"].strip()
        return {
            "ok": True,
            "disposition": "draft_saved_only",
            "data": _invoke_mcp_stdio_tool(launcher, "mailx_draft_create", args),
        }
    raise ValueError(f"unsupported mailx.mcp capability: {capability_id}")


def _dispatch_obsidian(
    capability_id: str,
    payload: dict[str, Any],
    paths: PersonaPaths,
) -> dict[str, Any]:
    if capability_id == "vault.status":
        try:
            bindings = list_resource_bindings(paths.workspace)
        except FileNotFoundError:
            bindings = {}
        ks = list_knowledge_sources(paths)["knowledge_sources"]
        return {
            "ok": True,
            "provider_type": "obsidian.vault",
            "capability_id": capability_id,
            "profile_workspace": str(paths.workspace),
            "binding_ids": sorted(bindings.keys()),
            "authorized_item_count": len(ks.get("items", [])),
            "quality_debt": ks.get("quality_debt", []),
        }
    if capability_id == "note.read":
        knowledge_id = str(payload.get("knowledge_id") or "").strip()
        if not knowledge_id:
            raise ValueError("note.read requires authorized knowledge_id")
        note = read_knowledge_source(knowledge_id, paths)
        return {"ok": True, "note": note}
    if capability_id == "note.propose":
        bundle = build_obsidian_note_proposals(payload)
        stored = ProposalStore(paths).persist_bundle(bundle)
        return {
            "ok": True,
            "disposition": "proposal_queued_for_review",
            "proposal_bundle": stored,
        }
    raise ValueError(f"unsupported obsidian.vault capability: {capability_id}")


def handle_connect_provider_invoke(
    raw_request: Any,
    *,
    paths: PersonaPaths | None = None,
) -> dict[str, Any]:
    if not isinstance(raw_request, dict):
        raise ValueError("connect-provider request must be a JSON object")
    if raw_request.get("schema_version") != INVOKE_SCHEMA:
        raise ValueError(
            f"unsupported connect-provider schema_version: {raw_request.get('schema_version')}"
        )
    provider_type = str(raw_request.get("provider_type") or "").strip()
    capability_id = str(raw_request.get("capability_id") or "").strip()
    connection = raw_request.get("connection")
    conn_dict = connection if isinstance(connection, dict) else {}
    input_payload = raw_request.get("input")
    payload = input_payload if isinstance(input_payload, dict) else {}

    if provider_type == "mailx.mcp":
        return _dispatch_mailx(capability_id, conn_dict, payload)
    if provider_type == "obsidian.vault":
        resolved_paths = paths or PersonaPaths.resolve()
        return _dispatch_obsidian(capability_id, payload, resolved_paths)
    raise ValueError(f"unknown provider_type: {provider_type}")
