---
name: apple-mail
description: Use only as the macOS offline/UI-local L0 Mail.app adapter and same-day L0 inbox triage companion when MailX Cloud MCP (`mailx_*`) is unavailable or local Mail.app UI state is explicitly requested—including listing accounts/mailboxes, inspecting or searching messages, reading, marking, archiving, moving, or deleting mail, filtering academic review invitations, and explaining manuscript status updates under `opl-persona` mail policy governance. Do not use for other Apple native apps, webmail, or multi-account server-synced workflows when MailX is active.
---

# Apple Mail (macOS L0 Local Adapter & Offline Triage Companion)

## Overview

Under the TASTE v3 L0/L2 boundary:

- **L2 Canonical Mail Owner**: **MailX Cloud MCP** (`mailx_*` via `mailx.medopl.com`) paired with **`opl-persona`** (`communications.mail.v1#triage.propose` / `opl-mailx-mail-triage-evidence.v1`) owns multi-account server-synced search, auditable triage proposals, draft composition, and outbound delivery.
- **L0 Offline & UI-Local Adapter**: This skill is the zero-dependency macOS `Mail.app` entry point and same-day L0 triage companion. It drives local `Mail.app` directly via JXA/AppleScript (with optional `--backend himalaya` CLI fallback) when `mailx_*` is unavailable/offline or when the user explicitly targets local `Mail.app` UI state (`accounts`, `mailboxes`, `recent`, `triage-meta`, `search`, `read`, `mark`, `move`, `archive`, `delete`).

## Route Selection (L2 MailX vs. L0 Apple Mail)

Choose **one** mailbox-fact route before inspecting messages:

- **Prefer L2 MailX Cloud MCP (`mailx_*` + `opl-persona`)** when available for complete multi-account inbox coverage, multi-day windows, explicit IMAP sync freshness, auditable batch proposals (`communications.mail.v1#triage.propose`), draft creation, or thread routing across historical messages.
- **Use `apple-mail` (L0 Local Adapter)** when `mailx_*` is unavailable/offline, when the user explicitly asks to inspect or mutate Apple Mail / `Mail.app` on this Mac, or when a quick same-day UI-local `Mail.app` screen is requested.

Never scan the same request through both routes or mix handles across routes:
- `apple-mail` uses the exact `(id, account, mailboxPath)` tuple.
- MailX Cloud (`mailx_*`) uses its own `(account, folder, message_id / conversation_id)` identifiers.
- If an L0 screen reveals that full-mailbox coverage or draft creation is needed, state the handoff and restart fact gathering in MailX Cloud instead of combining handles.

## Command Surface

The helper lives next to this skill at `scripts/apple_apps.py` (resolve relative to this `SKILL.md` directory).
Optional `--backend {auto,mail-app,himalaya}` selects direct `Mail.app` execution vs `himalaya` CLI delegation (default: `auto`).

Read-only commands:

```bash
python3 scripts/apple_apps.py mail accounts
python3 scripts/apple_apps.py mail mailboxes --account "iCloud"
python3 scripts/apple_apps.py mail recent --account "SYSU" --limit 1 --include-read
python3 scripts/apple_apps.py mail triage-meta --account "SYSU" --mailbox-path "INBOX" --limit 8 --include-read --on-date "YYYY-MM-DD"
python3 scripts/apple_apps.py mail search --account "SYSU" --query "invoice" --limit 20
python3 scripts/apple_apps.py mail search --account "SYSU" --query "Beta view" --limit 10 --include-read --include-body
python3 scripts/apple_apps.py mail read --id 141819 --account "SYSU" --mailbox-path "INBOX"
```

Mutation commands (`Mail.app` JXA local adapter only):

```bash
python3 scripts/apple_apps.py mail mark --id 141819 --account "SYSU" --mailbox-path "INBOX" --read true
python3 scripts/apple_apps.py mail move --id 141819 --account "SYSU" --mailbox-path "INBOX" --to-mailbox "Archive"
python3 scripts/apple_apps.py mail archive --id 141819 --account "SYSU" --mailbox-path "INBOX"
python3 scripts/apple_apps.py mail delete --id 141819 --account "SYSU" --mailbox-path "INBOX"
```

## L0 Same-Day Triage & Persona Policy Resolution

When using `apple-mail` for same-day inbox triage:

1. **Resolve Policy Inputs**: When running inside an OPL profile (`$OPL_PROFILE_DIR` or `~/Library/Application Support/OPL/opl/profiles/<profile>`), read `<profile>/data/persona/knowledge-inputs.json` for registered `mail_policy` (and optional `identity`, `team`, `projects`) sources; otherwise apply built-in academic/collaborator defaults and [`references/journal-evaluation.md`](references/journal-evaluation.md). Reading policy inputs never authorizes mailbox mutations without explicit user approval.
2. **Apply `opl-persona` 7-Way Taxonomy**: Assign each triaged thread one `classification` (`remind`, `needs_user_reply`, `draft_candidate`, `archive_candidate`, `trash_candidate`, `fyi`, or `needs_more_context`) and one `priority` (`highest`, `high`, `normal`, or `low`).
3. **Header-First Screening**: Run `triage-meta` first, keep high-signal items (reputable journal review invitations, manuscript status/proof/decision updates, co-author threads, editorial duties, direct collaborator/institutional requests), and read bodies via the exact `(id, account, mailboxPath)` tuple.
4. **Thread Recovery & Academic Guidance**:
   - For `needs_more_context`, run `mail search` with manuscript ID, title fragment, or sender and inspect 1–2 related messages.
   - For review invitations, verify journal/publisher indexing when uncertain using [`references/journal-evaluation.md`](references/journal-evaluation.md) and classify predatory/unverified mass invitations as `trash_candidate` or `archive_candidate` (`low` priority).
   - For manuscript updates, explain which manuscript changed, what specifically happened, what it implies in thread context, and whether user action is needed.

## Current Limits & Safety Rules

- Header unfolding, RFC 2047 decoding, and date/Received parsing use Python's standard library `email.parser.HeaderParser` and `email.utils.parsedate_to_datetime`.
- `triage-meta` reads lightweight metadata from headers without loading message bodies; `search` performs two-stage recall and batched body reads when `--include-body` is set.
- After `move` or `archive`, `Mail.app` may assign a new internal numeric `id`; refresh it with `recent` or `read` before another mutation.
- Default to read-only exploration first, never mix `Mail.app` numeric IDs with MailX Cloud IDs, identify exact target messages before destructive actions (`move`, `archive`, `delete`), and prefer `mailboxPath` over `mailbox`.
