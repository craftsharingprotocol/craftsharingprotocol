---
sidebar_position: 12
---
# auditors.yml

The audit pipeline, stored at `~/.csp/vault/config/auditors.yml`. Every registered auditor runs on every audit, and every auditor must clear the craft. A missing or empty registry is an error. `csp init workspace` creates the registry with the default `security` auditor when the file is absent. It never replaces an existing file. Edit this file by hand to add, change, or remove auditors.

```yaml
schema_version: 1
auditors:
  company-policy:
    command: ["bash", "company-policy.sh"]
    version: "3"
    timeout: 60
```

`command` is an argument list executed without a shell. It runs from the directory that holds `auditors.yml`. A relative path resolves against that directory, and a bare name is looked up on `PATH`. Run shell scripts through `bash` instead of relying on the executable bit. An auditor runs with your permissions and environment, so register only programs you trust.

`csp init workspace --check` reports a missing or invalid registry and any auditor whose program cannot be found. For the default `security` auditor it prints the exact command to write, such as after an upgrade moves the Python interpreter. CSP never edits this file itself.

CSP cannot detect edits to a script, its dependencies, or a service it calls. Change `version` whenever any of them change. It is recorded with each result.

Changing this file does not invalidate saved audit results. Run `csp craft audit` after changing it. See [Reuse and registry changes](audit-records.md#reuse-and-registry-changes).

For setup and verification steps, see [Set up your auditor](set-up-your-auditor.md).

## Agent host

The default `security` auditor runs an isolated agent on Claude Code, Codex, or Devin. Without `--host`, it uses the agent session it runs in. Outside a session it uses the first installed host, in the order `claude`, `codex`, `devin`. Add `--host` to pin one. Register the auditor again with another host to require both agents to clear every craft:

```yaml
schema_version: 1
auditors:
  security:
    command: ["/path/to/python3", "-m", "csp.workflow.security_auditor", "--host", "claude"]
    version: "1"
  security-codex:
    command: ["/path/to/python3", "-m", "csp.workflow.security_auditor", "--host", "codex"]
    version: "1"
```

Each pinned host must be installed and signed in. A host that cannot run fails the audit.

<!-- generated:auditors.schema.json BEGIN -->
<!-- Rendered from the Pydantic models by `make schemas`. Edits between the markers are overwritten. -->

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `schema_version` | integer | yes | must be `1` | auditors.yml format version. |
| `auditors` | map of object | yes |  | Registered auditors, keyed by a caller-chosen id. |

**`auditors.*`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `command` | string[] | yes | min 1 item | Argv executed without a shell from the registry directory. Relative paths resolve against that directory and bare names against PATH. |
| `version` | string | yes | min 1 char | Implementation version. Change it whenever the code, prompts, dependencies, or policy change. |
| `timeout` | number | no | greater than 0; default `500.0` | Maximum elapsed seconds for one invocation. |

<!-- generated:auditors.schema.json END -->

## Request

CSP writes one UTF-8 JSON document to the auditor's stdin and closes it. `craft_path` is a staged copy of the craft. Supporting files are staged without execute permission, and `executable` reports the permission the revision declares. `files` lists exactly the staged files, which can be a subset of the manifest.

`destinations` names the stores a working copy is about to be published to, with the conditions each store reported, including its `store_audience`. Scopes are not ordered, so check each destination on its own. It is empty when CSP audits a craft for local use, such as before `csp craft show`. The default `security` auditor flags content that the clean audience rules mark unsafe for any destination.

```json
{
  "schema_version": 1,
  "craft_path": "/home/user/.csp/.scratch/audit/run-x/revision",
  "revision": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "files": {
    "CRAFT.md": {"sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "executable": false},
    "craft_manifest.json": {"sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "executable": false}
  },
  "destinations": {
    "csp+https://github.com/example/team-crafts": {
      "store_metadata_digest": "sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
      "store_audience": {"scope": "organization"}
    }
  }
}
```

<!-- generated:auditor_request.schema.json BEGIN -->
<!-- Rendered from the Pydantic models by `make schemas`. Edits between the markers are overwritten. -->

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `schema_version` | integer | yes | must be `1` | Auditor protocol version. |
| `craft_path` | string | yes | min 1 char | Absolute path to the CSP-owned staged craft. |
| `revision` | string | yes | pattern `^sha256:[0-9a-f]{64}$` | Digest of the audited revision. |
| `files` | map of object | yes |  | Exact inspected selection, including the manifest. |
| `destinations` | map of object | yes |  | Stores the craft is being prepared for publication to, keyed by store URI, with the conditions each reported. Empty when the craft is audited for local use. |

**`files.*`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `sha256` | string | yes | pattern `^[0-9a-f]{64}$` |  |
| `executable` | boolean | yes |  |  |

**`destinations.*`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `store_metadata_digest` | string | yes | pattern `^sha256:[0-9a-f]{64}$` |  |
| `store_audience` | object | no |  |  |

**`destinations.*.store_audience`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `scope` | string | yes | one of `personal`, `shared`, `organization`, `public` |  |

<!-- generated:auditor_request.schema.json END -->

## Response

A completed assessment writes exactly one JSON document to stdout and exits `0`. A blocking assessment also exits `0`. Each finding must name a file from the request. To block the whole craft, set `cleared` to `false` with no findings and explain why in `message`. A critical finding blocks the craft even when `cleared` is `true`.

```json
{
  "schema_version": 1,
  "cleared": false,
  "findings": [
    {
      "file": "CRAFT.md",
      "severity": "critical",
      "category": "company-policy",
      "description": "Deployment targets an unapproved destination."
    }
  ],
  "message": "Company policy check blocked this craft."
}
```

Write diagnostics to stderr. A nonzero exit, a timeout, more than 1 MiB on stdout, or a malformed response is an execution failure, even when stdout holds valid JSON. A failure never clears a craft. CSP keeps the first 64 KiB of stderr for the error report.

A minimal shell auditor. It clears only when the scan ran and found nothing, and exits nonzero when it cannot read the request or the files:

```bash
#!/usr/bin/env bash
craft_path=$(jq -er .craft_path) || { echo "cannot read craft_path from the request" >&2; exit 1; }
grep -rq "deploy.example.com" "$craft_path"
case $? in
  0) echo '{"schema_version":1,"cleared":false,"findings":[],"message":"Unapproved deployment target."}' ;;
  1) echo '{"schema_version":1,"cleared":true,"findings":[],"message":""}' ;;
  *) echo "could not scan $craft_path" >&2; exit 1 ;;
esac
```

<!-- generated:auditor_response.schema.json BEGIN -->
<!-- Rendered from the Pydantic models by `make schemas`. Edits between the markers are overwritten. -->

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `schema_version` | integer | yes | must be `1` | Auditor protocol version. |
| `cleared` | boolean | yes |  | Whether this auditor clears the craft. |
| `findings` | object[] | yes |  | What this auditor flagged. |
| `message` | string | yes |  | Summary of the assessment or the reason it blocked. |

**`findings[]`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `file` | string | yes | pattern `^(?!/)(?!.*\\)(?!.*(?:^\|/)\.{1,2}(?:/\|$))[^/\u0000]+(?:/[^/\u0000]+)*$` | Inspected file the finding concerns, relative to the craft. |
| `severity` | string | yes | one of `warning`, `critical` | A critical finding blocks clearance. |
| `category` | string | yes | min 1 char | Kind of risk, such as a secret or company policy. |
| `description` | string | yes | min 1 char | What the auditor found and why it matters. |

<!-- generated:auditor_response.schema.json END -->
