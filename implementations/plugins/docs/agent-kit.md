# CSP Agent Kit

<img src="../../../docs/logos/implementation/csp-agent-kit-banner.svg" width="680" alt="" />

CSP Agent Kit pairs the [CSP Agent Plugin](../README.md) with the
[CSP CLI](../../clients/cli/README.md) to turn lessons from agent sessions into shareable
**crafts**.

Install the plugin in your agent and run `/csp:setup` to install the CLI
and set up your workspace.

<!-- demo-button:start -->
[Get Started](get-started.md)
New here? [Watch the 3-minute demo](#watch-the-demo).
<!-- demo-button:end -->

- [Get started with CSP Agent Kit](get-started.md) to set up a workspace, capture a craft, and share it with readers you choose.
- [Agent Kit cheatsheet](cheatsheet.md) for setup and everyday commands.
- [Known limitations](LIMITATIONS.md) for supported Claude Code versions.
- [Install the CSP CLI on its own](../../clients/cli/README.md) for terminal workflows and [workspace configuration](../../clients/cli/docs/workspace/config.yml.md).
- [Store backends](../../docs/backends.md) for using a reference backend or building your own.
- [Python SDK](../../../sdk/README.md) and [CSP specification](../../../specification/README.md) for building clients and backends.
- [CSP Inspector](../../../tools/inspector/README.md) for exploring crafts and stores in a browser.

---

## How it works

When one agent learns something worth keeping, CSP saves it as a craft: a short, reusable lesson your whole team's agents can find and follow. Here is what that looks like when someone fixes a draft email written by their agent.

<!-- how-it-works:start -->
1. **You correct the agent.** It drafted a UK launch email. You reply with what works for UK buyers.
2. **The plugin spots the lesson.** It offers the correction as a craft hint, with a note on when it applies.
3. **You decide.** Create, Copy, or Ignore. Nothing is saved or shared until you choose.

![An agent conversation showing a correction to a UK launch email beside the resulting craft hint, with Create, Copy, and Ignore buttons.](../../../docs/assets/csp-craft-hints.webp)

:::tip[Then every agent can reuse it]
The next time anyone on your team drafts a UK launch email, their agent finds this craft and follows it. Nobody repeats the correction.
:::
<!-- how-it-works:end -->

---

## You stay in control of what agents share

CSP lets what one agent learned reach the rest of your team, with a person approving each step.

<!-- safety:start -->
- **You approve every destination.** Nothing is shared until a person approves where it goes. Each new store needs its own review.
- **Every craft is verified.** Imported crafts are [checked against their digest](../../../specification/spec/data-model.md), so you always get the exact revision that was published.
- **Audited on your side.** Crafts are audited on your side before an agent loads them, and shared copies are checked for secrets and prompt injection.
- **Nothing runs or changes on its own.** Attachments never run automatically, and a newer revision is an offer, never an automatic replacement.

:::note[Is it stable?]
Not yet. The [specification](../../../specification/README.md) is a pre-release draft at v0.19, so expect changes before the first release. The [roadmap](../../../specification/docs/ROADMAP.md) lists what is planned.
:::
<!-- safety:end -->

---

## Watch the demo

<!-- demo-video:start -->
The demo video is on the documentation website.
<!-- demo-video:end -->

---

## Plugin actions

The [Craft Sharing Protocol](../../../specification/README.md) defines how clients publish, find, and verify crafts.<br />
The plugin uses the CLI to capture lessons, prepare them for sharing, and find crafts.

| Step | What the plugin does |
| --- | --- |
| Hint | After a response, the plugin can suggest keeping a lesson, such as a correction you made. You decide whether to capture it. See [Configure plugin features](plugin-settings/configure-plugin-features.md). |
| Capture | Use [`/csp:capture`](crafts/capture-a-craft.md) to turn a hint, a file, or a lesson from a conversation into a local draft. |
| Share | Use [`/csp:share`](crafts/share-a-craft.md) to prepare and audit a copy for the destination's readers. Review that copy before publishing. |
| Discover | Use [`/csp:discover`](crafts/find-and-use-a-craft.md) to search your sources. You choose what to load, and CSP verifies and audits the selected revision. |
