import copy
import hashlib
from pathlib import Path

import pytest

from opl_persona.core import (
    build_inbox_capture_proposals,
    build_mail_feedback_proposal,
    build_mail_triage_proposals,
    build_memo_proposals,
    build_obsidian_note_proposals,
    build_publication_proposals,
)
from opl_persona.paths import PersonaPaths
from opl_persona.policy import load_markdown_policies
from opl_persona.approvals import proposal_digest

from relay_v2 import mail_assessment, relay_v2_evidence
from knowledge_inputs import POLICY_BODY, POLICY_ID, POLICY_REF, configure_knowledge_inputs


def sha256(value: str) -> str:
    return f"sha256:{value * 64}"


def test_publication_creates_knowledge_and_website_proposals() -> None:
    result = build_publication_proposals(
        {
            "publication_id": "doi:10.1000/example",
            "title": "A publication",
            "authors": ["Feng Gao"],
            "doi": "10.1000/example",
            "source_refs": ["paper://sha256:abc"],
        }
    )
    assert result["schema_version"] == "opl-persona-proposal.v1"
    assert [item["proposal_kind"] for item in result["proposals"]] == [
        "knowledge.ingest",
        "website.publication",
    ]
    assert all(item["approval"]["external_write_allowed"] is False for item in result["proposals"])


def test_memo_creates_website_and_relay_context_proposals() -> None:
    result = build_memo_proposals(
        {
            "memo_id": "obsidian://vault/memo.md",
            "title": "A technical memo",
            "body": "Evidence-backed memo.",
            "tags": ["OPL"],
            "source_refs": ["obsidian://vault/memo.md"],
        }
    )
    assert [item["target"] for item in result["proposals"]] == [
        "gflab_web.content.post",
        "opl-relay.draft.context",
    ]


def test_inputs_require_provenance() -> None:
    try:
        build_publication_proposals({"publication_id": "p", "title": "t"})
    except ValueError as exc:
        assert "source_ref" in str(exc)
    else:
        raise AssertionError("missing provenance must fail closed")


def _write_policy(tmp_path: Path, monkeypatch) -> Path:
    profile = tmp_path / "profile"
    configure_knowledge_inputs(monkeypatch, profile)
    return profile


def _write_routing_context(profile: Path, monkeypatch) -> None:
    configure_knowledge_inputs(monkeypatch, profile, roles={
        "mail_policy": [POLICY_ID], "identity": ["owner.identity"],
        "team": ["owner.team"], "projects": ["owner.projects"],
    }, bodies={
        POLICY_ID: POLICY_BODY,
        "owner.identity": "# Mail Profile\n\n- owner: Feng Gao\n"
            "- addresses: gaof57@mail.sysu.edu.cn, gaofeng21cn@gmail.com\n",
        "owner.team": "# People\n\n"
            "| Name | Group | Public email |\n"
            "| --- | --- | --- |\n"
            "| Yin-Meng Zhang | Student | ymzhang1997@outlook.com |\n",
        "owner.projects": "# Projects\n\n"
            "## Spectrum00815-26R1\n\n"
            "- title: Integrative Multi-Omics Profiling of Insomnia-Related Molecular Features\n"
            "- actual first author: Yin-Meng Zhang\n"
            "- verified routing address: yinmeng23@mails.jlu.edu.cn\n",
    })


def test_mail_triage_captures_personal_inbox_and_policy_bound_decision(
    monkeypatch, tmp_path: Path
) -> None:
    profile = _write_policy(tmp_path, monkeypatch)
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(profile))
    evidence = relay_v2_evidence()
    email_ref = evidence["source_refs"][0]
    result = build_mail_triage_proposals(
        {
            "relay_evidence": evidence,
            "assessment": mail_assessment(evidence),
        }
    )

    capture, triage = result["proposals"]
    assert capture["proposal_kind"] == "personal.inbox.v1.capture"
    assert capture["target"] == "personal.inbox.v1"
    assert capture["payload"]["source_refs"] == [email_ref]
    assert triage["proposal_kind"] == "mail.triage"
    assert triage["source_refs"] == [email_ref]
    assert triage["policy_refs"] == [POLICY_REF]
    assert triage["policy_digest"] == load_markdown_policies(workspace=profile).digest
    assert triage["policy_digest"] != evidence["policy"]["policy_digest"]
    assert triage["relay_policy_digest"] == evidence["policy"]["policy_digest"]
    assert triage["relay_evidence_schema"] == evidence["schema_version"]
    assert triage["payload"]["email_ref"] == email_ref
    assert triage["payload"]["classification"] == "needs_user_reply"
    assert triage["payload"]["priority"] == "high"
    assert triage["payload"]["to"] == [{"email": "gaof57@mail.sysu.edu.cn", "name": "Feng Gao"}]
    assert all(item["approval"]["external_write_allowed"] is False for item in result["proposals"])


def test_mail_proposal_binds_exact_policy_and_context_source_revisions(monkeypatch, tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    identity = "# Identity\n\n- addresses: gaof57@mail.sysu.edu.cn\n"
    bodies = {POLICY_ID: POLICY_BODY, "owner.identity": identity}
    configure_knowledge_inputs(monkeypatch, profile, roles={
        "mail_policy": [POLICY_ID], "identity": ["owner.identity"],
    }, bodies=bodies)
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(profile))
    evidence = relay_v2_evidence()
    triage = build_mail_triage_proposals({
        "relay_evidence": evidence, "assessment": mail_assessment(evidence),
    })["proposals"][1]

    for field, identifier in (("policy_source_versions", POLICY_ID),
                              ("context_source_versions", "owner.identity")):
        revision = "sha256:" + hashlib.sha256(bodies[identifier].encode("utf-8")).hexdigest()
        assert triage[field] == {identifier: revision}
        changed = copy.deepcopy(triage)
        changed[field][identifier] = "sha256:" + "f" * 64
        assert proposal_digest(changed) != proposal_digest(triage)
    assert triage["payload"]["source_versions"] == {
        identifier: "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()
        for identifier, body in bodies.items()
    }


def test_mail_proposal_rejects_one_source_read_at_conflicting_revisions(monkeypatch, tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    configure_knowledge_inputs(monkeypatch, profile, roles={
        "mail_policy": [POLICY_ID], "identity": [POLICY_ID],
    })
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(profile))
    bodies = iter([POLICY_BODY, "# Updated rules and identity\n- addresses: owner@example.com\n"])

    def changing_source(identifier, paths):
        body = next(bodies)
        return {"knowledge_id": identifier, "source_ref": POLICY_REF, "content": body,
                "sha256": "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()}

    monkeypatch.setattr("opl_persona.policy.read_knowledge_source", changing_source)
    evidence = relay_v2_evidence()
    with pytest.raises(ValueError, match="conflicting source revisions"):
        build_mail_triage_proposals({
            "relay_evidence": evidence, "assessment": mail_assessment(evidence),
        })


@pytest.mark.parametrize(
    ("cc", "expected_action"),
    [
        ("", "forward_to_first_author"),
        ("Yin-Meng Zhang <yinmeng23@mails.jlu.edu.cn>", "notify_user_with_follow_up"),
    ],
)
def test_mail_triage_resolves_first_author_routing_from_profile_context(
    monkeypatch,
    tmp_path: Path,
    cc: str,
    expected_action: str,
) -> None:
    profile = _write_policy(tmp_path, monkeypatch)
    _write_routing_context(profile, monkeypatch)
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(profile))
    evidence = relay_v2_evidence(
        subject="Spectrum00815-26R1 production query",
        body="Please answer the Figure 1 licensing query.",
        cc=cc,
    )

    triage = build_mail_triage_proposals({
        "relay_evidence": evidence,
        "assessment": mail_assessment(evidence, recommended_action=expected_action),
    })["proposals"][1]

    assert triage["manuscript_alias"] == "Spectrum00815-26R1"
    assert triage["context_digest"].startswith("sha256:")
    assert triage["payload"]["recommended_action"] == expected_action
    assert triage["payload"]["actual_first_author"] == {
        "name": "Yin-Meng Zhang",
        "email": "yinmeng23@mails.jlu.edu.cn",
    }
    if cc:
        assert triage["payload"]["forward_to"] is None
        assert triage["payload"]["notification"]["required"] is True
        assert triage["payload"]["follow_up_by"]["email"] == "yinmeng23@mails.jlu.edu.cn"
    else:
        assert triage["payload"]["is_unique_recipient"] is True
        assert triage["payload"]["forward_to"]["email"] == "yinmeng23@mails.jlu.edu.cn"


@pytest.mark.parametrize(
    "mutate, message",
    [
        (
            lambda evidence: evidence.__setitem__("schema_version", "opl-relay-mail-triage-evidence.v1"),
            "schema_version",
        ),
        (
            lambda evidence: evidence["policy"].__setitem__("policy_digest", sha256("f")),
            "policy_digest",
        ),
        (
            lambda evidence: evidence["risk"].__setitem__("external_write_allowed", True),
            "forbid external writes",
        ),
        (
            lambda evidence: evidence["mail"]["routing_facts"].__setitem__("recipient_count", 2),
            "recipient_count",
        ),
    ],
)
def test_mail_triage_fails_closed_for_invalid_relay_v2_bridge(
    monkeypatch, tmp_path: Path, mutate, message: str
) -> None:
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(_write_policy(tmp_path, monkeypatch)))
    evidence = relay_v2_evidence()
    mutate(evidence)
    with pytest.raises(ValueError, match=message):
        build_mail_triage_proposals({"relay_evidence": evidence, "assessment": mail_assessment(evidence)})


def test_mail_triage_rejects_scattered_headers_and_external_digest(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(_write_policy(tmp_path, monkeypatch)))
    with pytest.raises(ValueError, match="relay_evidence and assessment inputs"):
        build_mail_triage_proposals(
            {
                "email_ref": "email-store://sysu/INBOX/123/0123456789abcdef",
                "policy_digest": sha256("a"),
            }
        )


def test_mail_triage_fails_closed_without_knowledge_inputs(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(tmp_path / "empty-profile"))
    with pytest.raises(FileNotFoundError, match="knowledge inputs are not configured"):
        evidence = relay_v2_evidence()
        build_mail_triage_proposals({"relay_evidence": evidence, "assessment": mail_assessment(evidence)})


def test_mail_triage_uses_evidence_bound_assessment_not_subject_keywords(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(_write_policy(tmp_path, monkeypatch)))
    evidence = relay_v2_evidence(subject="Newsletter about a manuscript deadline")
    assessment = mail_assessment(
        evidence,
        classification="needs_user_reply",
        priority="highest",
        rationale="The message asks the owner to decide on a manuscript deadline.",
    )
    triage = build_mail_triage_proposals({
        "relay_evidence": evidence, "assessment": assessment,
    })["proposals"][1]
    assert triage["payload"]["classification"] == "needs_user_reply"
    assert triage["payload"]["priority"] == "highest"
    assert triage["payload"]["rationale"] == assessment["rationale"]


def test_mail_triage_rejects_assessment_for_another_message(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(_write_policy(tmp_path, monkeypatch)))
    evidence = relay_v2_evidence()
    assessment = mail_assessment(evidence, email_ref="email-store://sysu/INBOX/456/0123456789abcdef")
    with pytest.raises(ValueError, match="assessment.email_ref"):
        build_mail_triage_proposals({"relay_evidence": evidence, "assessment": assessment})


def test_generic_inbox_capture_is_evidence_backed_and_review_gated() -> None:
    result = build_inbox_capture_proposals(
        {
            "capture_id": "knowledge://memo/1",
            "item_kind": "knowledge",
            "title": "New technical memo",
            "summary": "A memo ready for review.",
            "source_refs": ["obsidian://vault/memos/new.md"],
        }
    )

    proposal = result["proposals"][0]
    assert proposal["target"] == "personal.inbox.v1"
    assert proposal["operation"] == "capture"
    assert proposal["approval"]["external_write_allowed"] is False


def test_obsidian_note_proposal_has_exact_precondition_and_forbids_apply() -> None:
    result = build_obsidian_note_proposals(
        {
            "operation": "update",
            "target_path": "Knowledge/triage-policy.md",
            "frontmatter": {"title": "Triage policy"},
            "body": "# Triage policy\n\nUse evidence.",
            "links": ["[[Mail triage]]"],
            "tags": ["policy", "mail"],
            "evidence_refs": ["email-store://account/inbox/123"],
            "expected_digest": sha256("c"),
        }
    )

    proposal = result["proposals"][0]
    assert proposal["proposal_kind"] == "knowledge.obsidian.note.v1"
    assert proposal["target"] == "knowledge.obsidian.note.v1"
    assert proposal["operation"] == "update"
    assert proposal["target_path"] == "Knowledge/triage-policy.md"
    assert proposal["payload"] == {
        "target_path": "Knowledge/triage-policy.md",
        "frontmatter": {"title": "Triage policy"},
        "body": "# Triage policy\n\nUse evidence.",
        "links": ["[[Mail triage]]"],
        "tags": ["policy", "mail"],
        "evidence_refs": ["email-store://account/inbox/123"],
        "expected_digest": sha256("c"),
    }
    assert proposal["allowed_outputs"] == ["reviewable_proposal"]
    assert "knowledge.obsidian.note.v1.apply" in proposal["forbidden_outputs"]
    assert proposal["approval"]["external_write_allowed"] is False


@pytest.mark.parametrize(
    "payload, message",
    [
        (
            {
                "operation": "create",
                "target_path": "../outside.md",
                "body": "Body",
                "evidence_refs": ["obsidian://vault/source.md"],
                "expected_digest": "absent",
            },
            "target_path",
        ),
        (
            {
                "operation": "create",
                "target_path": "Knowledge/new.md",
                "body": "Body",
                "evidence_refs": [],
                "expected_digest": "absent",
            },
            "evidence_refs",
        ),
        (
            {
                "operation": "create",
                "target_path": "Knowledge/new.md",
                "body": "Body",
                "evidence_refs": ["obsidian://vault/source.md"],
                "expected_digest": sha256("d"),
            },
            "expected_digest",
        ),
    ],
)
def test_obsidian_note_fails_closed_for_unsafe_target_or_missing_precondition(payload, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        build_obsidian_note_proposals(payload)


def mailx_v1_evidence(
    *,
    account_id: str = "acct-1",
    email_id: str = "msg-42",
    subject: str = "Manuscript revision reminder",
    body: str = "The journal requests an author response.",
    to: list[dict[str, str | None]] | None = None,
    cc: list[dict[str, str | None]] | None = None,
    received_at: str = "2026-11-28T07:00:00Z",
) -> dict:
    body_sha = "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()
    return {
        "schema_version": "opl-mailx-mail-triage-evidence.v1",
        "provider": "mailx",
        "account_id": account_id,
        "email_id": email_id,
        "mail": {
            "subject": subject,
            "from": {"name": "Editor", "address": "editor@example.org"},
            "to": [{"name": "Owner", "address": "owner@example.test"}] if to is None else to,
            "cc": [] if cc is None else cc,
            "received_at": received_at,
            "text": body,
            "body_sha256": body_sha,
        },
    }


def test_mail_triage_supports_mailx_evidence_with_policy_and_routing(monkeypatch, tmp_path: Path) -> None:
    profile = _write_policy(tmp_path, monkeypatch)
    _write_routing_context(profile, monkeypatch)
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(profile))
    evidence = mailx_v1_evidence(
        subject="Spectrum00815-26R1 production query",
        body="Please answer the Figure 1 licensing query.",
        to=[{"name": None, "address": "gaof57@mail.sysu.edu.cn"}],
    )
    email_ref = "mailx://acct-1/msg-42"
    result = build_mail_triage_proposals(
        {
            "mail_evidence": evidence,
            "assessment": mail_assessment(
                {"source_refs": [email_ref]},
                recommended_action="forward_to_first_author",
            ),
        }
    )

    capture, triage = result["proposals"]
    assert capture["proposal_kind"] == "personal.inbox.v1.capture"
    assert capture["payload"]["source_refs"] == [email_ref]
    assert triage["proposal_kind"] == "mail.triage"
    assert triage["source_refs"] == [email_ref]
    assert triage["evidence_provider"] == "mailx"
    assert triage["evidence_schema"] == "opl-mailx-mail-triage-evidence.v1"
    assert triage["content_digest"] == evidence["mail"]["body_sha256"]
    assert triage["policy_digest"] == load_markdown_policies(workspace=profile).digest
    assert triage["payload"]["is_unique_recipient"] is True
    assert triage["payload"]["forward_to"]["email"] == "yinmeng23@mails.jlu.edu.cn"
    assert all(item["approval"]["external_write_allowed"] is False for item in result["proposals"])


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda ev: ev.__setitem__("schema_version", "opl-mailx-mail-triage-evidence.v0"), "schema_version"),
        (lambda ev: ev.__setitem__("provider", "other"), "provider"),
        (lambda ev: ev.__setitem__("account_id", "acct/1"), "account_id"),
        (lambda ev: ev.__setitem__("email_id", "msg 42"), "email_id"),
        (lambda ev: ev["mail"].__setitem__("body_sha256", sha256("f")), "body_sha256"),
        (lambda ev: ev["mail"].__setitem__("received_at", ""), "received_at"),
        (lambda ev: ev.__setitem__("extra", True), "unsupported fields"),
    ],
)
def test_mail_triage_fails_closed_for_invalid_mailx_evidence(
    monkeypatch, tmp_path: Path, mutate, message: str
) -> None:
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(_write_policy(tmp_path, monkeypatch)))
    evidence = mailx_v1_evidence()
    mutate(evidence)
    with pytest.raises(ValueError, match=message):
        build_mail_triage_proposals(
            {
                "mail_evidence": evidence,
                "assessment": mail_assessment({"source_refs": ["mailx://acct-1/msg-42"]}),
            }
        )


def test_mail_triage_rejects_mixed_or_missing_evidence_and_mismatched_ref(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(_write_policy(tmp_path, monkeypatch)))
    relay_ev = relay_v2_evidence()
    mailx_ev = mailx_v1_evidence()
    with pytest.raises(ValueError, match="relay_evidence and assessment inputs"):
        build_mail_triage_proposals({"assessment": mail_assessment(relay_ev)})
    with pytest.raises(ValueError, match="relay_evidence and assessment inputs"):
        build_mail_triage_proposals(
            {
                "relay_evidence": relay_ev,
                "mail_evidence": mailx_ev,
                "assessment": mail_assessment(relay_ev),
            }
        )
    with pytest.raises(ValueError, match="assessment.email_ref"):
        build_mail_triage_proposals(
            {
                "mail_evidence": mailx_ev,
                "assessment": mail_assessment({"source_refs": ["mailx://acct-1/other"]}),
            }
        )


def test_mail_feedback_accepts_mailx_draft_refs(monkeypatch, tmp_path: Path) -> None:
    profile = _write_policy(tmp_path, monkeypatch)
    monkeypatch.setenv("OPL_PROFILE_WORKSPACE", str(profile))
    paths = PersonaPaths.resolve()
    bundle = build_mail_feedback_proposal(
        {
            "disposition": "reuse",
            "draft_ref": "mailx-draft://draft-9?revision=1",
            "draft_fingerprint": sha256("a"),
            "final_ref": "mailx-draft://draft-9?revision=2",
            "final_fingerprint": sha256("b"),
            "note": {
                "target_path": "policies/mail.md",
                "expected_digest": "sha256:" + hashlib.sha256(POLICY_BODY.encode("utf-8")).hexdigest(),
                "body": "# Updated rule\nUse formal greetings.\n",
                "knowledge_writeback": {
                    "knowledge_id": POLICY_ID,
                    "target_scope": {"kind": "topic", "id": "synthetic.mail"},
                    "content_kind": "policy",
                    "proposed_rule_or_mechanism": "Prefer formal greetings",
                    "evidence_class": "synthetic",
                    "review_requirement": "owner review",
                },
            },
        },
        paths,
    )
    assert bundle is not None
    proposal = bundle["proposals"][0]
    assert proposal["proposal_kind"] == "knowledge.obsidian.note.v1"
    assert proposal["source_refs"] == [
        "mailx-draft://draft-9?revision=1",
        "mailx-draft://draft-9?revision=2",
    ]
    assert proposal["approval"]["external_write_allowed"] is False
