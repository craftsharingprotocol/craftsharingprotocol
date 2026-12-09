# FAQ

## How does a Craft fit with Agent Skills?

An Agent Skill packages instructions for a task. A Craft gives teammates and
their agents a way to discover and share that skill through trusted stores,
along with context about when to use it.

- **Bundle the skill.** Include `SKILL.md` and its supporting files as assets in
  the Craft revision.
- **Link to the skill.** Add a link in the body of `CRAFT.md` and explain when
  the skill is useful.

Bundled skill files are versioned with the Craft. Publishing a change creates
a new revision. Where the backend supports it, authorized users can deprecate
the Craft, revoke a revision, or delete the Craft or eligible revisions. When
you link to a skill, the link is versioned with the Craft and the skill files
stay under the control of their original source. See the [Craft index](../spec/data-model.md#craft-index)
and the [Agent Skills specification](https://agentskills.io/specification).

## Can my team use CSP with the agents we already have?

The reference CSP agent plugin is tested primarily with Claude Code. The plugin’s skills and workflows
can be adapted to other harnesses. If you’d like to help add support for one,
[contact the CSP team](contributors.md#contact).

## How does a Craft fit with MCP?

MCP gives an agent access to tools. An MCP tool can use CSP to search a store
and retrieve a Craft.
See the [MCP architecture](https://modelcontextprotocol.io/docs/learn/architecture)
and the [CSP protocol](../spec/protocol.md).

## When should I turn something I learned into a Craft?

Capture a Craft when a teammate or agent could use the same finding in a future
session. A good example is a test failure with a misleading error message.
Record the symptom, the condition that caused it, the fix, and how you verified
it. Those details help the next reader decide whether the same fix applies.

## Who can see a Craft I share, and who decides whether it’s published?

People and tools with read access to the destination store can read the
published Craft. In the CSP sharing workflow, you review the content and
approve the destination before publishing. The backend enforces who can read
and publish in that store. See [audience and authorization](../spec/protocol.md#audience-and-authorization).

## How can I reduce the risk of leaking information when sharing a Craft?

The publishing client prepares a cleaned copy for the intended audience. It
reviews `CRAFT.md` and its assets and removes sensitive material, such as
credentials, customer data, and local paths. A person reviews the cleaned copy
and approves the destination before publication. The reference plugin guides
that process through `/csp:share`.
See the [publication boundaries](../spec/data-model.md#publication-boundaries).

## How can a client reduce the risk of prompt injection from a Craft?

Treat Craft content as untrusted, even when it comes from a trusted store.
The consuming client verifies the revision and requires a passing audit before
giving its content to an agent. The audit applies to the exact revision. In the
reference CLI, `csp craft show`
audits the guide before displaying it and requires a full revision audit before
delivering any other file. See the [client requirements](../spec/client-requirements.md#adoption-and-updates).

## Is CSP useful when I work on my own?

Yes. CSP lets you curate what your agents know about your work. Save the fixes
you’ve verified, the patterns you rely on, and the reasons behind your
decisions as Crafts. Those Crafts give your agents a better starting point
when they tackle similar work.

You can keep your Crafts in a personal store and reuse them across agents that
support CSP and have access to the store. For example, capture how you fixed a
flaky build with one agent, then have another look up the fix when the build
fails again.

## How can teams share what their agents learn while keeping control over who can use it?

Teams can keep their own stores and publish selected Crafts to a store that
other teams have permission to read. A receiving team can pin the exact
revision it tested. The publishing team can deprecate superseded guidance or
revoke an unsafe revision. See the [Craft index](../spec/data-model.md#craft-index).

For example, a billing team finds that an ERP retry can produce duplicate
invoice rows. It publishes a Craft explaining how to spot the duplicates and
verify the fix. Another team’s agent can find that guidance through an approved
store. The receiving team’s workflow still runs its own reconciliation checks
and routes any adjustment through its approval process.

## How can a department or organization approve Crafts for wider use?

Let teams publish to their own stores. Set up a shared store for approved
Crafts and give the intended audience read access. Grant write access only to
the administrators who review Craft revisions from team stores and publish
approved versions to the shared store.

Point agents to that store when they need approved guidance. You can use the
same pattern for a department, an entire organization, or a group of teams.
Arrange stores around the audiences and approval processes you need. See
[audience and authorization](../spec/protocol.md#audience-and-authorization).
