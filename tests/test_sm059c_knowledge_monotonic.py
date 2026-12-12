from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from opl_persona.knowledge import (  # noqa: E402
    _sha256_bytes,
    apply_knowledge_writeback,
    propose_knowledge_writeback,
    review_knowledge_writeback,
)
from opl_persona.paths import PersonaPaths  # noqa: E402


class TestKnowledgeProposalTerminalMonotonicity(unittest.TestCase):
    def _seed_workspace(self, root: Path) -> PersonaPaths:
        ws = root / "ws"
        src_dir = root / "vault"
        (ws / "shared" / "memory").mkdir(parents=True, exist_ok=True)
        src_dir.mkdir(parents=True, exist_ok=True)
        body = b"Initial persona knowledge rule.\n"
        body_file = src_dir / "style.md"
        body_file.write_bytes(body)
        reg_path = ws / "shared" / "memory" / "registry.json"
        registry = {
            "sources": [
                {
                    "source_id": "local_vault",
                    "root": str(src_dir),
                    "status": "active",
                    "writable": True,
                    "grants": [
                        {
                            "workspace_root": str(ws),
                            "domains": ["persona"],
                            "write_domains": ["persona"],
                            "scope_ids": ["style"],
                        }
                    ],
                }
            ],
            "items": [
                {
                    "knowledge_id": "persona.style",
                    "status": "active",
                    "scope": {"kind": "topic", "id": "style"},
                    "applicability": {"domains": ["persona"]},
                    "body_ref": {
                        "source_id": "local_vault",
                        "ref": "style.md",
                        "sha256": _sha256_bytes(body),
                    },
                }
            ],
        }
        reg_path.write_text(json.dumps(registry, indent=2) + "\n", encoding="utf-8")
        bindings = {
            "registries": [
                {
                    "registry_ref": "shared/memory/registry.json",
                    "source_ids": ["local_vault"],
                    "scope_ids": ["style"],
                }
            ]
        }
        (ws / "shared" / "memory" / "knowledge-bindings.json").write_text(
            json.dumps(bindings, indent=2) + "\n",
            encoding="utf-8",
        )
        return PersonaPaths(data_root=ws / "data" / "persona", workspace=ws)

    def test_review_and_apply_enforce_proposed_only_terminal_monotonicity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = self._seed_workspace(Path(tmp))
            prop = propose_knowledge_writeback(
                "persona.style",
                paths,
                b"Updated persona knowledge rule.\n",
                source_refs=["session:1"],
            )
            pid = prop["proposal_id"]

            review_knowledge_writeback(
                paths,
                pid,
                approval_ref="apr-1",
                reviewer="owner",
                reviewed_at="2026-12-11T00:00:00Z",
                next_review_at="2027-06-11T00:00:00Z",
                decision="accepted",
            )
            # Post-review flip (accepted -> rejected or double-accept) must fail closed
            with self.assertRaisesRegex(ValueError, "expected 'proposed'"):
                review_knowledge_writeback(
                    paths,
                    pid,
                    approval_ref="apr-2",
                    reviewer="owner",
                    reviewed_at="2026-12-11T00:01:00Z",
                    next_review_at="2027-06-11T00:01:00Z",
                    decision="rejected",
                )

            applied = apply_knowledge_writeback(paths, pid)
            self.assertEqual(applied["status"], "applied")

            # Post-terminal late apply or late review must fail closed
            with self.assertRaisesRegex(ValueError, "must be accepted before apply"):
                apply_knowledge_writeback(paths, pid)
            with self.assertRaisesRegex(ValueError, "expected 'proposed'"):
                review_knowledge_writeback(
                    paths,
                    pid,
                    approval_ref="apr-3",
                    reviewer="owner",
                    reviewed_at="2026-12-11T00:02:00Z",
                    next_review_at="2027-06-11T00:02:00Z",
                    decision="accepted",
                )


if __name__ == "__main__":
    unittest.main()
