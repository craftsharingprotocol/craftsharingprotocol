---
id: roadmap
title: Roadmap
sidebar_position: 7
---
# Roadmap

These topics are under consideration for future versions of CSP.

<a id="authentication"></a>
<a id="shared-backends"></a>

## HTTP transport and authentication

Define HTTP message framing and authentication. Explore OAuth 2.1 for shared
backends, including how to bind access decisions and pagination cursors to
the authenticated caller.

## Store permission management

Let callers check their effective access to a store through CSP. Let store
administrators list, grant, change, and revoke explicit permissions.

## Partial Craft updates

Define a `crafts/patch` operation that publishes a new revision from changes
to metadata, Markdown, or assets. Callers send only what changed and can
detect a concurrent update before publishing.

## Craft as an ARD resource

Propose Craft as a recognized resource type in
[Agentic Resource Discovery (ARD)](https://agenticresourcediscovery.org/spec/).
Define how an ARD entry describes a published Craft so agents can discover it.

## Distributed Craft analytics

Define how participating stores can share aggregate Craft adoption counts.
Specify what counts as adoption, how to avoid double-counting across stores,
and who can read the results while protecting individual users' privacy.

## Craft signatures

Which uses of a Craft require verifiable authorship beyond the
[revision digest](../spec/data-model.md#digest-and-verification)?
