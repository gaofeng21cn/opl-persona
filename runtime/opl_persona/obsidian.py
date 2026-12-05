from __future__ import annotations

from pathlib import Path
from typing import Any

from .bindings import (
    DEFAULT_OBSIDIAN_BINDING_ID,
    binding_file_root,
    load_resource_binding,
)
from .core import build_memo_proposals
from .paths import PersonaPaths


_CAPABILITY_IDS = {"knowledge.obsidian.v1", "knowledge.documents.v1"}


def _parse_markdown_note(raw: str) -> tuple[dict[str, Any], str]:
    """Parse Markdown frontmatter via opl_client / python-frontmatter / stdlib fallback."""
    try:
        from opl_client.helpers import parse_frontmatter as _sdk_parse_frontmatter
        return _sdk_parse_frontmatter(raw)
    except (ModuleNotFoundError, Exception):
        pass
    try:
        import frontmatter  # type: ignore[import-not-found]
        post = frontmatter.loads(raw)
        return (dict(post.metadata) if isinstance(post.metadata, dict) else {}), str(post.content)
    except (ModuleNotFoundError, Exception):
        return {}, raw


def _title(path: Path, raw_text: str) -> str:
    metadata, body = _parse_markdown_note(raw_text)
    fm_title = metadata.get("title")
    if isinstance(fm_title, str) and fm_title.strip():
        return fm_title.strip()
    for line in body.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return path.stem.replace("-", " ").strip() or path.name


def memo_proposals_from_file(
    path: Path,
    *,
    binding_id: str = DEFAULT_OBSIDIAN_BINDING_ID,
    workspace: Path | None = None,
) -> dict[str, object]:
    """Read one Markdown note and turn it into reviewable output proposals."""
    selected_workspace = (workspace or PersonaPaths.resolve().workspace).expanduser().resolve()
    binding = load_resource_binding(selected_workspace, binding_id)
    vault_root = binding_file_root(
        binding,
        provider_id="obsidian",
        capability_ids=_CAPABILITY_IDS,
        required_scope="notes.read",
    )
    note = path.expanduser().resolve()
    if note == vault_root or vault_root not in note.parents:
        raise ValueError("note must be inside the configured Obsidian vault")
    if note.name.startswith(".") or ".obsidian" in note.parts or note.suffix.casefold() != ".md":
        raise ValueError("only non-hidden Obsidian Markdown notes are supported")
    raw_text = note.read_text(encoding="utf-8")
    metadata, parsed_body = _parse_markdown_note(raw_text)
    clean_body = parsed_body if parsed_body.strip() else raw_text
    raw_tags = metadata.get("tags", [])
    tags: list[str] = []
    if isinstance(raw_tags, str) and raw_tags.strip():
        tags = [raw_tags.strip()]
    elif isinstance(raw_tags, list):
        tags = [str(item).strip() for item in raw_tags if isinstance(item, (str, int, float)) and str(item).strip()]
    relative = note.relative_to(vault_root).as_posix()
    return build_memo_proposals(
        {
            "memo_id": f"obsidian://default/{relative}",
            "title": _title(note, raw_text),
            "body": clean_body,
            "tags": tags,
            "source_refs": [f"obsidian://default/{relative}"],
        }
    )
