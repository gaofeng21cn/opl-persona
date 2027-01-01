"""Consume authorized workspace knowledge reads and validation via OPL v2 bindings & opl_client."""

from __future__ import annotations

from contextlib import contextmanager
import copy
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any
from uuid import uuid4

try:
    from opl_client import OplClientError, connect
except ModuleNotFoundError:  # pragma: no cover - standalone mode without opl_client SDK
    class OplClientError(RuntimeError):
        """Fallback error type when opl_client is unavailable."""

    connect = None  # type: ignore[assignment]

from .paths import PersonaPaths


KNOWLEDGE_DOMAIN = "persona"
MAX_SOURCE_BYTES = 256 * 1024
_MAX_FRONTMATTER_BYTES = 8192
_KNOWLEDGE_ID_RE = re.compile(r"[a-z][a-z0-9._-]*")
_SHA256_RE = re.compile(r"sha256:[a-f0-9]{64}")
_FRONTMATTER_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]+:[ \t]*(?:.*)?$")
_FRONTMATTER_LIST_RE = re.compile(r"^[ \t]*-[ \t]+.*$")
_FRONTMATTER_CONT_RE = re.compile(r"^[ \t]+\S.*$")


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def strip_markdown_frontmatter(data: bytes) -> tuple[bytes, bytes]:
    """Split a bounded, valid leading YAML frontmatter prefix from canonical body bytes.

    Fail closed on malformed, unclosed, oversized, or non-YAML blocks by returning (b"", data).
    """
    first_nl = data.find(b"\n")
    if first_nl == -1 or data[:first_nl].rstrip(b"\r") != b"---":
        return b"", data
    limit = min(len(data), _MAX_FRONTMATTER_BYTES)
    pos = first_nl + 1
    close_after_nl: int | None = None
    lines_raw: list[bytes] = []
    while pos < limit:
        next_nl = data.find(b"\n", pos)
        if next_nl == -1:
            line_end = len(data)
            after = len(data)
        else:
            line_end = next_nl
            after = next_nl + 1
        if after > _MAX_FRONTMATTER_BYTES:
            return b"", data
        raw_line = data[pos:line_end].rstrip(b"\r")
        if raw_line == b"---":
            close_after_nl = after
            break
        lines_raw.append(raw_line)
        pos = after
    if close_after_nl is None:
        return b"", data
    has_key = False
    for raw_line in lines_raw:
        try:
            text_line = raw_line.decode("utf-8")
        except UnicodeDecodeError:
            return b"", data
        stripped = text_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _FRONTMATTER_KEY_RE.match(text_line):
            has_key = True
        elif has_key and (_FRONTMATTER_LIST_RE.match(text_line) or _FRONTMATTER_CONT_RE.match(text_line)):
            continue
        else:
            return b"", data
    if not has_key:
        return b"", data
    body_start = close_after_nl
    if data[body_start:body_start + 2] == b"\r\n":
        body_start += 2
    elif data[body_start:body_start + 1] == b"\n":
        body_start += 1
    return data[:body_start], data[body_start:]


def _canonical_body(data: bytes) -> tuple[bytes, bytes, str]:
    prefix, canonical = strip_markdown_frontmatter(data)
    body = canonical if prefix else data
    return prefix, body, _sha256_bytes(body)


def _verify_body_bytes(raw_bytes: bytes, expected_sha: object) -> tuple[bytes, str] | None:
    if not isinstance(expected_sha, str) or not _SHA256_RE.fullmatch(expected_sha):
        return None
    if _sha256_bytes(raw_bytes) == expected_sha:
        return raw_bytes, expected_sha
    prefix, canonical_body = strip_markdown_frontmatter(raw_bytes)
    if prefix and _sha256_bytes(canonical_body) == expected_sha:
        return canonical_body, expected_sha
    return None


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _bindings_path(paths: PersonaPaths) -> Path:
    return _bindings_path_for(paths.workspace)


def _bindings_path_for(workspace_root: Path) -> Path:
    return workspace_root / "shared/memory/knowledge-bindings.json"


def _load_bindings(paths: PersonaPaths) -> list[dict[str, Any]]:
    return _load_bindings_for(paths.workspace)


def _load_bindings_for(workspace_root: Path) -> list[dict[str, Any]]:
    bpath = _bindings_path_for(workspace_root)
    if not bpath.is_file():
        raise FileNotFoundError("knowledge_bindings_unavailable")
    payload = json.loads(bpath.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("registries"), list):
        raise ValueError("invalid knowledge-bindings.json")
    return [r for r in payload["registries"] if isinstance(r, dict)]


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _resolve_registry_ref(paths: PersonaPaths, ref: str) -> Path:
    return _resolve_registry_ref_for(paths.workspace, ref)


def _resolve_registry_ref_for(workspace_root: Path, ref: str) -> Path:
    # Shared cross-workspace registries are an intentional contract (paths.py);
    # do not restrict resolved registry paths to workspace_root.
    candidate = Path(ref)
    if not candidate.is_absolute():
        candidate = workspace_root / candidate
    return candidate.resolve(strict=True)


def _find_source_grant(
    source: dict[str, Any],
    paths: PersonaPaths | None,
    scope_id: str | None,
    *,
    require_write: bool = False,
    domain: str | None = KNOWLEDGE_DOMAIN,
    workspace_root: Path | None = None,
) -> bool:
    if workspace_root is None:
        if paths is None:
            raise ValueError("workspace_root or paths is required")
        workspace_root = paths.workspace
    ws_resolved = workspace_root.resolve(strict=False)
    for grant in source.get("grants", []):
        if not isinstance(grant, dict):
            continue
        grant_ws = grant.get("workspace_root")
        if not isinstance(grant_ws, str) or Path(grant_ws).resolve(strict=False) != ws_resolved:
            continue
        domains = grant.get("write_domains" if require_write else "domains", [])
        if not isinstance(domains, list) or not domains:
            continue
        if domain is not None and domain not in domains:
            continue
        scope_ids = grant.get("scope_ids")
        if scope_id and isinstance(scope_ids, list) and scope_id not in scope_ids:
            continue
        return True
    return False


def _resolve_body_path(source: dict[str, Any], body_ref: dict[str, Any]) -> Path:
    root_raw = source.get("root")
    ref_raw = body_ref.get("ref")
    if not isinstance(root_raw, str) or not isinstance(ref_raw, str) or not ref_raw:
        raise ValueError("invalid source body_ref")
    root = Path(root_raw).resolve(strict=True)
    target = (root / ref_raw).resolve(strict=True)
    if not target.is_relative_to(root) or not target.is_file():
        raise ValueError("body_ref escapes source root or is missing")
    return target


def _validate_item_entry(
    reg_entry: dict[str, Any],
    sources: dict[Any, dict[str, Any]],
    item: dict[str, Any],
    *,
    workspace_root: Path,
    domain: str | None,
    require_write: bool,
    now_dt: datetime,
    verify_digest: bool = True,
) -> tuple[dict[str, Any], Path, str, bytes]:
    knowledge_id = str(item.get("knowledge_id", ""))
    if item.get("status") != "active":
        raise ValueError(f"source_revoked:{knowledge_id}")
    app = item.get("applicability", {})
    if domain is not None and isinstance(app, dict) and app.get("domains") and domain not in app["domains"]:
        raise ValueError(f"source_unauthorized:{knowledge_id}")
    body_ref = item.get("body_ref")
    if not isinstance(body_ref, dict):
        raise ValueError(f"source_missing:{knowledge_id}")
    source_id = body_ref.get("source_id")
    source = sources.get(source_id)
    if not source:
        raise ValueError(f"source_missing:{knowledge_id}")
    if source.get("status") != "active":
        raise ValueError(f"source_revoked:{knowledge_id}")
    allowed_sources = reg_entry.get("source_ids")
    if isinstance(allowed_sources, list) and source_id not in allowed_sources:
        raise ValueError(f"source_unauthorized:{knowledge_id}")
    scope = item.get("scope", {})
    scope_id = scope.get("id") if isinstance(scope, dict) else None
    allowed_scopes = reg_entry.get("scope_ids")
    if scope_id and isinstance(allowed_scopes, list) and scope_id not in allowed_scopes:
        raise ValueError(f"source_unauthorized:{knowledge_id}")
    if not _find_source_grant(
        source,
        None,
        scope_id,
        require_write=require_write,
        domain=domain,
        workspace_root=workspace_root,
    ):
        raise ValueError(f"source_unauthorized:{knowledge_id}")
    if require_write and source.get("writable") is not True:
        raise ValueError(f"source_readonly:{knowledge_id}")
    body_path = _resolve_body_path(source, body_ref)
    raw_bytes = body_path.read_bytes()
    verified = _verify_body_bytes(raw_bytes, body_ref.get("sha256"))
    if verified is not None:
        verified_bytes, actual_sha = verified
    else:
        _, verified_bytes, actual_sha = _canonical_body(raw_bytes)
    return source, body_path, actual_sha, verified_bytes


def _lookup_item_with_body(
    knowledge_id: str,
    paths: PersonaPaths,
    *,
    require_write: bool = False,
    domain: str | None = KNOWLEDGE_DOMAIN,
    workspace_root: Path | None = None,
    verify_digest: bool = True,
) -> tuple[Path, dict[str, Any], dict[str, Any], dict[str, Any], Path, str, bytes]:
    target_ws = workspace_root or paths.workspace
    now_dt = datetime.now(timezone.utc)
    for reg_entry in _load_bindings_for(target_ws):
        reg_ref = reg_entry.get("registry_ref")
        if not isinstance(reg_ref, str) or not reg_ref:
            continue
        reg_path = _resolve_registry_ref_for(target_ws, reg_ref)
        registry = json.loads(reg_path.read_text(encoding="utf-8"))
        if not isinstance(registry, dict):
            continue
        sources = {s.get("source_id"): s for s in registry.get("sources", []) if isinstance(s, dict)}
        for item in registry.get("items", []):
            if not isinstance(item, dict) or item.get("knowledge_id") != knowledge_id:
                continue
            source, body_path, actual_sha, verified_bytes = _validate_item_entry(
                reg_entry,
                sources,
                item,
                workspace_root=target_ws,
                domain=domain,
                require_write=require_write,
                now_dt=now_dt,
                verify_digest=verify_digest,
            )
            return reg_path, registry, item, source, body_path, actual_sha, verified_bytes
    if not require_write:
        rel_candidates = [knowledge_id if knowledge_id.endswith(".md") else f"{knowledge_id}.md"]
        for reg_entry in _load_bindings_for(target_ws):
            reg_ref = reg_entry.get("registry_ref")
            if not isinstance(reg_ref, str) or not reg_ref:
                continue
            reg_path = _resolve_registry_ref_for(target_ws, reg_ref)
            registry = json.loads(reg_path.read_text(encoding="utf-8"))
            if not isinstance(registry, dict):
                continue
            allowed_sources = reg_entry.get("source_ids")
            for s in registry.get("sources", []):
                if not isinstance(s, dict) or s.get("status") != "active":
                    continue
                sid = s.get("source_id")
                if isinstance(allowed_sources, list) and sid not in allowed_sources:
                    continue
                if not _find_source_grant(s, None, None, require_write=False, domain=domain, workspace_root=target_ws):
                    continue
                for rel_ref in rel_candidates:
                    try:
                        bp = _resolve_body_path(s, {"ref": rel_ref})
                    except (OSError, ValueError):
                        continue
                    raw_bytes = bp.read_bytes()
                    _, verified_bytes, actual_sha = _canonical_body(raw_bytes)
                    synthetic_item = {"knowledge_id": knowledge_id, "status": "active", "body_ref": {"source_id": sid, "ref": rel_ref, "sha256": actual_sha}}
                    return reg_path, registry, synthetic_item, s, bp, actual_sha, verified_bytes
    raise ValueError(f"source_missing:{knowledge_id}")


def _lookup_item(
    knowledge_id: str,
    paths: PersonaPaths,
    *,
    require_write: bool = False,
) -> tuple[Path, dict[str, Any], dict[str, Any], dict[str, Any], Path, str]:
    reg_path, registry, item, source, body_path, actual_sha, _ = _lookup_item_with_body(
        knowledge_id, paths, require_write=require_write
    )
    return reg_path, registry, item, source, body_path, actual_sha


def _notify_daemon_writeback(
    paths: PersonaPaths,
    method: str,
    params: dict[str, Any],
    *,
    source_info: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Best-effort notification to active opld workspace; aligns RPC parameters without breaking standalone mode."""
    client_connect = connect
    client_error = OplClientError
    if client_connect is None:
        try:
            from opl_client import OplClientError as _SdkError, connect as _sdk_connect
        except ModuleNotFoundError:
            return None
        client_connect = _sdk_connect
        client_error = _SdkError
    elif client_error.__module__ == __name__:
        try:
            from opl_client import OplClientError as _SdkError
            client_error = _SdkError
        except ModuleNotFoundError:
            pass
    try:
        with client_connect() as client:
            listed = client.workspace_list()
            ws_resolved = str(paths.workspace.resolve(strict=False))
            workspaces = listed.get("workspaces", []) if isinstance(listed, dict) else []
            match = next(
                (
                    w for w in workspaces
                    if isinstance(w, dict) and str(Path(str(w.get("root_path", ""))).resolve(strict=False)) == ws_resolved
                ),
                None,
            )
            ws_id: str | None = match.get("workspace_id") if isinstance(match, dict) and isinstance(match.get("workspace_id"), str) else None
            if ws_id is None and paths.workspace.is_dir():
                created = client.call(
                    "workspace.init",
                    {
                        "root_path": ws_resolved,
                        "name": f"Profile · {paths.workspace.name}",
                        "domain_id": KNOWLEDGE_DOMAIN,
                    },
                )
                if isinstance(created, dict) and isinstance(created.get("workspace_id"), str):
                    ws_id = created["workspace_id"]
            if not ws_id:
                return None
            if isinstance(source_info, dict) and source_info.get("source_id") and source_info.get("root_path"):
                sid = str(source_info["source_id"])
                client.call(
                    "workspace.sources.bind",
                    {
                        "workspace_id": ws_id,
                        "source_id": sid,
                        "root_path": str(source_info["root_path"]),
                        "scope": str(source_info.get("scope") or "personal_profile"),
                        "adapter_kind": "obsidian_vault" if "obsidian" in sid.lower() else "local_dir",
                    },
                )
            res = client.call(method, {"workspace_id": ws_id, **params})
            return res if isinstance(res, dict) else {}
    except (OSError, ValueError, client_error):
        return None


def resolve_knowledge_target(target: Path, paths: PersonaPaths) -> dict[str, Any]:
    """Identify registered bodies before allowing the ordinary document adapter."""
    if not _bindings_path(paths).exists():
        return {"registered": False}
    resolved_target = target.resolve(strict=False)
    try:
        for reg_entry in _load_bindings(paths):
            reg_ref = reg_entry.get("registry_ref")
            if not isinstance(reg_ref, str) or not reg_ref:
                continue
            reg_path = _resolve_registry_ref(paths, reg_ref)
            registry = json.loads(reg_path.read_text(encoding="utf-8"))
            sources = {s.get("source_id"): s for s in registry.get("sources", []) if isinstance(s, dict)}
            for item in registry.get("items", []):
                if not isinstance(item, dict):
                    continue
                body_ref = item.get("body_ref")
                if not isinstance(body_ref, dict):
                    continue
                source = sources.get(body_ref.get("source_id"))
                if not source or not isinstance(source.get("root"), str) or not isinstance(body_ref.get("ref"), str):
                    continue
                candidate = (Path(source["root"]).resolve(strict=False) / body_ref["ref"]).resolve(strict=False)
                if candidate == resolved_target:
                    scope = item.get("scope", {})
                    scope_id = scope.get("id") if isinstance(scope, dict) else None
                    authorized = (
                        item.get("status") == "active"
                        and source.get("status") == "active"
                        and _find_source_grant(source, paths, scope_id, require_write=False)
                    )
                    return {
                        "registered": True,
                        "knowledge_id": item.get("knowledge_id"),
                        "authorized": authorized,
                    }
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("invalid knowledge registry target") from exc
    return {"registered": False}


def _proposals_dir(paths: PersonaPaths) -> Path:
    return paths.workspace / "shared/memory/.knowledge-proposals"


def _writeback_intent_path(paths: PersonaPaths, proposal_id: str) -> Path:
    return _proposals_dir(paths) / f"{proposal_id}.intent.json"


def _load_writeback_intent(intent_path: Path, proposal_id: str) -> dict[str, Any] | None:
    if not intent_path.is_file():
        return None
    try:
        payload = json.loads(intent_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("proposal_id") != proposal_id:
        return None
    return payload


@contextmanager
def _knowledge_state_lock(workspace_root: Path):
    lock_dir = workspace_root / "shared/memory"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / ".knowledge-state.lock"
    with lock_path.open("a+b") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def propose_knowledge_writeback(
    knowledge_id: str,
    paths: PersonaPaths,
    replacement: bytes,
    *,
    source_refs: list[str],
    target_scope: dict[str, str] | None = None,
    content_kind: str = "policy",
    proposed_rule_or_mechanism: str = "",
    evidence_class: str = "persona-derived",
    review_requirement: str = "owner review required",
) -> dict[str, Any]:
    if not source_refs or not replacement:
        raise ValueError("knowledge writeback requires source_refs and a non-empty replacement")
    with _knowledge_state_lock(paths.workspace):
        reg_path, _registry, item, source, body_path, current_sha = _lookup_item(
            knowledge_id, paths, require_write=True
        )
        body_ref = item.get("body_ref") if isinstance(item.get("body_ref"), dict) else {}
        source_id = str(body_ref.get("source_id") or source.get("source_id") or "")
        source_root = str(source.get("root") or body_path.parent)
        target_rel = str(body_ref.get("ref") or body_path.name)
        proposal_id = f"kwb-{uuid4().hex[:12]}"
        proposal_record: dict[str, Any] = {
            "proposal_id": proposal_id,
            "knowledge_id": knowledge_id,
            "source_id": source_id,
            "target_path": target_rel,
            "registry_path": str(reg_path),
            "body_path": str(body_path),
            "expected_sha256": current_sha,
            "replacement_utf8": replacement.decode("utf-8"),
            "replacement_sha256": _sha256_bytes(replacement),
            "source_refs": source_refs,
            "target_scope": target_scope or item.get("scope") or {"kind": "topic", "id": knowledge_id},
            "content_kind": content_kind,
            "proposed_rule_or_mechanism": proposed_rule_or_mechanism or f"Persona update for {knowledge_id}",
            "evidence_class": evidence_class,
            "review_requirement": review_requirement,
            "status": "proposed",
            "review": None,
        }
        proposal_file = _proposals_dir(paths) / f"{proposal_id}.json"
        _atomic_write_json(proposal_file, proposal_record)
    if source_id and target_rel:
        daemon_res = _notify_daemon_writeback(
            paths,
            "workspace.writeback.propose",
            {
                "source_id": source_id,
                "target_path": target_rel,
                "content": proposal_record["replacement_utf8"],
            },
            source_info={
                "source_id": source_id,
                "root_path": source_root,
                "scope": "personal_profile",
            },
        )
        if isinstance(daemon_res, dict) and isinstance(daemon_res.get("proposal_id"), str):
            with _knowledge_state_lock(paths.workspace):
                latest = json.loads(proposal_file.read_text(encoding="utf-8"))
                latest["daemon_proposal_id"] = daemon_res["proposal_id"]
                _atomic_write_json(proposal_file, latest)
    return {
        "proposal_id": proposal_id,
        "knowledge_id": knowledge_id,
        "status": "proposed",
        "expected_sha256": current_sha,
    }


def review_knowledge_writeback(
    paths: PersonaPaths,
    proposal_id: str,
    *,
    approval_ref: str,
    reviewer: str,
    reviewed_at: str,
    next_review_at: str,
    decision: str = "accepted",
) -> dict[str, Any]:
    if decision not in {"accepted", "rejected"}:
        raise ValueError("unsupported knowledge review decision")
    proposal_path = _proposals_dir(paths) / f"{proposal_id}.json"
    with _knowledge_state_lock(paths.workspace):
        if not proposal_path.is_file():
            raise ValueError(f"unknown knowledge proposal: {proposal_id}")
        record = json.loads(proposal_path.read_text(encoding="utf-8"))
        current_status = record.get("status")
        if current_status != "proposed":
            raise ValueError(
                f"knowledge proposal {proposal_id} cannot transition from {current_status!r} to {decision!r}; expected 'proposed'"
            )
        record["status"] = decision
        record["review"] = {
            "decision": decision,
            "approval_ref": approval_ref,
            "reviewer": reviewer,
            "reviewed_at": reviewed_at,
            "next_review_at": next_review_at,
        }
        _atomic_write_json(proposal_path, record)
    return {"proposal_id": proposal_id, **record["review"]}


def apply_knowledge_writeback(paths: PersonaPaths, proposal_id: str) -> dict[str, Any]:
    proposal_path = _proposals_dir(paths) / f"{proposal_id}.json"
    intent_path = _writeback_intent_path(paths, proposal_id)
    with _knowledge_state_lock(paths.workspace):
        if not proposal_path.is_file():
            raise ValueError(f"unknown knowledge proposal: {proposal_id}")
        record = json.loads(proposal_path.read_text(encoding="utf-8"))
        review = record.get("review")
        if record.get("status") != "accepted" or not isinstance(review, dict):
            if record.get("status") == "applied":
                intent_path.unlink(missing_ok=True)
            raise ValueError("knowledge writeback must be accepted before apply")
        intent = _load_writeback_intent(intent_path, proposal_id)
        knowledge_id = record["knowledge_id"]
        reg_path, registry, item, source, body_path, current_sha = _lookup_item(
            knowledge_id, paths, require_write=True
        )
        existing_raw = body_path.read_bytes() if body_path.is_file() else b""
        existing_prefix, _ = strip_markdown_frontmatter(existing_raw)
        replacement_bytes = record["replacement_utf8"].encode("utf-8")
        rep_prefix, rep_body = strip_markdown_frontmatter(replacement_bytes)
        canonical_bytes = rep_body if rep_prefix else replacement_bytes
        written_bytes = (existing_prefix + replacement_bytes) if (not rep_prefix and existing_prefix) else replacement_bytes
        new_sha = _sha256_bytes(canonical_bytes)
        expected_sha = (
            intent["expected_sha256"]
            if intent is not None and isinstance(intent.get("expected_sha256"), str)
            else record["expected_sha256"]
        )
        target_sha = (
            intent["replacement_sha256"]
            if intent is not None and isinstance(intent.get("replacement_sha256"), str)
            else new_sha
        )
        matches_expected = current_sha == expected_sha
        matches_replacement = current_sha in {target_sha, record.get("replacement_sha256")}
        if not matches_expected and not matches_replacement:
            raise ValueError("knowledge source changed before writeback apply")
        if intent is not None and isinstance(intent.get("registry_payload"), dict):
            intent_item = next(
                (
                    entry
                    for entry in intent["registry_payload"].get("items", [])
                    if isinstance(entry, dict) and entry.get("knowledge_id") == knowledge_id
                ),
                None,
            )
            if isinstance(intent_item, dict):
                intent_body_ref = intent_item.get("body_ref")
                if isinstance(intent_body_ref, dict) and isinstance(intent_body_ref.get("sha256"), str):
                    target_sha = intent_body_ref["sha256"]
                reviewed_at = intent_item.get("reviewed_at", review["reviewed_at"])
                next_review_at = intent_item.get("next_review_at", review["next_review_at"])
            else:
                reviewed_at = review["reviewed_at"]
                next_review_at = review["next_review_at"]
        else:
            reviewed_at = review["reviewed_at"]
            next_review_at = review["next_review_at"]
        registry_next = copy.deepcopy(registry)
        for next_item in registry_next.get("items", []):
            if isinstance(next_item, dict) and next_item.get("knowledge_id") == knowledge_id:
                next_item["body_ref"]["sha256"] = target_sha
                next_item["reviewed_at"] = reviewed_at
                next_item["next_review_at"] = next_review_at
                break
        # Persist WAL intent before touching body_path so a mid-write crash rolls
        # forward idempotently on retry instead of wedging at status="accepted".
        if (
            intent is None
            or intent.get("expected_sha256") != expected_sha
            or intent.get("replacement_sha256") != target_sha
            or not isinstance(intent.get("registry_payload"), dict)
        ):
            _atomic_write_json(
                intent_path,
                {
                    "proposal_id": proposal_id,
                    "knowledge_id": knowledge_id,
                    "expected_sha256": expected_sha,
                    "replacement_sha256": target_sha,
                    "body_path": str(body_path),
                    "registry_path": str(reg_path),
                    "registry_payload": registry_next,
                },
            )
        if not matches_replacement or (intent is None and existing_raw != written_bytes):
            _atomic_write_bytes(body_path, written_bytes)
        else:
            written_bytes = existing_raw
        if (
            item["body_ref"].get("sha256") != target_sha
            or item.get("reviewed_at") != reviewed_at
            or item.get("next_review_at") != next_review_at
        ):
            item["body_ref"]["sha256"] = target_sha
            item["reviewed_at"] = reviewed_at
            item["next_review_at"] = next_review_at
            _atomic_write_json(reg_path, registry)
        record["status"] = "applied"
        _atomic_write_json(proposal_path, record)
        intent_path.unlink(missing_ok=True)
        body_ref = item.get("body_ref") if isinstance(item.get("body_ref"), dict) else {}
        source_id = str(record.get("source_id") or body_ref.get("source_id") or source.get("source_id") or "")
        source_root = str(source.get("root") or body_path.parent)
        target_rel = str(record.get("target_path") or body_ref.get("ref") or body_path.name)
        daemon_pid = record.get("daemon_proposal_id")
    commit_params: dict[str, Any] = {
        "source_id": source_id,
        "target_path": target_rel,
        "content": written_bytes.decode("utf-8"),
    }
    if isinstance(daemon_pid, str) and daemon_pid:
        commit_params["proposal_id"] = daemon_pid
    if source_id and target_rel:
        commit_res = _notify_daemon_writeback(
            paths,
            "workspace.writeback.commit",
            commit_params,
            source_info={
                "source_id": source_id,
                "root_path": source_root,
                "scope": "personal_profile",
            },
        )
        if isinstance(commit_res, dict) and isinstance(commit_res.get("proposal_id"), str):
            with _knowledge_state_lock(paths.workspace):
                latest = json.loads(proposal_path.read_text(encoding="utf-8"))
                latest["daemon_proposal_id"] = commit_res["proposal_id"]
                _atomic_write_json(proposal_path, latest)
    return {
        "status": "applied",
        "proposal_id": proposal_id,
        "knowledge_id": knowledge_id,
        "sha256": target_sha,
    }


def register_knowledge_source(
    paths: PersonaPaths,
    registration: dict[str, Any],
    *,
    expected_sha256: str,
    approval_ref: str,
    review: dict[str, str],
    expected_body_path: Path,
) -> dict[str, Any]:
    with _knowledge_state_lock(paths.workspace):
        body_bytes = expected_body_path.read_bytes()
        verified = _verify_body_bytes(body_bytes, expected_sha256)
        if verified is None:
            raise ValueError("registered body digest differs from expected_sha256")
        actual_sha = verified[1]
        reg_ref = registration.get("registry_ref")
        if not isinstance(reg_ref, str) or not reg_ref.strip():
            raise ValueError("registration missing registry_ref")
        if ".." in Path(reg_ref).parts:
            raise ValueError("registration registry_ref must not contain '..'")
        reg_path = _resolve_registry_ref(paths, reg_ref)
        if not reg_path.is_file() or reg_path.suffix.casefold() != ".json":
            raise ValueError("registration registry_ref must point to an existing .json file")
        try:
            bindings = _load_bindings(paths)
        except FileNotFoundError as exc:
            raise ValueError("registration registry_ref is not bound in knowledge-bindings.json") from exc
        bound_paths: set[Path] = set()
        for entry in bindings:
            entry_ref = entry.get("registry_ref")
            if isinstance(entry_ref, str) and entry_ref.strip():
                try:
                    bound_paths.add(_resolve_registry_ref(paths, entry_ref))
                except (OSError, ValueError):
                    continue
        if reg_path not in bound_paths:
            raise ValueError("registration registry_ref is not bound in knowledge-bindings.json")
        registry = json.loads(reg_path.read_text(encoding="utf-8"))
        item = dict(registration["item"])
        item["body_ref"] = {**dict(item.get("body_ref", {})), "sha256": actual_sha}
        item["reviewed_at"] = review["reviewed_at"]
        item["next_review_at"] = review["next_review_at"]
        item["status"] = "active"
        item["approval_ref"] = approval_ref
        items = [entry for entry in registry.get("items", []) if entry.get("knowledge_id") != item.get("knowledge_id")]
        items.append(item)
        registry["items"] = items
        _atomic_write_json(reg_path, registry)
        return {"status": "registered", "knowledge_id": item.get("knowledge_id"), "sha256": actual_sha}


def read_knowledge_source(knowledge_id: str, paths: PersonaPaths) -> dict[str, str]:
    """Read one accepted private source through authorized workspace bindings."""
    if not isinstance(knowledge_id, str) or not _KNOWLEDGE_ID_RE.fullmatch(knowledge_id):
        raise ValueError("knowledge_id is invalid")
    try:
        _reg_path, _registry, item, _source, _body_path, actual_sha, body = _lookup_item_with_body(
            knowledge_id, paths
        )
        if not 0 < len(body) <= MAX_SOURCE_BYTES:
            raise ValueError("knowledge source size out of bounds")
        content = body.decode("utf-8")
        source_ref = item["body_ref"].get("ref")
        if not isinstance(source_ref, str) or not source_ref:
            raise ValueError("invalid source_ref")
        return {
            "knowledge_id": knowledge_id,
            "sha256": actual_sha,
            "content": content,
            "source_ref": source_ref,
        }
    except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"knowledge source {knowledge_id} requires current Framework readback") from exc


def list_knowledge_sources(
    paths: PersonaPaths,
    *,
    domain: str | None = None,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    """Enumerate sanitized knowledge source status and review debt for a workspace/domain."""
    target_ws = (workspace_root or paths.workspace).resolve(strict=False)
    target_domain = domain or KNOWLEDGE_DOMAIN
    try:
        reg_entries = _load_bindings_for(target_ws)
    except FileNotFoundError:
        return {"knowledge_sources": {"items": [], "quality_debt": ["knowledge_sources_not_bound"]}}

    now_dt = datetime.now(timezone.utc)
    seen_ids: set[str] = set()
    items: list[dict[str, Any]] = []
    debt_set: set[str] = set()
    debt_prefix_map = {
        "source_expired": "knowledge_review_overdue",
        "source_drifted": "knowledge_source_drifted",
        "source_unauthorized": "knowledge_source_unauthorized",
        "source_revoked": "knowledge_source_unauthorized",
        "source_missing": "knowledge_source_unavailable",
    }

    for reg_entry in reg_entries:
        reg_ref = reg_entry.get("registry_ref")
        if not isinstance(reg_ref, str) or not reg_ref:
            continue
        reg_path = _resolve_registry_ref_for(target_ws, reg_ref)
        registry = json.loads(reg_path.read_text(encoding="utf-8"))
        if not isinstance(registry, dict):
            continue
        sources = {s.get("source_id"): s for s in registry.get("sources", []) if isinstance(s, dict)}
        allowed_sources = reg_entry.get("source_ids")
        allowed_scopes = reg_entry.get("scope_ids")
        for item in registry.get("items", []):
            if not isinstance(item, dict):
                continue
            kid = item.get("knowledge_id")
            if not isinstance(kid, str) or not kid:
                continue
            body_ref = item.get("body_ref")
            source_id = body_ref.get("source_id") if isinstance(body_ref, dict) else None
            scope = item.get("scope") if isinstance(item.get("scope"), dict) else {}
            scope_id = scope.get("id") if isinstance(scope, dict) else None
            app = item.get("applicability") if isinstance(item.get("applicability"), dict) else {}
            app_domains = app.get("domains") if isinstance(app, dict) else None
            if isinstance(allowed_sources, list) and source_id not in allowed_sources:
                continue
            if scope_id and isinstance(allowed_scopes, list) and scope_id not in allowed_scopes:
                continue
            if isinstance(app_domains, list) and app_domains and target_domain not in app_domains:
                continue
            if kid in seen_ids:
                continue
            seen_ids.add(kid)
            try:
                _src, _bp, actual_sha, _body = _validate_item_entry(
                    reg_entry,
                    sources,
                    item,
                    workspace_root=target_ws,
                    domain=target_domain,
                    require_write=False,
                    now_dt=now_dt,
                    verify_digest=True,
                )
            except ValueError as exc:
                reason, _sep, _suffix = str(exc).partition(":")
                mapped = debt_prefix_map.get(reason, "knowledge_source_unavailable")
                debt_set.add(f"{mapped}:{kid}")
                continue
            except OSError:
                debt_set.add(f"knowledge_source_unavailable:{kid}")
                continue
            items.append({
                "knowledge_id": kid,
                "title": item.get("title") or kid,
                "content_kind": item.get("content_kind") or "",
                "scope": scope,
                "source_id": source_id or "",
                "source_ref": body_ref.get("ref", "") if isinstance(body_ref, dict) else "",
                "reviewed_at": item.get("reviewed_at") or "",
                "next_review_at": item.get("next_review_at") or "",
                "sha256": actual_sha,
            })

    items.sort(key=lambda entry: str(entry.get("knowledge_id", "")))
    return {"knowledge_sources": {"items": items, "quality_debt": sorted(debt_set)}}


def accept_source_revision(
    knowledge_id: str,
    paths: PersonaPaths,
    *,
    expected_sha256: str,
    reviewer: str,
    review_ref: str,
    reviewed_at: str | None = None,
    next_review_at: str | None = None,
    reason: str = "",
    domain: str | None = None,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    """Accept an owner-reviewed revision using canonical body CAS hashing without resetting due dates."""
    if not isinstance(knowledge_id, str) or not _KNOWLEDGE_ID_RE.fullmatch(knowledge_id):
        raise ValueError("knowledge_id is invalid")
    if not isinstance(expected_sha256, str) or not _SHA256_RE.fullmatch(expected_sha256):
        raise ValueError("expected_sha256 must be a sha256 digest")
    reviewer_text = reviewer.strip()
    review_ref_text = review_ref.strip()
    if not reviewer_text or not review_ref_text:
        raise ValueError("reviewer and review_ref must be non-empty")

    reviewed_ts = reviewed_at or datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    target_ws = (workspace_root or paths.workspace).resolve(strict=False)
    for reg_entry in _load_bindings_for(target_ws):
        reg_ref = reg_entry.get("registry_ref")
        if not isinstance(reg_ref, str) or not reg_ref:
            continue
        reg_path = _resolve_registry_ref_for(target_ws, reg_ref)
        before_registry_bytes = reg_path.read_bytes()
        registry = json.loads(before_registry_bytes.decode("utf-8"))
        if not isinstance(registry, dict):
            continue
        sources = {s.get("source_id"): s for s in registry.get("sources", []) if isinstance(s, dict)}
        for item in registry.get("items", []):
            if not isinstance(item, dict) or item.get("knowledge_id") != knowledge_id:
                continue
            if item.get("status") != "active":
                raise ValueError(f"source_revoked:{knowledge_id}")
            app = item.get("applicability", {})
            app_domains = app.get("domains") if isinstance(app, dict) else None
            if domain is not None and isinstance(app_domains, list) and app_domains and domain not in app_domains:
                raise ValueError(f"source_unauthorized:{knowledge_id}")
            body_ref = item.get("body_ref")
            if not isinstance(body_ref, dict):
                raise ValueError(f"source_missing:{knowledge_id}")
            source_id = body_ref.get("source_id")
            source = sources.get(source_id)
            if not source:
                raise ValueError(f"source_missing:{knowledge_id}")
            if source.get("status") != "active":
                raise ValueError(f"source_revoked:{knowledge_id}")
            allowed_sources = reg_entry.get("source_ids")
            if isinstance(allowed_sources, list) and source_id not in allowed_sources:
                raise ValueError(f"source_unauthorized:{knowledge_id}")
            scope = item.get("scope", {})
            scope_id = scope.get("id") if isinstance(scope, dict) else None
            allowed_scopes = reg_entry.get("scope_ids")
            if scope_id and isinstance(allowed_scopes, list) and scope_id not in allowed_scopes:
                raise ValueError(f"source_unauthorized:{knowledge_id}")
            if not _find_source_grant(
                source,
                paths,
                scope_id,
                require_write=False,
                domain=domain,
                workspace_root=target_ws,
            ):
                raise ValueError(f"source_unauthorized:{knowledge_id}")
            body_path = _resolve_body_path(source, body_ref)
            _, _, canonical_sha = _canonical_body(body_path.read_bytes())
            if canonical_sha != expected_sha256:
                raise ValueError(
                    f"expected_sha256 mismatch for {knowledge_id}: current canonical digest is {canonical_sha}"
                )
            before_sha = body_ref.get("sha256")
            item["body_ref"] = {**body_ref, "sha256": canonical_sha}
            item["reviewed_at"] = reviewed_ts
            if next_review_at is not None:
                item["next_review_at"] = next_review_at
            effective_next_review = item.get("next_review_at")
            op_seed = json.dumps(
                {
                    "knowledge_id": knowledge_id,
                    "before_sha256": before_sha,
                    "after_sha256": canonical_sha,
                    "reviewed_at": reviewed_ts,
                    "review_ref": review_ref_text,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            op_id = hashlib.sha256(op_seed).hexdigest()
            review_dir = paths.workspace / "shared/memory/knowledge-source-reviews" / op_id
            review_dir.mkdir(parents=True, exist_ok=True)
            _atomic_write_bytes(review_dir / "before-registry.json", before_registry_bytes)
            _atomic_write_json(reg_path, registry)
            after_registry_sha = _sha256_bytes(reg_path.read_bytes())
            before_registry_sha = _sha256_bytes(before_registry_bytes)
            review_sha = _sha256_bytes(
                json.dumps(
                    {
                        "reviewer": reviewer_text,
                        "review_ref": review_ref_text,
                        "reviewed_at": reviewed_ts,
                        "reason": reason,
                    },
                    sort_keys=True,
                    ensure_ascii=False,
                ).encode("utf-8")
            )
            intent_payload = {
                "before_registry_sha256": before_registry_sha,
                "after_registry_sha256": after_registry_sha,
                "before_sha256": before_sha,
                "after_sha256": canonical_sha,
                "identity": {
                    "knowledge_id": knowledge_id,
                    "domain_id": domain or (app_domains[0] if isinstance(app_domains, list) and app_domains else KNOWLEDGE_DOMAIN),
                    "workspace_root": str(target_ws),
                    "reviewer": reviewer_text,
                    "review_ref": review_ref_text,
                    "reviewed_at": reviewed_ts,
                    "next_review_at": effective_next_review,
                },
                "registry_ref": str(reg_path),
                "review": {
                    "surface_kind": "opl_knowledge_owner_review",
                    "version": "knowledge-owner-review.v2",
                    "decision": "accepted",
                    "reviewer": reviewer_text,
                    "review_ref": review_ref_text,
                    "reviewed_at": reviewed_ts,
                    "next_review_at": effective_next_review,
                    "reason": reason,
                },
            }
            receipt_payload = {
                "surface_kind": "opl_knowledge_writeback_receipt",
                "version": "knowledge-writeback-receipt.v2",
                "status": "source_reviewed",
                "knowledge_id": knowledge_id,
                "source_id": source_id,
                "source_ref": body_ref.get("ref", ""),
                "scope": scope,
                "content_kind": item.get("content_kind", ""),
                "before_sha256": before_sha,
                "after_sha256": canonical_sha,
                "registry_sha256": after_registry_sha,
                "reviewer": reviewer_text,
                "review_ref": review_ref_text,
                "review_sha256": review_sha,
                "applied_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            }
            _atomic_write_json(review_dir / "intent.json", intent_payload)
            _atomic_write_json(review_dir / "receipt.json", receipt_payload)
            return {
                "status": "source_reviewed",
                "knowledge_id": knowledge_id,
                "before_sha256": before_sha,
                "after_sha256": canonical_sha,
                "reviewed_at": reviewed_ts,
                "next_review_at": effective_next_review,
                "receipt_path": str(review_dir / "receipt.json"),
            }
    raise ValueError(f"source_missing:{knowledge_id}")


def source_dependencies(value: object) -> list[dict[str, str]]:
    if not isinstance(value, dict) or not value:
        raise ValueError("source_versions must map accepted knowledge identities to revisions")
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for identifier, revision in value.items():
        if not isinstance(identifier, str) or not _KNOWLEDGE_ID_RE.fullmatch(identifier):
            raise ValueError("source_versions knowledge_id is invalid")
        if not isinstance(revision, str) or not _SHA256_RE.fullmatch(revision):
            raise ValueError("source_versions sha256 is invalid")
        if identifier in seen:
            raise ValueError("source_dependencies knowledge identities must be unique")
        seen.add(identifier)
        result.append({"knowledge_id": identifier, "sha256": revision})
    return result


def verify_knowledge_dependencies(value: object, paths: PersonaPaths) -> dict[str, Any]:
    """Return a fresh body-free verdict from the selected Profile's bindings."""
    try:
        dependencies = source_dependencies(value)
    except ValueError:
        return {"valid": False, "issues": ["source_dependencies_missing_or_invalid"]}
    try:
        _load_bindings(paths)
    except (OSError, ValueError, json.JSONDecodeError):
        return {"valid": False, "issues": ["framework_knowledge_verification_unavailable"]}

    issues: list[str] = []
    for dep in dependencies:
        kid = dep["knowledge_id"]
        expected_sha = dep["sha256"]
        try:
            _lookup_item(kid, paths)
        except ValueError as exc:
            issues.append(str(exc))
        except (OSError, json.JSONDecodeError):
            issues.append(f"framework_knowledge_verification_unavailable:{kid}")
    return {"valid": not issues, "issues": issues}
