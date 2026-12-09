from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from opl_persona.cli import main as cli_main
from opl_persona.connect_provider import INVOKE_SCHEMA, handle_connect_provider_invoke
from opl_persona.knowledge import (
    apply_knowledge_writeback,
    propose_knowledge_writeback,
    review_knowledge_writeback,
)
from opl_persona.workspace import WorkspaceStore


def test_daemon_writeback_notification_matches_opld_rpc_contract(monkeypatch, tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(profile))
    store = WorkspaceStore()

    notes_dir = profile / "shared" / "memory" / "obsidian-notes"
    notes_dir.mkdir(parents=True, exist_ok=True)
    note = notes_dir / "policy.md"
    fm = "---\ntitle: Academic Mail Policy\n---\n\n"
    initial_body = "# Mail Policy\nUse concise academic salutations.\n"
    note.write_text(fm + initial_body, encoding="utf-8")
    digest = "sha256:" + hashlib.sha256(initial_body.encode("utf-8")).hexdigest()

    reg_path = profile / "data" / "knowledge-sources.json"
    reg_path.parent.mkdir(parents=True, exist_ok=True)
    reg_path.write_text(
        json.dumps(
            {
                "surface_kind": "opl_knowledge_source_registry",
                "version": "knowledge-source-registry.v2",
                "sources": [
                    {
                        "source_id": "owner.obsidian.policy",
                        "root": str(notes_dir),
                        "status": "active",
                        "writable": True,
                        "grants": [
                            {
                                "workspace_root": str(profile),
                                "domains": ["persona"],
                                "write_domains": ["persona"],
                            }
                        ],
                    }
                ],
                "items": [
                    {
                        "knowledge_id": "owner.mail.policy",
                        "status": "active",
                        "scope": {"kind": "owner", "id": "owner"},
                        "applicability": {"domains": ["persona"]},
                        "body_ref": {
                            "source_id": "owner.obsidian.policy",
                            "ref": "policy.md",
                            "sha256": digest,
                        },
                        "next_review_at": "2099-01-01T00:00:00Z",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    bindings_path = profile / "shared" / "memory" / "knowledge-bindings.json"
    bindings_path.parent.mkdir(parents=True, exist_ok=True)
    bindings_path.write_text(
        json.dumps(
            {
                "registries": [
                    {
                        "registry_ref": str(reg_path),
                        "source_ids": ["owner.obsidian.policy"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    recorded_calls: list[tuple[str, dict[str, Any]]] = []

    class FakeDaemonClient:
        def __enter__(self) -> FakeDaemonClient:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def workspace_list(self) -> dict[str, Any]:
            return {"workspaces": []}

        def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            recorded_calls.append((method, params))
            if method == "workspace.init":
                return {"workspace_id": "ws_profile_1", "root_path": params["root_path"]}
            if method == "workspace.sources.bind":
                return {"source_id": params["source_id"], "status": "active"}
            if method == "workspace.writeback.propose":
                return {"proposal_id": "wb_daemon_123", "status": "pending"}
            if method == "workspace.writeback.commit":
                return {"proposal_id": params.get("proposal_id", "wb_daemon_123"), "status": "committed"}
            return {}

    monkeypatch.setattr("opl_persona.knowledge.connect", lambda: FakeDaemonClient())

    proposed = propose_knowledge_writeback(
        "owner.mail.policy",
        store.paths,
        b"# Mail Policy\nAlways confirm recipients before sending.\n",
        source_refs=["review://owner/mail-policy-v2"],
    )
    review_knowledge_writeback(
        store.paths,
        proposed["proposal_id"],
        approval_ref="approval://owner/ok",
        reviewer="owner",
        reviewed_at="2026-12-09T00:00:00Z",
        next_review_at="2027-06-01T00:00:00Z",
    )
    applied = apply_knowledge_writeback(store.paths, proposed["proposal_id"])
    assert applied["status"] == "applied"

    methods = [m for m, _ in recorded_calls]
    assert methods == [
        "workspace.init",
        "workspace.sources.bind",
        "workspace.writeback.propose",
        "workspace.init",
        "workspace.sources.bind",
        "workspace.writeback.commit",
    ]
    propose_payload = dict(recorded_calls[2][1])
    assert propose_payload == {
        "workspace_id": "ws_profile_1",
        "source_id": "owner.obsidian.policy",
        "target_path": "policy.md",
        "content": "# Mail Policy\nAlways confirm recipients before sending.\n",
    }
    commit_payload = dict(recorded_calls[5][1])
    assert commit_payload == {
        "workspace_id": "ws_profile_1",
        "proposal_id": "wb_daemon_123",
        "source_id": "owner.obsidian.policy",
        "target_path": "policy.md",
        "content": fm + "# Mail Policy\nAlways confirm recipients before sending.\n",
    }


def test_connect_provider_mailx_and_obsidian_invoke(monkeypatch, tmp_path: Path, capsys: Any) -> None:
    profile = tmp_path / "profile"
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(profile))
    store = WorkspaceStore()

    notes_dir = profile / "shared" / "memory" / "notes"
    notes_dir.mkdir(parents=True, exist_ok=True)
    note = notes_dir / "topic.md"
    body = "# Topic\nStructured note body.\n"
    note.write_text(body, encoding="utf-8")
    digest = "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()
    reg_path = profile / "data" / "knowledge-sources.json"
    reg_path.parent.mkdir(parents=True, exist_ok=True)
    reg_path.write_text(
        json.dumps(
            {
                "surface_kind": "opl_knowledge_source_registry",
                "version": "knowledge-source-registry.v2",
                "sources": [
                    {
                        "source_id": "owner.obsidian",
                        "root": str(notes_dir),
                        "status": "active",
                        "writable": True,
                        "grants": [{"workspace_root": str(profile), "domains": ["persona"]}],
                    }
                ],
                "items": [
                    {
                        "knowledge_id": "owner.topic.note",
                        "title": "Topic",
                        "status": "active",
                        "scope": {"kind": "topic", "id": "topic"},
                        "applicability": {"domains": ["persona"]},
                        "body_ref": {
                            "source_id": "owner.obsidian",
                            "ref": "topic.md",
                            "sha256": digest,
                        },
                        "next_review_at": "2099-01-01T00:00:00Z",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (profile / "shared" / "memory" / "knowledge-bindings.json").write_text(
        json.dumps({"registries": [{"registry_ref": str(reg_path), "source_ids": ["owner.obsidian"]}]}),
        encoding="utf-8",
    )

    mailx_status = handle_connect_provider_invoke(
        {
            "schema_version": INVOKE_SCHEMA,
            "provider_type": "mailx.mcp",
            "capability_id": "mailbox.status",
            "connection": {"connection_id": "mailx-cloud", "endpoint": "mailx-mcp://cloud"},
            "input": {},
        },
        paths=store.paths,
    )
    assert mailx_status["ok"] is True
    assert mailx_status["provider_type"] == "mailx.mcp"
    assert mailx_status["endpoint"] == "mailx-mcp://cloud"

    vault_status = handle_connect_provider_invoke(
        {
            "schema_version": INVOKE_SCHEMA,
            "provider_type": "obsidian.vault",
            "capability_id": "vault.status",
            "connection": {"connection_id": "obsidian-profile"},
            "input": {},
        },
        paths=store.paths,
    )
    assert vault_status["ok"] is True
    assert vault_status["authorized_item_count"] == 1

    note_read = handle_connect_provider_invoke(
        {
            "schema_version": INVOKE_SCHEMA,
            "provider_type": "obsidian.vault",
            "capability_id": "note.read",
            "connection": {"connection_id": "obsidian-profile"},
            "input": {"knowledge_id": "owner.topic.note"},
        },
        paths=store.paths,
    )
    assert note_read["ok"] is True
    assert note_read["note"]["sha256"] == digest

    monkeypatch.setattr(
        "sys.stdin",
        __import__("io").StringIO(
            json.dumps(
                {
                    "schema_version": INVOKE_SCHEMA,
                    "provider_type": "obsidian.vault",
                    "capability_id": "vault.status",
                    "connection": {"connection_id": "obsidian-profile"},
                    "input": {},
                }
            )
        ),
    )
    assert cli_main(["--json", "connect-provider"]) == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["ok"] is True
    assert cli_out["authorized_item_count"] == 1
