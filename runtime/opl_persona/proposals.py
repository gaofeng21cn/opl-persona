"""Persistent, digest-bound proposal review and narrowly scoped owner apply."""

from __future__ import annotations

import copy
import json
from typing import Any

from .approvals import APPROVAL_SCHEMA_VERSION, approve_proposal, proposal_digest
from .bindings import binding_file_root, list_resource_bindings, load_resource_binding
from .inbox import InboxStore
from .knowledge import (verify_knowledge_dependencies, read_knowledge_source,
                        propose_knowledge_writeback, review_knowledge_writeback, apply_knowledge_writeback,
                        resolve_knowledge_target, register_knowledge_source)
from .obsidian_apply import (
    _digest_bytes,
    _proposal_identity,
    _resolve_target,
    apply_approved_obsidian_note,
    render_obsidian_note,
)
from .paths import PersonaPaths
from .workspace import atomic_json, now, refs, text, workspace_lock


STORE_SCHEMA = "opl-persona-proposal-store.v1"


class ProposalStore:
    def __init__(self, paths: PersonaPaths | None = None) -> None:
        self.paths = paths or PersonaPaths.resolve()
        self.path = self.paths.data_root / "proposals.json"

    def _registered_target(self, item: dict[str, Any], binding: Any) -> dict[str, Any]:
        root = binding_file_root(binding, provider_id=binding.provider_id,
            capability_ids={"knowledge.obsidian.v1", "knowledge.documents.v1"}, required_scope="notes.write")
        target = _resolve_target(root, item["proposal"]["payload"]["target_path"])
        identity = resolve_knowledge_target(target, self.paths)
        knowledge = item["proposal"]["payload"].get("knowledge_writeback")
        registration = item["proposal"]["payload"].get("knowledge_registration")
        if identity["registered"] and registration and item.get("body_receipt"):
            if identity.get("knowledge_id") != registration["item"].get("knowledge_id"):
                raise ValueError("registered target differs from the retained create receipt")
        elif identity["registered"]:
            if not knowledge or knowledge["knowledge_id"] != identity.get("knowledge_id"):
                raise ValueError("registered knowledge must use its exact Framework knowledge_writeback identity")
            if identity.get("authorized") is not True:
                raise ValueError("registered knowledge target is not authorized")
        elif knowledge and not registration:
            raise ValueError("knowledge_writeback does not identify the selected binding target")
        return identity

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"schema_version": STORE_SCHEMA, "items": []}
        value = json.loads(self.path.read_text(encoding="utf-8"))
        if (not isinstance(value, dict) or value.get("schema_version") != STORE_SCHEMA
                or not isinstance(value.get("items"), list)):
            raise ValueError("invalid Persona proposal store")
        for item in value["items"]:
            if not isinstance(item, dict) or not isinstance(item.get("proposal"), dict):
                raise ValueError("invalid persisted proposal")
            if item.get("proposal_digest") != proposal_digest(item["proposal"]):
                raise ValueError("persisted proposal digest mismatch")
        return value

    @staticmethod
    def _item(state: dict[str, Any], proposal_id: str, expected_digest: str | None = None) -> dict[str, Any]:
        item = next((item for item in state["items"] if item["id"] == proposal_id), None)
        if item is None:
            raise ValueError("unknown proposal_id")
        if expected_digest is not None and item["proposal_digest"] != expected_digest:
            raise ValueError("expected_digest does not match current proposal")
        return item

    def list(self) -> list[dict[str, Any]]:
        with workspace_lock(self.paths):
            items = self._load()["items"]
        return [self._projection(item) for item in items]

    def inspect(self, proposal_id: str) -> dict[str, Any]:
        with workspace_lock(self.paths):
            item = self._item(self._load(), proposal_id)
        return self._projection(item)

    def _source_verification(self, item: dict[str, Any]) -> dict[str, Any] | None:
        proposal = item["proposal"]
        versions = proposal["payload"].get("source_versions")
        if versions is None and proposal.get("proposal_kind") != "mail.triage":
            return None
        return verify_knowledge_dependencies(versions, self.paths)

    def _projection(self, item: dict[str, Any]) -> dict[str, Any]:
        result = copy.deepcopy(item)
        verification = self._source_verification(item)
        if verification is not None:
            result["source_verification"] = verification
        return result

    def preview(self, item: dict[str, Any]) -> dict[str, Any]:
        """Project review content without persisting source text or granting writes."""
        proposal = item["proposal"]
        payload = proposal["payload"]
        body = next((payload[key] for key in ("body", "body_context", "summary", "abstract")
                     if isinstance(payload.get(key), str) and payload[key].strip()), None)
        preview = {
            "title": item["title"], "target": proposal.get("target_path") or proposal["target"],
            "body": body or json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2),
            "before": None, "after": copy.deepcopy(payload), "evidence_refs": list(item["source_refs"]),
        }
        if proposal["proposal_kind"] == "knowledge.obsidian.note.v1":
            try:
                validated = _proposal_identity(proposal)
                preview["after"] = render_obsidian_note(validated).decode("utf-8")
                preview["before"] = self._obsidian_before(item, validated)
            except (OSError, ValueError, KeyError):
                preview["after"] = None
        return preview

    def _obsidian_before(self, item: dict[str, Any], payload: dict[str, Any]) -> str | None:
        if item["proposal"]["operation"] != "update":
            return None
        try:
            bindings = {identifier: binding for identifier, binding in list_resource_bindings(self.paths.workspace).items()
                        if binding.provider_id in {"obsidian", "markdown"} and binding.capability_id in {
                            "knowledge.obsidian.v1", "knowledge.documents.v1"}}
            authorization = item.get("external_approval")
            if isinstance(authorization, dict):
                binding = bindings.get(authorization.get("binding_id"))
                if binding is None or any(authorization.get(key) != expected for key, expected in {
                    "proposal_id": item["id"], "proposal_digest": item["proposal_digest"],
                    "provider_id": binding.provider_id, "capability_id": binding.capability_id,
                    "resource_ref": binding.resource_ref,
                }.items()):
                    return None
            elif len(bindings) == 1:
                binding = next(iter(bindings.values()))
            else:
                return None
            root = binding_file_root(binding, provider_id=binding.provider_id, capability_ids={
                "knowledge.obsidian.v1", "knowledge.documents.v1"}, required_scope="notes.read")
            target = _resolve_target(root, payload["target_path"])
            if not target.is_file():
                return None
            content = target.read_bytes()
            # A changed authority is not the proposal's known before-state.
            if _digest_bytes(content) != payload["expected_digest"]:
                return None
            return content.decode("utf-8")
        except (OSError, ValueError, KeyError):
            return None

    def persist_bundle(self, bundle: dict[str, Any]) -> dict[str, Any]:
        proposals = bundle.get("proposals")
        if not isinstance(proposals, list) or not proposals:
            raise ValueError("bundle must contain proposals")
        prepared = []
        for proposal in proposals:
            if not isinstance(proposal, dict) or proposal.get("schema_version") != "opl-persona-proposal.v1":
                raise ValueError("invalid proposal schema")
            identifier = text(proposal.get("proposal_id"), "proposal_id", 2048)
            source_refs = refs(proposal.get("source_refs"))
            approval = proposal.get("approval")
            if not isinstance(approval, dict) or approval != {"status": "pending", "required": True, "external_write_allowed": False}:
                raise ValueError("new proposals must be pending with no external write authority")
            payload = proposal.get("payload")
            if not isinstance(payload, dict):
                raise ValueError("proposal payload must be an object")
            framework_proposal = None
            if proposal["proposal_kind"] == "knowledge.obsidian.note.v1" and payload.get("knowledge_writeback"):
                with workspace_lock(self.paths):
                    previous = next((item for item in self._load()["items"] if item["id"] == identifier
                        and item["proposal_digest"] == proposal_digest(proposal)), None)
                if previous is not None:
                    framework_proposal = previous.get("framework_proposal")
                else:
                    knowledge = dict(payload["knowledge_writeback"])
                    knowledge_id = knowledge.pop("knowledge_id")
                    source = read_knowledge_source(knowledge_id, self.paths)
                    if source["sha256"] != payload["expected_digest"]:
                        raise ValueError("knowledge writeback expected_digest differs from the accepted source")
                    framework_proposal = propose_knowledge_writeback(knowledge_id, self.paths,
                        render_obsidian_note(_proposal_identity(proposal)), source_refs=source_refs, **knowledge)
            title = payload.get("title") or proposal.get("target_path") or proposal["proposal_kind"]
            summary = payload.get("summary") or proposal.get("operation", "propose") + " -> " + proposal["target"]
            if proposal["proposal_kind"] == "knowledge.obsidian.note.v1":
                frontmatter = payload.get("frontmatter")
                note_title = frontmatter.get("title") if isinstance(frontmatter, dict) else None
                title = note_title.strip() if isinstance(note_title, str) and note_title.strip() else proposal["target_path"]
                summary = proposal["target_path"]
            prepared.append({"id": identifier, "title": title, "summary": summary, "status": "pending",
                             "source_refs": source_refs, "proposal_digest": proposal_digest(proposal),
                             "proposal": copy.deepcopy(proposal), "approval": copy.deepcopy(approval),
                             "receipt": None, "created_at": now(), "updated_at": now()})
            if framework_proposal is not None:
                prepared[-1]["framework_proposal"] = framework_proposal
        with workspace_lock(self.paths):
            state = self._load()
            stored = []
            for item in prepared:
                previous = next((old for old in state["items"] if old["id"] == item["id"]), None)
                if previous:
                    if previous["proposal_digest"] != item["proposal_digest"]:
                        # Stable builder IDs can name changed candidates, never changed approvals.
                        if previous["status"] != "pending":
                            raise ValueError("reviewed proposal identity changed; use a new proposal identity")
                        item["created_at"] = previous["created_at"]
                    else:
                        item = previous
                    state["items"] = [old for old in state["items"] if old["id"] != item["id"]]
                state["items"].append(item)
                stored.append(item)
            atomic_json(self.path, state)
            # Inbox staging is local, not a cross-domain permission or an external apply.
            inbox = InboxStore.from_paths(self.paths)
            for item in stored:
                if item["proposal"]["proposal_kind"] == "personal.inbox.v1.capture":
                    if item["status"] == "pending":
                        inbox.capture_proposal(item["proposal"])
            result = copy.deepcopy(bundle)
            result["proposals"] = [copy.deepcopy(item["proposal"]) for item in stored]
            result["stored_items"] = copy.deepcopy(stored)
            return result

    def review(self, *, proposal_id: str, approval_ref: str, expected_digest: str,
               decision: str) -> dict[str, Any]:
        if decision not in {"approved", "rejected"}:
            raise ValueError("unsupported proposal decision")
        approval_ref = text(approval_ref, "approval_ref", 2048)
        if approval_ref.startswith(("proposal://", "persona-proposal://")):
            raise ValueError("approval_ref must identify a user review, not a proposal")
        with workspace_lock(self.paths):
            state = self._load()
            item = self._item(state, proposal_id, expected_digest)
            if decision == "approved":
                verification = self._source_verification(item)
                if verification is not None and not verification["valid"]:
                    raise ValueError("proposal sources require review: " + "; ".join(verification["issues"]))
            if item["status"] != "pending":
                if item["status"] == decision and item["approval"].get("approval_ref") == approval_ref:
                    return copy.deepcopy(item)
                raise ValueError("proposal is already reviewed")
            if decision == "approved":
                item["proposal"] = approve_proposal(item["proposal"], approval_ref=approval_ref)
                item["approval"] = copy.deepcopy(item["proposal"]["approval"])
            else:
                item["approval"] = {"schema_version": APPROVAL_SCHEMA_VERSION, "status": "rejected", "required": True,
                                    "external_write_allowed": False, "approval_ref": approval_ref,
                                    "proposal_id": proposal_id, "proposal_digest": expected_digest}
                item["proposal"]["approval"] = copy.deepcopy(item["approval"])
            item["status"] = decision
            item["updated_at"] = now()
            atomic_json(self.path, state)
            return copy.deepcopy(item)

    def authorize_obsidian(self, *, proposal_id: str, expected_digest: str, binding_id: str,
                           approval_ref: str, confirmation: str,
                           knowledge_review: dict[str, str] | None = None) -> dict[str, Any]:
        if confirmation != "confirmed":
            raise ValueError("external write authorization requires explicit confirmation")
        approval_ref = text(approval_ref, "approval_ref", 2048)
        if approval_ref.startswith(("proposal://", "persona-proposal://")):
            raise ValueError("approval_ref must identify a user approval")
        with workspace_lock(self.paths):
            state = self._load()
            item = self._item(state, proposal_id, expected_digest)
            if item["status"] != "approved" or item["proposal"]["proposal_kind"] != "knowledge.obsidian.note.v1":
                raise ValueError("only an approved Obsidian note can receive external authorization")
            if approval_ref == item["approval"].get("approval_ref"):
                raise ValueError("external approval must be separate from proposal review")
            binding = load_resource_binding(self.paths.workspace, binding_id)
            binding_file_root(binding, provider_id=binding.provider_id, capability_ids={"knowledge.obsidian.v1", "knowledge.documents.v1"},
                              required_scope="notes.write")
            framework = item.get("framework_proposal")
            self._registered_target(item, binding)
            if framework or item["proposal"]["payload"].get("knowledge_registration"):
                if not isinstance(knowledge_review, dict) or not {"reviewer", "reviewed_at", "next_review_at"}.issubset(knowledge_review):
                    raise ValueError("registered knowledge requires explicit reviewer, reviewed_at and next_review_at")
                item["knowledge_review"] = copy.deepcopy(knowledge_review)
            if framework:
                item["framework_review"] = review_knowledge_writeback(self.paths, framework["proposal_id"],
                    approval_ref=approval_ref, **knowledge_review)
            item["external_approval"] = {
                "schema_version": APPROVAL_SCHEMA_VERSION, "status": "approved", "required": True,
                "external_write_allowed": True, "approval_ref": approval_ref, "proposal_id": proposal_id,
                "proposal_digest": expected_digest, "binding_id": binding_id, "provider_id": binding.provider_id,
                "capability_id": binding.capability_id, "resource_ref": binding.resource_ref, "scope": "notes.write",
            }
            item["updated_at"] = now()
            atomic_json(self.path, state)
            return copy.deepcopy(item)

    def apply_obsidian(self, *, proposal_id: str, expected_digest: str, binding_id: str,
                       external_approval: dict[str, Any] | None = None,
                       external_approval_ref: str | None = None) -> dict[str, Any]:
        with workspace_lock(self.paths):
            state = self._load()
            item = self._item(state, proposal_id, expected_digest)
            if item["status"] not in {"approved", "applied"}:
                raise ValueError("proposal must first be approved")
            if (external_approval is None) == (external_approval_ref is None):
                raise ValueError("supply exactly one external_approval or external_approval_ref")
            if external_approval_ref is not None:
                external_approval = item.get("external_approval")
                if not isinstance(external_approval, dict) or external_approval.get("approval_ref") != external_approval_ref:
                    raise ValueError("external_approval_ref does not identify the stored approval")
            if not isinstance(external_approval, dict):
                raise ValueError("external_approval must be an object")
            binding = load_resource_binding(self.paths.workspace, binding_id)
            if (external_approval.get("binding_id") != binding_id
                    or external_approval.get("capability_id") != binding.capability_id
                    or external_approval.get("provider_id") != binding.provider_id
                    or external_approval.get("resource_ref") != binding.resource_ref
                    or external_approval.get("scope") != "notes.write"):
                raise ValueError("external approval must bind the exact Obsidian resource capability and notes.write scope")
            if external_approval.get("approval_ref") == item["approval"].get("approval_ref"):
                raise ValueError("external approval must be separate from proposal review")
            if (external_approval.get("status") != "approved" or external_approval.get("external_write_allowed") is not True
                    or external_approval.get("proposal_id") != proposal_id
                    or external_approval.get("proposal_digest") != expected_digest):
                raise ValueError("external approval must authorize the exact proposal digest")
            if item["status"] == "applied":
                raise ValueError("proposal already applied; inspect its persisted receipt")
            framework = item.get("framework_proposal")
            self._registered_target(item, binding)
            registration = item["proposal"]["payload"].get("knowledge_registration")
            if not framework and registration:
                knowledge_review = item.get("knowledge_review")
                if not isinstance(knowledge_review, dict) or not {"reviewer", "reviewed_at", "next_review_at"}.issubset(knowledge_review):
                    raise ValueError("registered knowledge requires explicit reviewer, reviewed_at and next_review_at")
            if framework:
                receipt = apply_knowledge_writeback(self.paths, framework["proposal_id"])
            else:
                # Persist the body receipt before registration.  A failed or timed-out
                # registration can then reconcile/retry without repeating the create.
                receipt = item.get("body_receipt")
                if receipt is None:
                    receipt = apply_approved_obsidian_note(item["proposal"], external_approval, binding=binding, paths=self.paths)
                    item["body_receipt"] = receipt
                    atomic_json(self.path, state)
                if registration:
                    receipt = receipt | {"knowledge_registration": register_knowledge_source(self.paths, registration,
                        expected_sha256=receipt["readback"]["digest"], approval_ref=external_approval["approval_ref"],
                        review=item["knowledge_review"], expected_body_path=_resolve_target(
                            binding_file_root(binding, provider_id=binding.provider_id,
                                capability_ids={"knowledge.obsidian.v1", "knowledge.documents.v1"}, required_scope="notes.write"),
                            item["proposal"]["payload"]["target_path"]))}
            item["status"] = "applied"
            item["receipt"] = receipt
            item["external_approval"] = copy.deepcopy(external_approval)
            item["updated_at"] = now()
            atomic_json(self.path, state)
            return copy.deepcopy(item)
