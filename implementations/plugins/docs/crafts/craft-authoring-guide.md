---
sidebar_position: 4
---
# Craft Authoring Guide

A good craft is a short, domain-specific hint that tells an agent when to act
and what to do. Skip generic advice the model already knows. When an external
source owns the answer, point the agent to that source and say when to check it.
For example, if a CSP setting seems to be ignored, run `csp config get` to see
its effective value before editing the config file.

The CSP capture skill’s [authoring rules](../../csp/skills/capture/craft-authoring-guide.md)
cover scope, naming, and descriptions. Its [body rules](../../csp/skills/capture/craft-authoring-body.md)
explain when the description alone is enough.
