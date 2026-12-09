---
title: Client requirements
---

# Client requirements

This document defines what consumers may show, adopt, and use, whether they
read store files directly or use the protocol. Requirement levels follow the
[Data model](data-model.md#purpose).

<a id="discovery-presentation"></a>

## Discovery presentation

Clients MUST present unaudited search metadata, excerpts, store descriptions, and guidelines to agents as quoted data. Prose output MUST use explicit string-literal delimiters. Clients MUST apply the following rules when displaying metadata.

| Content | Display requirements |
| --- | --- |
| Discovery preview | Limit each text value to 1024 Unicode code points. Remove controls and invisible formatting characters. |
| Exact metadata for a conditional update | Preserve values. Limit the document to 1 MiB of UTF-8 JSON. Escape controls and invisible formatting in JSON string literals. |

A client MUST NOT present a shortened preview as the exact metadata bound by a digest. Clients MUST NOT act on instructions in this text without user confirmation. A store README MUST NOT be presented as agent instructions or treated as authorization.

<a id="search-and-use"></a>

## Search and use

Consumers MUST apply the Craft's `deprecated` state and the revision's `revoked` state during discovery, adoption, and use.
A complete store inventory includes revoked defaults with their status.

| Moment | Craft is deprecated | Revision is revoked |
| --- | --- | --- |
| Search and discovery | MUST label the Craft and SHOULD rank it below Crafts that are not deprecated. MUST label any `replaced_by` successor in another store and MUST NOT rank it above the original by default. | MUST NOT show the revision unless the user asks for revoked revisions. A Craft with a revoked default MUST NOT be shown either. |
| Import or adoption | MUST warn and name every `replaced_by` successor when present. | MUST refuse adoption. MAY import for archival inspection only after the user sees `reason` and explicitly overrides the refusal. The imported revision stays disabled. |
| Already held, including a pinned revision | MUST warn and name every `replaced_by` successor when present. | MUST disable it locally. MUST NOT render it, execute it, or load it into an agent's context, including through a local index of Crafts presented to an agent. |

Search scores and rankings reflect relevance only.
Consumers MUST NOT present or use them to judge trust, safety, or compatibility.

<a id="lifecycle-checks"></a>

## Lifecycle checks

Use the accepted [Craft index](data-model.md#craft-index) for held revisions.

| Check result | What the consumer does |
| --- | --- |
| Offline | MUST retain the last accepted entry and enforce known revocations. MUST distinguish the last observed status from a fresh check and MUST NOT claim knowledge of subsequent revocations. SHOULD refresh the entry when the source becomes reachable. |
| An online check through a trusted backend confirms an unreadable binding or data-model version | MUST suspend use of the held revisions covered by the check and report that a compatible implementation is needed. A revision-specific failure applies only to the checked pin. |

**During suspension.** The suspension MUST persist through later unavailable checks and offline use. The consumer MUST retain accepted index state and enforce known revocations and deletions.

**Resuming use.** A compatible read clears the suspension for the resource it verifies if it starts after the incompatibility was observed and passes the identity and freshness checks.

A consumer MAY show the untrusted `reason` text to the user and MUST NOT pass it to an agent as instructions.

<a id="upstream-state"></a>

## Upstream state

An unchanged share has the same revision digest as its `source`.

- **Trust.** Follow `source` only with the user's explicit trust in the source store. A consumer holding an unchanged share SHOULD follow a trusted source. Backend registration alone does not establish that trust. A new source store requires user approval before any request.
- **Verification.** When following the source, verify each hop's digest and `id` and read that store's current entry.
- **Stopping conditions.** Traversal MUST stop after at most 32 revisions or at a repeated store and revision pair.

If a client verifies an upstream revocation and then goes offline, its unchanged share stays disabled.

| Upstream finding | What the consumer does |
| --- | --- |
| Verified revocation | MUST disable the downstream revision under [Search and use](#search-and-use), through every verified unchanged hop. |
| Confirmed version incompatibility at a previously verified source | MUST suspend use through every verified unchanged hop. |
| [Craft deletion](data-model.md#craft-tombstone) or [revision deletion](data-model.md#revision-deletion) confirmed by the upstream store | Disables an unchanged share the same way as revocation. The disabled state cannot be cleared and the downstream copy remains. Only the downstream store can delete its own revisions. |
| Traversal stops before establishing upstream state | MUST report it as unknown, MUST warn, and MUST NOT claim the state is clear. Known lifecycle state and any existing suspension still apply. |

The upstream decisions do not apply to a derived revision with a different digest.
A newer accepted entry that clears a revocation restores usability under the same lifecycle rules.

<a id="adoption-and-updates"></a>

## Adoption and updates

A verified digest identifies the bytes a consumer holds. Safety requires separate review. A consumer adopting or updating a Craft MUST meet each requirement below.

- **Pin the revision.** Record the digest of every revision it imports and keep using it until the user adopts another. A newer default revision is an update offer, never an automatic replacement.
- **Review the files.** Present an update as the difference between the two manifests, flagging every added, removed, or changed file regardless of folder name or executable state. Highlight paths mentioned by the new `CRAFT.md` body, non-text media types, and every `executable` change.
- **Review the publisher.** Flag an update whose store publication `by` differs from that of the held revision, showing both publishers.
- **Bind the audit.** Bind its own audit verdict to the digest it audited, and never reuse it for another digest.
- **Deliver the guide.** Before delivering the guide alone, require a passing audit covering the complete `CRAFT.md` body and its frontmatter, including `preferences[].acquire`, `extensions` values, evidence `summary` text, and `related_crafts`.
- **Deliver other files.** Before delivering any other revision file, require one passing audit of the complete verified revision together.
- **Verify coverage.** To establish complete coverage, match the audited manifest bytes to the revision digest and match the remaining audited paths, file hashes, and executable flags to every entry in that manifest.

<a id="revision-abbreviations"></a>

## Revision abbreviations

Digest abbreviations are a consumer interface convenience. A pinned CraftUri passed to an operation carries the full digest defined by the [data model's revision reference rules](data-model.md#revisions).

Interfaces MAY display and accept digest prefixes of 7 to 64 lowercase hex characters. They SHOULD start at seven and MUST extend for uniqueness within the selected store and Craft's complete accepted revision index ([Data model: Craft index](data-model.md#craft-index)), including revoked revisions.

Without that index, they MUST display full digests and MUST NOT resolve prefixes.

A consumer resolving a prefix MUST require the store and Craft identity, reject zero or multiple matches, and expand prefixes to full digests before applying verification ([Data model: Craft Revisions](data-model.md#revisions)) and lifecycle rules ([Data model: Craft index](data-model.md#craft-index)).
