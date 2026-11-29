import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import UUID
import pytest

from opl_persona.app_contributions import (
    ACTION_CONTRACTS,
    DATA_CONTRACTS,
    REQUEST_SCHEMA,
    RESPONSE_SCHEMA,
    handle_request,
)
from opl_persona.cli import main
from opl_persona.inbox import InboxStore
from opl_persona.paths import PersonaPaths
from opl_persona.workspace import WorkspaceStore

from relay_v2 import mail_assessment, relay_v2_evidence
from knowledge_inputs import POLICY_ID, configure_knowledge_inputs


ROOT = Path(__file__).parents[1]
PLUGIN_ROOT = ROOT


@pytest.fixture(autouse=True)
def isolated_profile(monkeypatch, tmp_path):
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(tmp_path / "profile"))
    monkeypatch.setattr("opl_persona.workspace.relay_read", lambda ref, value, paths: {
        "state": "ready", "items": [], "package_id": "opl-relay", "ref": ref})
    monkeypatch.setattr("opl_persona.workspace.verify_knowledge_dependencies", lambda value, paths:
                        {"valid": bool(value), "issues": [] if value else ["missing_source_versions"]})


def run_cli(monkeypatch, capsys, request: object) -> tuple[int, dict]:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    code = main(["--json", "app-contribution"])
    return code, json.loads(capsys.readouterr().out)


def test_setup_cli_needs_no_external_knowledge_store(capsys):
    assert main(["--json", "setup", "init"]) == 0
    result = json.loads(capsys.readouterr().out)["setup"]
    profile = PersonaPaths.resolve().workspace
    assert result["readiness"] == "ready"
    assert result["readiness_scope"] == "runtime_configuration"
    assert not (profile / "profile" / "identity.md").exists()

    assert main(["--json", "setup", "init", "--local-knowledge"]) == 0
    result = json.loads(capsys.readouterr().out)["setup"]
    assert "profile/identity.md" in result["created"]


def test_markdown_binding_cli_keeps_existing_source_in_place(capsys, tmp_path):
    notes = tmp_path / "notes"
    notes.mkdir()
    source = notes / "identity.md"
    source.write_text("# Existing identity\n", encoding="utf-8")
    assert main(["--json", "binding", "set", "--id", "existing", "--provider", "markdown", "--path", str(notes)]) == 0
    binding = json.loads(capsys.readouterr().out)["binding"]
    assert binding["capability_id"] == "knowledge.documents.v1"
    assert binding["resource_ref"] == notes.as_uri()
    assert main(["--json", "binding", "check", "--id", "existing"]) == 0
    assert json.loads(capsys.readouterr().out)["binding"]["status"] == "healthy"
    assert source.read_text(encoding="utf-8") == "# Existing identity\n"
    assert not (PersonaPaths.resolve().workspace / "profile" / "identity.md").exists()


def test_describe_exposes_only_typed_declared_data_contract(monkeypatch, capsys) -> None:
    code, response = run_cli(
        monkeypatch,
        capsys,
        {
            "schema_version": REQUEST_SCHEMA,
            "operation": "describe",
            "ref": "personal.context.v1#today",
        },
    )

    assert code == 0
    assert response["schema_version"] == RESPONSE_SCHEMA
    assert response["ok"] is True
    assert response["result"]["operations"] == [DATA_CONTRACTS["personal.context.v1#today"]]


def test_read_returns_ready_empty_persistent_proposals(monkeypatch, capsys) -> None:
    code, response = run_cli(
        monkeypatch,
        capsys,
        {
            "schema_version": REQUEST_SCHEMA,
            "operation": "read",
            "ref": "personal.context.v1#proposals",
            "input": {},
        },
    )

    assert code == 0
    assert response["result"]["kind"] == "data"
    assert response["result"]["state"] == "ready"
    assert response["result"]["data"]["items"] == []
    assert response["result"]["data"]["command_inputs"]


def test_read_projects_active_persona_context_refs_only(
    monkeypatch, capsys, tmp_path: Path
) -> None:
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(tmp_path / "profile"))
    store = InboxStore.from_paths(PersonaPaths.resolve())
    active = store.capture(
        capture_id="paper://active",
        item_kind="paper",
        title="Active paper",
        summary="A bounded active summary.",
        source_refs=["https://example.org/active"],
    )
    terminal = store.capture(
        capture_id="paper://terminal",
        item_kind="paper",
        title="Terminal paper",
        summary="A bounded terminal summary.",
        source_refs=["https://example.org/terminal"],
    )
    store.route(terminal.item_id, "proposal://knowledge/terminal", status="consumed")

    code, response = run_cli(
        monkeypatch,
        capsys,
        {
            "schema_version": REQUEST_SCHEMA,
            "operation": "read",
            "ref": "personal.context.v1#today",
            "input": {},
        },
    )

    assert code == 0
    result = response["result"]
    assert result["state"] == "ready"
    assert result["result_schema"] == "personal.context.v1#today.result"
    assert result["data"] == {
        "items": [active.to_dict()],
        "count": 1,
        "source_policy": "persona_private_refs_only",
        "command_inputs": {},
        "collection_actions": [],
        "pagination": {"offset": 0, "limit": 50, "total": 1, "has_more": False},
    }
    assert "body" not in result["data"]["items"][0]


def test_read_projects_persona_private_inbox_refs_only(monkeypatch, capsys, tmp_path: Path) -> None:
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(tmp_path / "profile"))
    InboxStore.from_paths(PersonaPaths.resolve()).capture(
        capture_id="paper://demo",
        item_kind="paper",
        title="Demo paper",
        summary="A bounded summary.",
        source_refs=["https://example.org/paper"],
    )

    code, response = run_cli(
        monkeypatch,
        capsys,
        {
            "schema_version": REQUEST_SCHEMA,
            "operation": "read",
            "ref": "personal.inbox.v1#recent",
            "input": {},
        },
    )

    assert code == 0
    result = response["result"]
    assert result["state"] == "ready"
    assert result["data"]["count"] == 1
    assert result["data"]["items"][0] == {
        "item_id": result["data"]["items"][0]["item_id"],
        "capture_id": "paper://demo",
        "item_kind": "paper",
        "title": "Demo paper",
        "summary": "A bounded summary.",
        "source_refs": ["https://example.org/paper"],
        "status": "staged",
        "route_refs": [],
        "created_at": result["data"]["items"][0]["created_at"],
        "updated_at": result["data"]["items"][0]["updated_at"],
    }
    assert "body" not in result["data"]["items"][0]


def test_execute_never_approves_without_exact_digest(monkeypatch, capsys) -> None:
    code, response = run_cli(
        monkeypatch,
        capsys,
        {
            "schema_version": REQUEST_SCHEMA,
            "operation": "execute",
            "ref": "personal.context.v1#proposal.approve",
            "input": {
                "proposal_id": "persona-proposal://website.article/example",
                "approval_ref": "approval://user/example",
            },
        },
    )

    assert code == 2
    assert response["error"]["message"] == "input.expected_digest is required"


def test_execute_generates_only_declared_reviewable_proposals(monkeypatch, capsys, tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    configure_knowledge_inputs(monkeypatch, profile, bodies={POLICY_ID: "# Mail rules\n\nPrioritize manuscript matters."})
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(profile))
    requests = [
        (
            "communications.mail.v1#triage.propose",
            {
                "relay_evidence": relay_v2_evidence(),
                "assessment": mail_assessment(relay_v2_evidence()),
            },
            ["personal.inbox.v1.capture", "mail.triage"],
        ),
        (
            "personal.inbox.v1#capture.propose",
            {
                "capture_id": "knowledge://memo/1",
                "item_kind": "knowledge",
                "title": "New memo",
                "summary": "A memo ready for review.",
                "source_refs": ["obsidian://vault/memo.md"],
            },
            ["personal.inbox.v1.capture"],
        ),
        (
            "knowledge.obsidian.v1#note.propose",
            {
                "operation": "create",
                "target_path": "Knowledge/new-note.md",
                "frontmatter": {"title": "New note"},
                "body": "# New note",
                "links": [],
                "tags": ["policy"],
                "evidence_refs": ["obsidian://vault/memo.md"],
                "expected_digest": "absent",
            },
            ["knowledge.obsidian.note.v1"],
        ),
    ]

    for ref, proposal_input, proposal_kinds in requests:
        code, response = run_cli(
            monkeypatch,
            capsys,
            {
                "schema_version": REQUEST_SCHEMA,
                "operation": "execute",
                "ref": ref,
                "input": proposal_input,
            },
        )

        assert code == 0
        assert response["ok"] is True
        assert response["ref"] == ref
        assert response["result"]["kind"] == "proposal"
        assert response["result"]["status"] == "proposed"
        assert response["result"]["execution_policy"] == "proposal_only"
        assert response["result"]["result_schema"] == ACTION_CONTRACTS[ref]["result"]
        bundle = response["result"]["proposal_bundle"]
        assert [item["proposal_kind"] for item in bundle["proposals"]] == proposal_kinds
        assert all(item["approval"]["external_write_allowed"] is False for item in bundle["proposals"])


def test_mail_triage_app_action_accepts_only_relay_v2_evidence(
    monkeypatch, capsys, tmp_path: Path
) -> None:
    profile = tmp_path / "profile"
    configure_knowledge_inputs(monkeypatch, profile, bodies={POLICY_ID: "# Mail rules\n\n投稿论文优先。"})
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(profile))
    code, response = run_cli(
        monkeypatch,
        capsys,
        {
            "schema_version": REQUEST_SCHEMA,
            "operation": "execute",
            "ref": "communications.mail.v1#triage.propose",
            "input": {
                "relay_evidence": relay_v2_evidence(),
                "assessment": mail_assessment(relay_v2_evidence()),
            },
        },
    )

    assert code == 0
    assert response["ok"] is True
    triage = response["result"]["proposal_bundle"]["proposals"][1]
    assert triage["policy_digest"].startswith("sha256:")
    assert triage["relay_evidence_schema"] == "opl-relay-mail-triage-evidence.v2"


def test_mail_triage_app_action_accepts_mailx_evidence_and_fails_closed_when_missing(
    monkeypatch, capsys, tmp_path: Path
) -> None:
    import hashlib

    profile = tmp_path / "profile"
    configure_knowledge_inputs(monkeypatch, profile, bodies={POLICY_ID: "# Mail rules\n\n投稿论文优先。"})
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(profile))
    body = "Please review the attached revision schedule."
    body_sha = "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()
    mail_ev = {
        "schema_version": "opl-mailx-mail-triage-evidence.v1",
        "provider": "mailx",
        "account_id": "acct-mailx",
        "email_id": "msg-77",
        "mail": {
            "subject": "Revision schedule",
            "from": {"name": "Coauthor", "address": "coauthor@example.org"},
            "to": [{"name": None, "address": "owner@example.test"}],
            "received_at": "2026-11-28T08:00:00Z",
            "text": body,
            "body_sha256": body_sha,
        },
    }
    code, response = run_cli(
        monkeypatch,
        capsys,
        {
            "schema_version": REQUEST_SCHEMA,
            "operation": "execute",
            "ref": "communications.mail.v1#triage.propose",
            "input": {
                "mail_evidence": mail_ev,
                "assessment": mail_assessment({"source_refs": ["mailx://acct-mailx/msg-77"]}),
            },
        },
    )

    assert code == 0
    assert response["ok"] is True
    triage = response["result"]["proposal_bundle"]["proposals"][1]
    assert triage["evidence_provider"] == "mailx"
    assert triage["evidence_schema"] == "opl-mailx-mail-triage-evidence.v1"
    assert triage["source_refs"] == ["mailx://acct-mailx/msg-77"]
    assert triage["approval"]["external_write_allowed"] is False

    bad_code, bad_resp = run_cli(
        monkeypatch,
        capsys,
        {
            "schema_version": REQUEST_SCHEMA,
            "operation": "execute",
            "ref": "communications.mail.v1#triage.propose",
            "input": {
                "assessment": mail_assessment({"source_refs": ["mailx://acct-mailx/msg-77"]}),
            },
        },
    )
    assert bad_code == 2
    assert bad_resp["ok"] is False


def test_execute_rejects_undeclared_proposal_input_fields(monkeypatch, capsys) -> None:
    code, response = run_cli(
        monkeypatch,
        capsys,
        {
            "schema_version": REQUEST_SCHEMA,
            "operation": "execute",
            "ref": "personal.inbox.v1#capture.propose",
            "input": {
                "capture_id": "knowledge://memo/1",
                "item_kind": "knowledge",
                "title": "New memo",
                "summary": "A memo ready for review.",
                "source_refs": ["obsidian://vault/memo.md"],
                "vault_path": "/private/vault",
            },
        },
    )

    assert code == 2
    assert response == {
        "schema_version": RESPONSE_SCHEMA,
        "ok": False,
        "ref": "personal.inbox.v1#capture.propose",
        "error": {
            "code": "invalid_request",
            "message": "input contains unsupported fields: vault_path",
        },
    }


def test_undeclared_ref_is_rejected(monkeypatch, capsys) -> None:
    code, response = run_cli(
        monkeypatch,
        capsys,
        {
            "schema_version": REQUEST_SCHEMA,
            "operation": "read",
            "ref": "personal.context.v1#private-path",
            "input": {},
        },
    )

    assert code == 2
    assert response == {
        "schema_version": RESPONSE_SCHEMA,
        "ok": False,
        "ref": "personal.context.v1#private-path",
        "error": {"code": "invalid_request", "message": "ref is not declared by this package"},
    }


def test_descriptor_ref_sets_match_the_only_supported_abi_refs() -> None:
    assert set(DATA_CONTRACTS) == {
        "personal.context.v1#tasks",
        "personal.context.v1#today",
        "personal.context.v1#proposals",
        "personal.inbox.v1#recent",
        "personal.context.v1#contexts",
        "personal.memory.v1#people",
        "personal.memory.v1#memories",
    }
    assert set(ACTION_CONTRACTS) == {
        "personal.context.v1#task.prepare",
        "personal.context.v1#task.inspect",
        "personal.context.v1#task.run",
        "personal.context.v1#task.check",
        "personal.context.v1#proposal.inspect",
        "personal.context.v1#proposal.approve",
        "personal.context.v1#proposal.reject",
        "personal.context.v1#context.select",
        "personal.context.v1#context.update",
        "personal.memory.v1#person.update",
        "personal.memory.v1#memory.update",
        "personal.memory.v1#memory.review",
        "knowledge.obsidian.v1#note.authorize",
        "knowledge.obsidian.v1#note.apply",
        "communications.mail.v1#triage.propose",
        "communications.mail.v1#draft.feedback.propose",
        "personal.inbox.v1#capture.propose",
        "knowledge.obsidian.v1#note.propose",
    }


def test_installed_carrier_wrapper_serves_abi_without_the_source_checkout(tmp_path: Path) -> None:
    installed_root = tmp_path / "installed-plugin"
    installed_root.mkdir()
    shutil.copy2(PLUGIN_ROOT / "opl-package.json", installed_root / "opl-package.json")
    for subdir in ("bin", "runtime", "skills", "assets"):
        shutil.copytree(
            PLUGIN_ROOT / subdir,
            installed_root / subdir,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    wrapper = installed_root / "bin" / "opl-persona"
    wrapper.chmod(0o755)
    request = {
        "schema_version": REQUEST_SCHEMA,
        "operation": "execute",
        "ref": "personal.inbox.v1#capture.propose",
        "input": {
            "capture_id": "knowledge://memo/1",
            "item_kind": "knowledge",
            "title": "New memo",
            "summary": "A memo ready for review.",
            "source_refs": ["obsidian://vault/memo.md"],
        },
    }
    environment = os.environ | {"PYTHONPATH": "", "OPL_PROFILE_WORKSPACE": str(tmp_path / "profile")}
    result = subprocess.run(
        [str(wrapper), "--json", "app-contribution"],
        cwd=tmp_path,
        env=environment,
        input=json.dumps(request),
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    response = json.loads(result.stdout)
    assert response["schema_version"] == RESPONSE_SCHEMA
    assert response["ok"] is True
    assert response["ref"] == request["ref"]
    assert response["result"]["execution_policy"] == "proposal_only"
    assert response["result"]["proposal_bundle"]["proposals"][0]["target"] == "personal.inbox.v1"
    result = subprocess.run(
        [str(wrapper), "--json", "app-contribution"], cwd=tmp_path, env=environment,
        input=json.dumps({"schema_version": REQUEST_SCHEMA, "operation": "read",
                          "ref": "personal.context.v1#proposals", "input": {"query": "memo", "offset": 0, "limit": 1}}),
        text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    response = json.loads(result.stdout)
    data = response["result"]["data"]
    assert response["result"]["input_schema"]["limit"]["type"] == "integer"
    assert data["pagination"] == {"offset": 0, "limit": 1, "total": 1, "has_more": False}
    assert data["items"][0]["preview"]["body"] == "A memo ready for review."
    assert data["items"][0]["preview"]["before"] is None
    assert "communications.mail.v1#draft.feedback.propose" in {
        action["action_ref"] for action in data["collection_actions"]
    }


def read_collection(ref, value=None):
    code, response = handle_request({"schema_version": REQUEST_SCHEMA, "operation": "read",
                                     "ref": ref, "input": value or {}})
    assert code == 0, response
    return response["result"]


def test_v2_contribution_dispatcher_envelopes_read_and_execute_dry_run(tmp_path: Path) -> None:
    read_code, read_resp = handle_request({
        "schema_version": REQUEST_SCHEMA,
        "operation": "read",
        "package_id": "opl-persona",
        "ref": "personal.context.v1#contexts",
        "input": {},
    })
    assert read_code == 0, read_resp
    assert read_resp["ok"] is True

    dry_code, dry_resp = handle_request({
        "schema_version": REQUEST_SCHEMA,
        "operation": "execute",
        "package_id": "opl-persona",
        "action_id": "personal.inbox.v1#capture.propose",
        "payload": {
            "capture_id": "knowledge://memo/dry-run",
            "item_kind": "knowledge",
            "title": "Dry run memo",
            "summary": "Should not persist during dry_run.",
            "source_refs": ["obsidian://vault/dry.md"],
        },
        "dry_run": True,
    })
    assert dry_code == 0, dry_resp
    assert dry_resp["result"]["status"] == "dry_run_valid"
    assert dry_resp["result"]["dry_run"] is True
    assert InboxStore.from_paths(PersonaPaths.resolve()).list() == []

    bad_pkg_code, bad_pkg_resp = handle_request({
        "schema_version": REQUEST_SCHEMA,
        "operation": "read",
        "package_id": "other-pkg",
        "ref": "personal.context.v1#contexts",
        "input": {},
    })
    assert bad_pkg_code == 2
    assert "unsupported package_id" in bad_pkg_resp["error"]["message"]


@pytest.mark.parametrize("ref", DATA_CONTRACTS)
def test_every_collection_declares_filters_pagination_and_explicit_collection_actions(ref):
    result = read_collection(ref)
    schema = result["input_schema"]
    assert schema == DATA_CONTRACTS[ref]["input"]
    assert schema["query"]["type"] == schema["status"]["type"] == "string"
    assert schema["offset"] == {"type": "integer", "required": False, "minimum": 0, "default": 0}
    assert schema["limit"] == {"type": "integer", "required": False, "minimum": 1, "default": 50}
    data = result["data"]
    assert data["pagination"] == {"offset": 0, "limit": 50, "total": len(data["items"]), "has_more": False}
    for action in data["collection_actions"]:
        assert set(action) == {"action_ref", "input", "label_i18n"}
        assert action["input"] == data["command_inputs"][action["action_ref"]]["defaults"]
        assert set(action["label_i18n"]) == {"zh-CN", "en-US"}
        assert not action["action_ref"].endswith(("approve", "reject", "review", "inspect", "apply", "authorize", "select"))


@pytest.mark.parametrize("ref", DATA_CONTRACTS)
@pytest.mark.parametrize("field,value", [
    ("offset", -1), ("offset", True), ("offset", 0.5), ("offset", "0"),
    ("limit", 0), ("limit", False), ("limit", 1.5), ("limit", "1"),
])
def test_collection_pagination_rejects_non_integer_or_out_of_range_inputs(ref, field, value):
    code, response = handle_request({"schema_version": REQUEST_SCHEMA, "operation": "read", "ref": ref,
                                     "input": {field: value}})
    assert code == 2
    assert f"input.{field} must be an integer" in response["error"]["message"]


def test_inbox_search_and_status_filter_precede_pagination_over_the_complete_collection():
    store = InboxStore.from_paths(PersonaPaths.resolve())
    for index in range(65):
        item = store.capture(capture_id=f"capture:{index}", item_kind="note", title=f"Note {index}",
                             summary="Late matching entry" if index >= 60 else "Earlier entry",
                             source_refs=[f"source://research/{index}"])
        if index == 64:
            store.route(item.item_id, "proposal://done/64", status="consumed")
    ref = "personal.inbox.v1#recent"
    default = read_collection(ref)["data"]
    assert default["count"] == 50
    assert default["pagination"] == {"offset": 0, "limit": 50, "total": 65, "has_more": True}
    filtered = read_collection(ref, {"query": "LATE MATCHING", "status": "staged", "offset": 2, "limit": 1})["data"]
    assert filtered["items"][0]["capture_id"] == "capture:62"
    assert filtered["pagination"] == {"offset": 2, "limit": 1, "total": 4, "has_more": True}
    last = read_collection(ref, {"query": "Late matching", "status": "staged", "offset": 3, "limit": 1})["data"]
    assert last["pagination"]["has_more"] is False
    empty = read_collection(ref, {"query": "Late matching", "status": "staged", "offset": 50, "limit": 1})["data"]
    assert empty["items"] == [] and empty["count"] == 0
    assert empty["pagination"] == {"offset": 50, "limit": 1, "total": 4, "has_more": False}
    assert empty["collection_actions"] == default["collection_actions"]
    assert read_collection("personal.context.v1#today", {"query": "Late matching", "status": "all"})["data"]["pagination"]["total"] == 4
    assert read_collection(ref, {"query": "source://research/64"})["data"]["pagination"]["total"] == 1
    assert read_collection(ref, {"query": ""})["data"]["pagination"]["total"] == 65


@pytest.mark.parametrize("collection,action_ref,fields", [
    ("people", "personal.memory.v1#person.update", {"display_name": "Researcher",
        "summary": "Synthetic relationship", "aliases": []}),
    ("memories", "personal.memory.v1#memory.update", {"title": "Research memory",
        "summary": "Synthetic context", "memory_kind": "fact", "person_ids": [], "context_ids": []}),
])
def test_create_action_stays_available_with_same_ref_row_updates_and_empty_pages(collection, action_ref, fields):
    ref = f"personal.memory.v1#{collection}"
    create = read_collection(ref)["data"]["collection_actions"]
    identity = "person_id" if collection == "people" else "memory_id"
    generated = create[0]["input"][identity]
    assert str(UUID(generated)) == generated
    assert not WorkspaceStore().path.exists()
    code, response = handle_request({"schema_version": REQUEST_SCHEMA, "operation": "execute", "ref": action_ref,
                                     "input": create[0]["input"] | fields | {"source_refs": ["source://synthetic"],
                                         "source_versions": {"owner.synthetic": "sha256:" + "a" * 64}}})
    assert code == 0, response
    data = read_collection(ref)["data"]
    assert data["collection_actions"][0]["action_ref"] == action_ref
    assert data["collection_actions"][0]["input"]["expected_digest"] == "absent"
    assert data["collection_actions"][0]["input"][identity] != generated
    row_action = data["items"][0]["actions"][0]
    assert row_action["action_ref"] == create[0]["action_ref"] == action_ref
    assert row_action["input"]["expected_digest"] == data["items"][0]["digest"]
    assert row_action["input"][identity] == data["items"][0]["id"] == generated
    assert create[0]["input"]["expected_digest"] == "absent"
    for value in ({"query": "no-match"}, {"offset": 100}):
        filtered = read_collection(ref, value)["data"]
        assert filtered["items"] == []
        assert filtered["collection_actions"][0]["action_ref"] == action_ref
        assert filtered["collection_actions"][0]["input"]["expected_digest"] == "absent"
    assert len(WorkspaceStore().list(collection)) == 1


def test_people_search_combines_local_and_relay_projection_before_pagination_without_external_actions(monkeypatch):
    store = WorkspaceStore()
    store.update_person(person_id="local:one", display_name="Local researcher", summary="Synthetic relationship",
                        aliases=["共同比较"], source_refs=["source://local"],
                        source_versions={"owner.synthetic": "sha256:" + "a" * 64}, expected_digest="absent")
    monkeypatch.setattr("opl_persona.workspace.relay_read", lambda ref, value, paths: {
        "state": "ready", "package_id": "opl-relay", "ref": ref,
        "items": [{"id": "external", "display_name": "共同比较 Researcher", "source_refs": ["source://relay"],
                   "actions": [{"action_ref": "communications.mail.v1#send"}]}]})
    data = read_collection("personal.memory.v1#people", {"query": "共同比较", "offset": 1, "limit": 1})["data"]
    assert data["pagination"] == {"offset": 1, "limit": 1, "total": 2, "has_more": False}
    assert data["items"][0]["id"] == "relay:external"
    assert data["items"][0]["owner_package_id"] == "opl-relay"
    assert data["items"][0]["source_refs"] == ["source://relay"]
    assert data["items"][0]["actions"] == []
    assert not store.path.parent.joinpath("relay").exists()


def test_memory_filters_do_not_change_approved_only_working_context(monkeypatch):
    store = WorkspaceStore()
    for status in ("approved", "candidate", "forgotten"):
        item = store.update_memory(memory_id=f"memory:{status}", title=f"Research {status}", summary=f"Context {status}",
            memory_kind="fact", person_ids=[], context_ids=[], source_refs=[f"source://{status}"],
            source_versions={"owner.synthetic": "sha256:" + "a" * 64}, expected_digest="absent")
        if status != "candidate":
            store.review_memory(memory_id=item["id"], status=status, approval_ref=f"approval://user/{status}", expected_digest=item["digest"])
    monkeypatch.setattr("opl_persona.workspace.relay_read", lambda ref, value, paths: {
        "state": "ready", "package_id": "opl-relay", "ref": ref,
        "items": [{"id": status, "title": f"Relay research {status}", "summary": f"Relay {status}",
                   "status": status, "source_refs": [f"source://relay/{status}"]} for status in ("approved", "candidate", "forgotten")]})
    data = read_collection("personal.memory.v1#memories", {"query": "research", "offset": 2, "limit": 1})["data"]
    assert data["pagination"] == {"offset": 2, "limit": 1, "total": 4, "has_more": True}
    assert data["memory_policy"] == "approved_and_current_sources_only"
    all_items = read_collection("personal.memory.v1#memories", {"status": "all"})["data"]["items"]
    assert len(all_items) == 6
    candidates = read_collection("personal.memory.v1#memories", {"status": "candidate"})["data"]
    assert {item["id"] for item in candidates["items"]} == {"memory:candidate", "relay:candidate"}
    contexts = read_collection("personal.context.v1#contexts", {"query": "科研", "offset": 0, "limit": 1})["data"]
    assert contexts["items"][0]["id"] == "research-writing"
    active = contexts["active_context"]
    assert [item["id"] for item in active["memories"]] == ["memory:approved"]
    assert [item["id"] for item in active["mail_memories"]] == ["relay:approved"]
    assert active["external_write_allowed"] is False
    assert all("candidate" not in ref and "forgotten" not in ref for ref in active["source_refs"])
