# OPL Persona Architecture

Owner: `opl-persona`

Purpose: `persona_current_implementation`

State: `active`

Machine boundary: This document describes the current Persona implementation.
The Package descriptor, runtime source, and tests remain machine authority.
[Architecture Guidance](architecture-guidance.md) owns the cross-repository
target design. [External Professional Work](external-professional-work.md)
documents the supported local form workflow and its connection to that design.

## Owner split

Persona embeds the shared Profile Workspace selector, marker and initialization
mechanics in `runtime/opl_persona/_opl_profile_workspace.py`,
so workspace initialization has no external Framework Python dependency. Persona passes
`extra_dirs=("data/persona",)` from `paths.py` to initialize its own state
directory alongside its templates and note-adapter resource bindings, while
derived-knowledge validation verifies authorized `knowledge-bindings.json` / `sources.json`
entries and notifies `opld` via `opl_client`.

Persona is a judgment and proposal layer. It does not become a second mail
store, knowledge vault, or website CMS.

| Surface | Authority |
| --- | --- |
| MailX MCP (default) | mail identities, raw mail evidence, signatures, drafts, send receipts (legacy Relay `opl-relay` remains backward-compatible for historical records) |
| User-selected knowledge source | canonical personal notes and profile values in Obsidian or a normal Markdown directory |
| `gflab_web` | public publication/news content and deployment |
| OPL Persona | derived PI context, source-version dependencies, proposals and local task continuation |
| Target application | current form, signed-in account and submission receipt |

The family-wide source, scope and lifecycle rules belong to the
[Framework knowledge source and memory policy](https://github.com/gaofeng21cn/one-person-lab/blob/main/docs/policies/knowledge-source-and-memory-policy.md).
Framework owns common source registration, grants, resolution and validity
checks. Persona is a consumer of those mechanisms, not a mandatory gateway for
other agents or another canonical personal knowledge store.

## Current exported surfaces

The Package descriptor exports one Skill, `opl-persona`, and these Core module
identities:

```text
personal.context.v1
personal.memory.v1
personal.inbox.v1
knowledge.obsidian.v1
communications.mail.v1
website.publication.v1
```

These are package-scoped capability surfaces, not ownership claims over mail,
Obsidian content, or the website. An App action is addressed by both
`package_id` and its action ref. MailX (and mail servers) retain mail authority
even when Persona exposes a mail triage proposal action.

The CLI implements proposal builders for publication, memo, mail triage, Inbox
capture, and Obsidian notes. Its current proposal routes are:

```text
publication input -> knowledge.publication + gflab_web.content.publication
Obsidian memo -> gflab_web.content.post + opl-relay.draft.context
mail evidence -> communications.mail.v1#triage + personal.inbox.v1
Inbox input -> personal.inbox.v1
knowledge input -> knowledge.obsidian.note.v1
```

The App contribution ABI exposes task, context, proposal, memory and Inbox data. The
Persona-owned read-model store serves both `personal.context.v1#today` and
`personal.inbox.v1#recent` as refs-only projections: `today` includes active
(`staged` or `routed`) Inbox entries, while `recent` includes all entries. The
projection contains bounded summaries and opaque source refs, never source
content. `workspace.py` adds working modes, derived people, and evidence memory;
`proposals.py` persists proposals, review decisions and owner receipts. Read refs:

```text
personal.context.v1#today
personal.context.v1#contexts
personal.context.v1#proposals
personal.memory.v1#people
personal.memory.v1#memories
personal.inbox.v1#recent
```

Working modes are `academic-mail`, `technical-memo`, `academic-website`, and
`research-writing`, with localized labels/summaries, guidance, provenance and digests.
`context.select` persists the mode; `context.update` requires its current digest,
source refs and `source_versions`. Modes guide drafting, not permission. The
contexts read returns `active_context` assembled from approved memories whose
source dependencies remain valid. `person.update` and `memory.update` require
`expected_digest=absent` for creation or the current digest for replacement,
and the same source-version binding. A memory edit always resets it to `candidate`.
`memory.review` binds memory identity/digest, a user review ref, and a decision
(`approved`, `candidate`, `forgotten`). Management defaults to candidate and
approved entries; `status=all` includes forgotten records. This review state
does not replace a fresh source check.

The academic-mail drafting read opts into `purpose=mail-drafting`. It adds
source-verified Markdown policy and separates general scene memory from the
selected person's memory. Draft feedback binds the original and corrected
revisions to the existing Obsidian writeback proposal. The policy stays in its
original source and takes effect on the next read after acceptance. See
[Mail Policy](mail-policy.md).

`source_versions` is a non-empty object mapping accepted knowledge identities
to exact `sha256:...` revisions. For people, memories and customized modes,
Persona stores a derived summary plus these dependencies in
`opl-persona-workspace.v2`. It delegates source validation to `opl_persona.knowledge.verify_knowledge_dependencies`
against authorized workspace bindings (`knowledge-bindings.json` / `sources.json`).

The private input array contains `{knowledge_id, sha256}` objects; the returned
verdict is body-free. Approval and context assembly require current, authorized
source versions. Missing, expired, drifted or revoked dependencies exclude the
derived item and appear in `excluded_knowledge`. An unavailable verifier also
excludes the item. Management views hide invalid summary content while keeping
the stored record available for repair; they do not delete the original record.
Built-in product modes are checked against their shipped content and do not
require personal-source bindings.

New independent preferences must first be accepted in the user's selected
canonical source, then referenced by Persona. A textual `source_ref` alone is
provenance, not proof of source currentness or permission. Resource Bindings
for note adapters do not substitute for Framework knowledge grants.

`workspace-migrate` performs the explicit one-time v1 to v2 conversion. It
backs up the original JSON, preserves records, and marks non-product records
for source review. Existing approvals cannot admit those records into current
context until their source dependencies have been supplied and checked.

Optional legacy Relay mail memory, when an installed `opl-relay` package is
present, can still be read through `opld` `app.contribution.read` via
`opl_client` (`package_id: "opl-relay"`) at `personal.memory.v1#people` and
`#search` for backward compatibility; when MailX MCP is used as the default
mail engine without Relay, unavailable Relay evidence stays a non-blocking
diagnostic in a ready Persona read model, and Persona's own source-bound
`people` / `memories` supply the relationship context. Cross-source derived
state lives in `data/persona/workspace.json`. Names and aliases alone do not
automatically merge source identities. For any legacy Relay source supplied,
Persona still checks `source_policy.source_currentness_checked`,
`only_approved_memory_included`, and `source_currentness`, excluding stale
summaries.

### Collection read-model

All six reads declare `query`, `status`, `offset` and `limit` in their returned
`input_schema`. Query is a case-insensitive substring search over presentation,
identity, provenance and proposal payload fields; an empty query clears search.
Status options are collection-specific: contexts and people have no review
state and accept `all`; memories default to `active` (candidate and approved),
proposals and recent Inbox default to `all`, and today retains its active Inbox
boundary. The contexts read also retains `context_id` and `person_id` selectors.
Filtering runs over the complete Persona collection and supplied public Relay
evidence projection before paging, never just over the returned page. This does
not enumerate or copy Relay's private store. Approved-only context assembly is
independent of collection search, status filters and pagination.

Offset and limit are strict integers, excluding booleans, with minima 0 and 1;
defaults are 0 and 50. `data.pagination` is
`{offset, limit, total, has_more}`, where total counts filtered matches before
paging and `data.count` counts returned rows. Empty and out-of-range pages
retain schemas, diagnostics and collection actions. Ordering follows each
owner's existing collection order.

Every collection returns explicit
`data.collection_actions:[{action_ref,input,label_i18n}]`, including an empty
array where no collection command applies. Only creation/proposal builders
appear here; row inspect, review, update, select, authorize and apply remain in
`items[].actions`. A collection create and a row update may use the same ref;
consumers must not hide the create action because that ref occurs on a row.
`data.command_inputs` retains declared action schemas and creation defaults.
Person/memory creates bind a fresh response-local UUID in `person_id`/`memory_id`
and `expected_digest="absent"`; generating these defaults creates no persisted
record. Optional association/alias lists default to empty. Note proposals
default to create/absent with empty frontmatter, links and tags; capture defaults
to kind `note`. Consumers use the explicit action input over command defaults,
keep technical identity/digest bindings out of editable user fields, and never
replace row identity/digest with creation defaults. User review references and
separate external confirmation remain explicit inputs, not inferred approvals.

Proposal rows include
`preview:{title,target,body,before,after,evidence_refs}`. Target is the relative
note path or explicit owner target; body is proposed text or a structured-payload
JSON presentation. Note after is the exact Markdown produced by the existing
owner renderer, including explicitly supplied frontmatter and links. Provenance and tags remain in the proposal and receipt; no frontmatter is synthesized from them. Other after
values are the proposed payload object. Before is `null` unless the exact update
target is safely readable through a compatible Obsidian `notes.read` binding
and its bytes match the target's expected digest. A single compatible binding
can be used before authorization; multiple bindings require the proposal's
resource-bound external authorization to select one. Missing, unreadable,
non-UTF-8, symlinked, stale or rebound targets remain `null`; no source reference
is dereferenced to invent a diff. Preview is computed only for returned rows,
never persisted, and confers no write authority. Obsidian authorize/apply still
belongs to the existing Persona owner adapter with its independent review,
resource binding and exact-digest checks.

Knowledge-dependent proposal rows retain their exact `payload.source_versions`
and expose a fresh `source_verification`. Approval rechecks those dependencies;
a stale proposal remains historical review evidence but cannot gain approval
until its source interpretation is regenerated. Registered note updates use the same Framework knowledge writer as other
consumers. A note payload may include `knowledge_writeback` with `knowledge_id`,
`target_scope`, `content_kind`, `proposed_rule_or_mechanism`, `evidence_class`, and
`review_requirement`. Persistence calls `knowledge propose` against the exact
accepted source digest. Authorization requires `knowledge_review` containing
`reviewer`, `reviewed_at`, and `next_review_at`, then calls `knowledge review`.
Apply calls `knowledge apply`, stores its receipt, and advances the unique body
and registry accepted revision together. Framework target resolution rejects a
registered note sent through the ordinary document writer or an unrelated binding.
`OPL_PROJECT_ROOT`, when supplied, is forwarded as `--project` on all knowledge
reads, dependency checks and writes.

New knowledge uses `knowledge_registration:{registry_ref,item}` on a create
proposal, with a complete Framework durable knowledge item and the same explicit
review metadata. The ordinary note adapter creates the unique selected source
body; Framework `knowledge register` then registers those exact bytes in the
already bound registry. A retained `body_receipt` lets a failed registration retry
without repeating the body create. Registration does not create another source
body, registry, or semantic classifier. Relay candidate promotion stays evidence
until an authorized maintainer chooses the body, scope and item metadata.

All CLI proposal builders and the existing three App propose actions persist
to `data/persona/proposals.json`. Capture/triage also stage Persona-local Inbox
captures through `inbox.py`. Replaying identical proposals preserves review
state. A changed pending candidate replaces the old candidate; changed reviewed
identities are rejected. Inspect returns the complete proposal. Approve/reject
require `proposal_id + approval_ref + expected_digest` and persist decisions.
Approval never grants external write, mail send, or website publish.

## Current proposal contract

The only cross-system write primitive is a reviewable proposal:

```text
source evidence -> opl-persona-proposal.v1 -> user review -> owner adapter
```

Each note revision binds a new immutable identity to its exact payload; identical retries retain that identity. Each proposal contains a stable id, an explicit target, payload, source
references, and `approval.external_write_allowed=false`. An adapter can execute
only an exact user-approved proposal. A proposal is not a published website
change, sent email, or written vault note.

An authorized maintainer may perform the review and record existing user
authority when it covers the exact target and payload. This does not require
repeated confirmation; missing or expanded authority does. Semantic acceptance,
the adapter's resource grant and the final readback remain distinct records.

## Inbox and Obsidian proposal contracts

`mail.triage` consumes one validated mail evidence envelope (MailX
`mail_evidence` v1 by default, or legacy `relay_evidence` v2), an agent
assessment, and Persona's private policy/context snapshots
(`data/persona/knowledge-inputs.json` mapping `identity`, `team`, `projects`,
and `mail_policy` to accepted Framework knowledge IDs); role selection, digest
semantics, and failure rules live in [Mail Policy](mail-policy.md). Persona keeps
MailX's content digest (or legacy Relay's refs-set digest) solely as provenance
and never turns a triage proposal into a mailbox write.

`inbox.py` stores `opl-persona-inbox.v1` at `data/persona/inbox/items.json`.
Its item states are `staged`, `routed`, `consumed`, and `discarded`; route refs
are opaque references. `consumed` is a local recorded state, not independently
verified external delivery. A caller must obtain the target owner's receipt
before using it to report successful delivery.

`knowledge.obsidian.note.v1` is a proposal for exactly one relative Markdown
target path. It carries frontmatter, body, links, tags, evidence references,
and a target precondition: `expected_digest` is `absent` for creation or the
current SHA-256 digest for update. Proposal generation does not apply notes.
The separate owner adapter in `obsidian_apply.py` implements
`apply_approved_obsidian_note`: it requires an exact proposal digest, a separate
approved record with `external_write_allowed=true`, and a Resource Binding with
`notes.write` scope. It acquires a vault-level exclusive lock (`.opl-persona.lock`,
always ordered after `workspace_lock` when invoked via `ProposalStore.apply_obsidian`),
rejects unsafe paths and symlinks, rechecks the target digest before atomic
replacement, and compares the actual written bytes before returning
`opl-persona-obsidian-apply-receipt.v1`. `ProposalStore.apply_obsidian` is the
canonical single-use apply path; direct or cross-workspace callers sharing a
vault can pass optional `consumed_ledger_path` to persist consumed
`(approval_ref, proposal_digest)` records and prevent replays after external
note reverts. Public
`knowledge.obsidian.v1#note.authorize` takes proposal identity/digest, binding id,
a distinct approval ref, and `confirmation=confirmed`. It persists an independent
scope-bound approval without writing a note. `#note.apply` requires the same
identity/digest/binding and exactly one of `external_approval_ref` (persisted
grant) or `external_approval` (explicit object). The object binds proposal digest,
binding id, provider, capability, resource ref and `scope=notes.write`, with
`status=approved` and `external_write_allowed=true`. Rebinding invalidates the
grant. Successful readback is stored with the proposal; repeated apply points
to the existing receipt instead of re-executing. No send/publish is exported.

Convenience CLI routes share the ABI: `context list/select/update`,
`people list/update`, `memory list/update/review`, and
`proposal list/inspect/approve/reject/authorize-obsidian/apply-obsidian`.
Writes take JSON through `--input <file-or->`; list accepts optional input.

## Host Boundary

Framework owns the Host for runtime, Package graph, and App projection; Studio
owns its separate DSH application-host composition. Persona contributes its
Python `app-contribution` ABI through the Framework boundary without creating a
second Host or lifecycle manager; see [App Integration](app-integration.md).

## Current Resource Binding

The private binding store is
`<profile>/data/persona/resource-bindings.json`. It holds opaque refs, scopes,
policy metadata, and health metadata; it never holds credentials or authority
content. The CLI can set and check `obsidian` directory bindings using
`knowledge.obsidian.v1` or `knowledge.documents.v1`, and `markdown` directory
bindings using `knowledge.documents.v1`. The health check proves directory
reachability only. The same note writer accepts both selected directory providers; both retain the same exact approval and path checks.
`bindings.py` owns
`opl-persona-resource-binding.v1` and `opl-persona-resource-health.v1`; health
values are `healthy`, `degraded`, `unavailable`, or `unknown`. A stored health
observation must not be used as a fresh authorization or content readback.

## Resumable tasks and tool providers

`personal.context.v1#tasks` projects task progress and currently available actions.
`task.prepare` stores an ordered plan and links existing proposals or prepares
tool proposals. Review uses the existing digest-bound proposal
flow. `task.run` dispatches the exact reviewed current action.
`task.check` reads either the reviewed target or the linked owner's receipt and
advances the same task once the result is visible.

Persona persists an operation ID and dispatch marker before calling a tool. A restarted
executor can only check a dispatched step. A confirmed non-delivery permits
another approved attempt using the same ID. Each provider defines the input lane
that must wait for an uncertain result. Other lanes can continue working.

The task engine calls `tool_registry.py`. The registry assembles the built-in
providers under `tools/`. Each provider depends on the tool contract and
shared storage primitives. Browser, desktop, GitHub, and Package providers
have separate files and tests enforce their import boundaries. Existing
form steps keep their stored input shape. New tool steps use
`kind: tool` and `input: {provider, action, arguments}`.

```mermaid
flowchart LR
    A["Codex / Studio"] --> T["Persona task and approval"]
    T --> R["Tool registry"]
    R --> B["Browser provider"]
    R --> D["Desktop provider"]
    R --> G["GitHub provider"]
    R --> P["Package provider"]
    P --> F["Framework contribution broker"]
    F --> X["Installed connector Package"]
```

The desktop provider serializes foreground input across profiles. Visual
input binds the reviewed window image, the window and process, and points
in the image. The result image stays in the Profile for human review.
The browser provider pins each session to its own tab and checks the exact
page, signed-in account and record. A session uses either a private Chromium
profile or a dedicated tab in the user's authorized Chrome. In shared Chrome
the tabs share the Chrome profile's sign-in state.

### Connector Package contract

Install a connector using the usual OPL Package lifecycle. The connector
declares the read contributions `tool.execution.v1#operations`, `#preflight`,
and `#receipt`, and the confirmation-required action `tool.execution.v1#execute`.
Persona uses the Framework contribution CLI with JSON on stdin. The connector
owns its domain validation, authentication, write, and receipt. Persona checks
the Framework envelope and matching Package, contribution, and operation identity.

| Contribution | Input | Data returned within the contribution result |
| --- | --- | --- |
| `#operations` | Empty object | `schema_version: opl-tool-operations.v1` and an `operations` list with an `id` per operation |
| `#preflight` | Operation identity and reviewed `input` | `ready`, `stale` or `applied` |
| `#execute` | Operation identity and reviewed `input` | `applied`, `pending` or `not_delivered` |
| `#receipt` | Operation identity | `applied` with `receipt_ref`, `pending` or `not_delivered` |

Operation identity contains `operation_id`, `operation`, `target_ref`, and
`expected_revision`. Each operation response echoes those fields and returns
`schema_version: opl-tool-operation.v1` and its `state`. Reads return
`{kind: "data", state: "ready", data: ...}`. Execute returns
`{kind: "action", data: ...}`. The connector verifies the reviewed resource
revision at dispatch, records the ID against the external operation, and
retrieves the original result during receipt reads. Use `not_delivered` only
when the owner can prove the operation had no effect.

The separate browser input lanes and readback after uncertain delivery follow
the execution pattern documented by [Linger](https://github.com/simplexai-labs/linger/blob/2f03b64f56f1e7a116d5b19f20a1f3a5fe07b63c/docs/architecture.md#inside-cua-playwright-and-shell).

The operating steps, including GitHub labels through the existing `gh`
login and source owner proposals, live in
[External Professional Work](external-professional-work.md). Bulk field mapping
and reusable personal profile fields remain a separate design in
[Personal Profile and Form Fill](personal-profile-form-fill.md).

## Runtime data

`OPL_PROFILE_WORKSPACE` selects the user's single Profile Workspace. Persona
stores its machine-maintained state under `<workspace>/data/persona`. When
unset, Persona uses `~/OPL/profiles/<user>` and its `data/persona` child.
MailX desktop and MailX MCP manage mailbox state separately; the repository,
installed plugin, and Package are never data authorities.

`setup init` creates control directories and handling policies. It leaves
personal identity and preference bodies untouched; `--local-knowledge`
explicitly creates missing local templates when this workspace is the chosen
canonical home. Existing external sources stay in place. Setup readiness has
the scope `runtime_configuration` and does not claim complete personal data,
valid knowledge grants or business readiness.

Workspace mutations, including setup and binding changes, share
`data/persona/.workspace.lock`. POSIX uses `flock`; Windows uses a stable
single-byte `msvcrt` lock. Read/modify/write runs entirely under this lock;
JSON saves fsync the temporary file and atomically replace the destination,
with directory fsync on POSIX. Atomicity is per file, not a transaction spanning
the proposal and Inbox files. A failed staging attempt can be replayed
idempotently. An interrupted external apply before receipt persistence requires
owner reconciliation; it is not reported as applied or blindly retried.
