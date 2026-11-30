import hashlib
import json
import stat
import subprocess
from pathlib import Path

import pytest

from opl_persona.cli import main as cli_main
from opl_persona.knowledge import (
    accept_source_revision,
    apply_knowledge_writeback,
    list_knowledge_sources,
    propose_knowledge_writeback,
    read_knowledge_source,
    review_knowledge_writeback,
    source_dependencies,
    strip_markdown_frontmatter,
    verify_knowledge_dependencies,
)
from opl_persona.paths import PersonaPaths
from opl_persona.workspace import WORKSPACE_SCHEMA, WorkspaceStore


VERSIONS = {"owner.research.design": "sha256:" + "a" * 64}


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(tmp_path / "profile"))
    return WorkspaceStore()


def create_memory(store, identifier="research-memory", versions=None):
    return store.update_memory(memory_id=identifier, title="Research summary", summary="Private derived summary",
        memory_kind="research", person_ids=[], context_ids=["research-writing"], source_refs=["knowledge://research"],
        source_versions=versions or VERSIONS, expected_digest="absent")


def _seed_registry(workspace: Path, *, knowledge_id: str, content: str, source_status: str = "active",
                   item_status: str = "active", next_review_at: str = "2099-01-01T00:00:00Z",
                   grants_ws: str | None = None, sha_override: str | None = None) -> tuple[Path, str]:
    source = workspace / "shared" / "memory" / "notes"
    source.mkdir(parents=True, exist_ok=True)
    note = source / "research.md"
    note.write_text(content, encoding="utf-8")
    digest = sha_override or ("sha256:" + hashlib.sha256(note.read_bytes()).hexdigest())
    reg_path = workspace / "shared" / "memory" / "sources.json"
    reg_path.write_text(json.dumps({
        "sources": [{
            "source_id": "owner.notes",
            "root": str(source),
            "status": source_status,
            "writable": True,
            "grants": [{"workspace_root": grants_ws or str(workspace), "domains": ["persona"],
                        "write_domains": ["persona"], "scope_ids": ["owner.scope"]}],
        }],
        "items": [{
            "knowledge_id": knowledge_id,
            "status": item_status,
            "scope": {"kind": "topic", "id": "owner.scope"},
            "applicability": {"domains": ["persona"]},
            "body_ref": {"source_id": "owner.notes", "ref": note.name, "sha256": digest},
            "next_review_at": next_review_at,
        }],
    }), encoding="utf-8")
    (workspace / "shared" / "memory" / "knowledge-bindings.json").write_text(json.dumps({
        "registries": [{"registry_ref": str(reg_path), "source_ids": ["owner.notes"], "scope_ids": ["owner.scope"]}]
    }), encoding="utf-8")
    return note, digest


def test_source_read_uses_authorized_binding_and_checks_exact_revision(store):
    content = "# 用户知识\n证据与解释分开。\n"
    note, digest = _seed_registry(store.paths.workspace, knowledge_id="owner.research.design", content=content)
    assert read_knowledge_source("owner.research.design", store.paths) == {
        "knowledge_id": "owner.research.design",
        "sha256": digest,
        "content": content,
        "source_ref": note.name,
    }


@pytest.mark.parametrize("bad_case", [
    {"knowledge_id": "owner.other"},
    {"sha_override": "sha256:" + "0" * 64},
    {"content": ""},
    {"content": "x" * (256 * 1024 + 1)},
    {"source_status": "revoked"},
    {"item_status": "revoked"},
    {"grants_ws": "/tmp/other-workspace"},
])
def test_source_read_rejects_wrong_identity_or_revision_without_exposing_content(store, bad_case):
    content = "private identity body"
    _seed_registry(
        store.paths.workspace,
        knowledge_id=bad_case.get("knowledge_id", "owner.research.design"),
        content=bad_case.get("content", content),
        source_status=bad_case.get("source_status", "active"),
        item_status=bad_case.get("item_status", "active"),
        grants_ws=bad_case.get("grants_ws"),
        sha_override=bad_case.get("sha_override"),
    )
    with pytest.raises(ValueError, match="requires current Framework readback") as error:
        read_knowledge_source("owner.research.design", store.paths)
    assert content not in str(error.value)


def test_framework_verification_checks_bindings_and_digests_without_leaking_body(store):
    _note, digest = _seed_registry(store.paths.workspace, knowledge_id="owner.research.design", content="# Principle\n")
    assert verify_knowledge_dependencies({"owner.research.design": digest}, store.paths) == {"valid": True, "issues": []}
    drifted = verify_knowledge_dependencies({"owner.research.design": "sha256:" + "a" * 64}, store.paths)
    assert drifted == {"valid": False, "issues": ["source_drifted:owner.research.design"]}


def test_verification_rejects_expired_and_revoked_dependencies(store):
    _note, digest = _seed_registry(
        store.paths.workspace,
        knowledge_id="owner.research.design",
        content="# Expired\n",
        next_review_at="2020-01-01T00:00:00Z",
    )
    verdict = verify_knowledge_dependencies({"owner.research.design": digest}, store.paths)
    assert verdict["valid"] is False
    assert "source_expired:owner.research.design" in verdict["issues"]


@pytest.mark.parametrize("value", [None, {}, [], {"../outside": "sha256:" + "a" * 64},
    {"owner.research.design": "latest"}, {"owner.research.design": {"root": "/private"}}])
def test_source_versions_cannot_redirect_to_arbitrary_paths_or_unversioned_content(value):
    with pytest.raises(ValueError):
        source_dependencies(value)


@pytest.mark.parametrize("reason", ["source_revoked", "source_unauthorized", "source_expired", "source_drifted", "source_missing"])
def test_source_change_removes_approved_summary_without_destroying_review_evidence(store, monkeypatch, reason):
    current = {"valid": True, "issues": []}
    monkeypatch.setattr("opl_persona.workspace.verify_knowledge_dependencies", lambda value, paths: dict(current))
    candidate = create_memory(store)
    accepted = store.review_memory(memory_id=candidate["id"], status="approved", approval_ref="review://owner/accepted",
                                  expected_digest=candidate["digest"])
    assert store.context("research-writing")["memories"][0]["summary"] == "Private derived summary"
    original = store.path.read_bytes()
    current.update(valid=False, issues=[reason])
    context = store.context("research-writing")
    assert context["memories"] == []
    assert context["excluded_knowledge"] == [{"id": candidate["id"], "issues": [reason]}]
    projected = store.list("memories")[0]
    assert projected["summary"] == "" and projected["title"] == ""
    assert projected["digest"] == accepted["digest"]
    with pytest.raises(ValueError, match="sources require review"):
        store.review_memory(memory_id=candidate["id"], status="approved", approval_ref="review://owner/retry",
                            expected_digest=accepted["digest"])
    assert store.path.read_bytes() == original


def test_invalid_optional_memory_does_not_hide_other_current_memory(store, monkeypatch):
    invalid = set()
    def verify(value, paths):
        bad = next((identifier for identifier in value if identifier in invalid), None)
        return {"valid": not bad, "issues": ["source_revoked:" + bad] if bad else []}
    monkeypatch.setattr("opl_persona.workspace.verify_knowledge_dependencies", verify)
    for identifier, versions in (("old", VERSIONS), ("current", {"owner.other": "sha256:" + "b" * 64})):
        record = create_memory(store, identifier, versions)
        store.review_memory(memory_id=identifier, status="approved", approval_ref="review://owner/" + identifier,
                            expected_digest=record["digest"])
    invalid.add("owner.research.design")
    assert [item["id"] for item in store.context("research-writing")["memories"]] == ["current"]


def test_people_and_custom_context_are_revalidated_too(store, monkeypatch):
    active = True
    monkeypatch.setattr("opl_persona.workspace.verify_knowledge_dependencies", lambda value, paths:
                        {"valid": active, "issues": [] if active else ["source_expired"]})
    person = store.update_person(person_id="researcher", display_name="Private name", summary="Private profile",
                                aliases=[], source_refs=["knowledge://person"], source_versions=VERSIONS, expected_digest="absent")
    mode = next(item for item in store.list("contexts") if item["id"] == "research-writing")
    store.update_context(context_id=mode["id"], title=mode["title"], summary="Private writing preference",
                         guidance={"tone": "private"}, source_refs=["knowledge://policy"], source_versions=VERSIONS,
                         expected_digest=mode["digest"])
    active = False
    assert store.list("people")[0]["display_name"] == ""
    result = store.context("research-writing")
    assert result["context"]["guidance"] == {}
    assert result["excluded_knowledge"][0]["id"] == "research-writing"
    assert person["id"] == "researcher"


def test_unavailable_framework_excludes_summary_and_cannot_approve_it(store):
    candidate = create_memory(store)
    assert candidate["source_verification"]["valid"] is False
    with pytest.raises(ValueError, match="framework_knowledge_verification_unavailable"):
        store.review_memory(memory_id=candidate["id"], status="approved", approval_ref="review://owner/retry",
                            expected_digest=candidate["digest"])


def test_explicit_migration_preserves_bytes_and_quarantines_unsupported_old_approvals(store):
    old = store._load()
    old["schema_version"] = "opl-persona-workspace.v1"
    old["memories"] = [{"id": "legacy", "title": "Historical title", "summary": "Keep original content",
        "memory_kind": "fact", "person_ids": [], "context_ids": [], "source_refs": ["obsidian://note"],
        "status": "approved", "review": {"approval_ref": "old-review"}}]
    store.path.parent.mkdir(parents=True)
    store.path.write_text(json.dumps(old))
    original = store.path.read_bytes()
    with pytest.raises(ValueError, match="workspace-migrate"):
        store.context()
    migrated = store.migrate_workspace()
    assert Path(migrated["backup_ref"]).read_bytes() == original
    state = json.loads(store.path.read_text())
    assert state["schema_version"] == WORKSPACE_SCHEMA
    assert state["memories"][0]["summary"] == "Keep original content"
    assert state["memories"][0]["status"] == "candidate"
    assert state["memories"][0]["source_versions"] == {}
    assert store.context()["memories"] == []
    assert store.context()["context"]["summary"]
    before_second_migration = store.path.read_bytes()
    assert store.migrate_workspace()["reason"] == "already_current"
    assert store.path.read_bytes() == before_second_migration


@pytest.mark.parametrize("field,value", [
    ("label_i18n", {"zh-CN": "Private role", "en-US": "Academic mail"}),
    ("summary_i18n", {"zh-CN": "Private fact", "en-US": "Relationship-aware academic correspondence"}),
    ("mode", "private-mode"), ("private_note", "Private fact"),
])
def test_modified_default_fields_cannot_bypass_source_review_during_migration(store, monkeypatch, field, value):
    old = store._load()
    old["schema_version"] = "opl-persona-workspace.v1"
    old["contexts"][0][field] = value
    store.path.parent.mkdir(parents=True)
    store.path.write_text(json.dumps(old))
    monkeypatch.setattr("opl_persona.workspace.verify_knowledge_dependencies", lambda value, paths:
                        {"valid": False, "issues": ["missing_source_versions"]})
    store.migrate_workspace()
    item = json.loads(store.path.read_text())["contexts"][0]
    assert item["knowledge_origin"] == "derived"
    assert item["migration_review_required"] is True
    assert item[field] == value
    assert store.context()["context"]["guidance"] == {}
    assert store.context()["excluded_knowledge"][0]["id"] == item["id"]


def test_symlink_body_escaping_source_root_is_rejected(store):
    note, digest = _seed_registry(store.paths.workspace, knowledge_id="owner.test", content="# Synthetic\n")
    outside = store.paths.workspace / "outside.md"
    outside.write_text("# Outside\n", encoding="utf-8")
    note.unlink()
    note.symlink_to(outside)
    with pytest.raises(ValueError, match="requires current Framework readback"):
        read_knowledge_source("owner.test", store.paths)
    assert verify_knowledge_dependencies({"owner.test": digest}, store.paths)["valid"] is False


def test_canonical_frontmatter_decoupling_preserves_verification_and_catches_body_edits(store):
    body = "# Research principle\nEvidence precedes interpretation.\n"
    note, digest = _seed_registry(store.paths.workspace, knowledge_id="owner.research.design", content=body)
    fm_v1 = "---\nrole: principle\ndomain: academic\naliases:\n- ResearchP\n---\n\n"
    note.write_text(fm_v1 + body, encoding="utf-8")

    readback = read_knowledge_source("owner.research.design", store.paths)
    assert readback["sha256"] == digest
    assert readback["content"] == body
    assert verify_knowledge_dependencies({"owner.research.design": digest}, store.paths) == {"valid": True, "issues": []}

    fm_v2 = "---\nrole: principle\ndomain: academic\nstatus: active\naliases:\n- ResearchP\n- RP2\n---\n\n"
    note.write_text(fm_v2 + body, encoding="utf-8")
    assert verify_knowledge_dependencies({"owner.research.design": digest}, store.paths) == {"valid": True, "issues": []}

    note.write_text(fm_v2 + body + "Edited line.\n", encoding="utf-8")
    assert verify_knowledge_dependencies({"owner.research.design": digest}, store.paths) == {
        "valid": False,
        "issues": ["source_drifted:owner.research.design"],
    }
    with pytest.raises(ValueError, match="requires current Framework readback"):
        read_knowledge_source("owner.research.design", store.paths)


@pytest.mark.parametrize("malformed", [
    b"---\nrole: principle\n# unclosed block\n",
    b"---\nplain text line without key\n---\n\nBody\n",
    b"---\nrole: principle\npadding: " + (b"x" * 9000) + b"\n---\n\nBody\n",
])
def test_strip_markdown_frontmatter_fails_closed_on_malformed_headers(malformed):
    prefix, body = strip_markdown_frontmatter(malformed)
    assert prefix == b""
    assert body == malformed


def test_writeback_preserves_obsidian_frontmatter_and_hashes_canonical_body(store):
    initial_body = "# Policy v1\nOld rule.\n"
    note, _ = _seed_registry(store.paths.workspace, knowledge_id="owner.research.design", content=initial_body)
    frontmatter = "---\nrole: policy\ndomain: academic\naliases:\n- MyPolicy\n---\n\n"
    note.write_text(frontmatter + initial_body, encoding="utf-8")

    proposal = propose_knowledge_writeback(
        "owner.research.design",
        store.paths,
        b"# Policy v2\nUpdated rule.\n",
        source_refs=["review://owner/v2"],
    )
    review_knowledge_writeback(
        store.paths,
        proposal["proposal_id"],
        approval_ref="approval://owner/v2",
        reviewer="owner",
        reviewed_at="2026-11-30T00:00:00Z",
        next_review_at="2027-05-01T00:00:00Z",
    )
    applied = apply_knowledge_writeback(store.paths, proposal["proposal_id"])
    expected_canonical = "sha256:" + hashlib.sha256(b"# Policy v2\nUpdated rule.\n").hexdigest()
    assert applied["sha256"] == expected_canonical
    assert note.read_text(encoding="utf-8") == frontmatter + "# Policy v2\nUpdated rule.\n"
    assert read_knowledge_source("owner.research.design", store.paths)["content"] == "# Policy v2\nUpdated rule.\n"


def test_list_and_accept_source_revision_preserve_overdue_dates_and_enforce_cas(store, capsys):
    body = "# Current principle\n"
    note, _ = _seed_registry(
        store.paths.workspace,
        knowledge_id="owner.research.design",
        content=body,
        next_review_at="2099-01-01T00:00:00Z",
    )
    reg_path = store.paths.workspace / "shared" / "memory" / "sources.json"
    registry = json.loads(reg_path.read_text(encoding="utf-8"))
    overdue_file = note.parent / "state.md"
    overdue_file.write_text("# Overdue state\n", encoding="utf-8")
    registry["items"].append({
        "knowledge_id": "owner.research.state",
        "title": "Overdue state",
        "status": "active",
        "scope": {"kind": "topic", "id": "owner.scope"},
        "content_kind": "state",
        "applicability": {"domains": ["persona"]},
        "body_ref": {
            "source_id": "owner.notes",
            "ref": overdue_file.name,
            "sha256": "sha256:" + hashlib.sha256(overdue_file.read_bytes()).hexdigest(),
        },
        "reviewed_at": "2026-10-01T00:00:00Z",
        "next_review_at": "2026-11-01T00:00:00Z",
    })
    reg_path.write_text(json.dumps(registry), encoding="utf-8")

    # Simulate wikilink body update on owner.research.design alongside Obsidian frontmatter.
    new_body = "# Current principle\nUpdated [[new-target]].\n"
    note.write_text("---\nrole: principle\n---\n\n" + new_body, encoding="utf-8")
    new_canonical_sha = "sha256:" + hashlib.sha256(new_body.encode("utf-8")).hexdigest()

    listing = list_knowledge_sources(store.paths)
    assert listing["knowledge_sources"]["items"] == []
    assert listing["knowledge_sources"]["quality_debt"] == [
        "knowledge_review_overdue:owner.research.state",
        "knowledge_source_drifted:owner.research.design",
    ]

    # Wrong CAS digest is rejected.
    with pytest.raises(ValueError, match="expected_sha256 mismatch"):
        accept_source_revision(
            "owner.research.design",
            store.paths,
            expected_sha256="sha256:" + "0" * 64,
            reviewer="owner",
            review_ref="/tmp/ledger.json",
        )

    assert cli_main([
        "--json", "knowledge", "review-source",
        "--knowledge-id", "owner.research.design",
        "--expected-sha256", new_canonical_sha,
        "--reviewer", "owner",
        "--review-ref", "/tmp/ledger.json",
        "--reviewed-at", "2026-11-30T11:30:00+08:00",
        "--reason", "wikilink update",
    ]) == 0
    review_out = json.loads(capsys.readouterr().out)
    assert review_out["status"] == "source_reviewed"
    assert review_out["after_sha256"] == new_canonical_sha
    assert review_out["next_review_at"] == "2099-01-01T00:00:00Z"
    assert Path(review_out["receipt_path"]).is_file()

    assert cli_main(["--json", "knowledge", "sources"]) == 0
    sources_out = json.loads(capsys.readouterr().out)
    assert [i["knowledge_id"] for i in sources_out["knowledge_sources"]["items"]] == ["owner.research.design"]
    assert sources_out["knowledge_sources"]["quality_debt"] == ["knowledge_review_overdue:owner.research.state"]
