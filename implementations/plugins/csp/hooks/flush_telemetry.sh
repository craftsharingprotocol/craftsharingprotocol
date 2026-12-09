#!/bin/bash
# CSP SessionStart + SessionEnd Hook - flush any completed day of anonymous
# telemetry that is queued locally.
#
# All the logic (opt-in gate, rollup, batching, the POST, draining the queue)
# lives in `csp telemetry send`
# (implementations/clients/cli/src/csp/workflow/telemetry.py) -- that's the single source of truth,
# so this hook is only a trigger.
#
# Registered on both boundaries deliberately. SessionEnd alone loses a queue
# whose session was killed rather than ended; SessionStart alone delays every
# send by one session. A workspace lock serializes workers, and only
# confirmed batches are removed from the queue.
#
# Deliberately silent, including on failure. This is an exception to the
# repo's "Hook Exit Codes" review rule, which exists to stop hooks swallowing
# real, actionable precondition failures. Telemetry not leaving the machine is
# not one: it is invisible to the user by design, must never interrupt a
# session, and Claude Code ignores SessionEnd exit codes entirely.
set -euo pipefail

if ! command -v csp &>/dev/null; then
  exit 0
fi

csp telemetry send --background >/dev/null 2>&1 || true

exit 0
