## Audience rules

### Every audience

- Unsafe: secrets, credentials, private keys, and authentication material. Never copy them into preferences, findings, or questions.
- Unsafe: values in instructions or examples that differ per user or environment, such as personal paths and account names. Generalize them or use local preferences.

### `personal`

Only the individual owner can read the store.

- Keep: useful domain details the owner is authorized to retain here.

### `shared`

Selected people, groups, or both can read the store.

- Keep: useful terminology, hostnames, links, system and project names, dataset names, shared configuration, and operational details every selected reader is entitled to see or can reach.
- Unsafe: details restricted to a subset of those readers.

### `organization`

Members across the company or enterprise boundary can read the store.

- Keep: organization-wide terminology and details every member is entitled to see or can reach, in the same categories as `shared`.
- Unsafe: customer, team, or project details restricted to a narrower group.

### `public`

Anyone on the open internet can read the craft without authentication.

- Keep: useful public terminology and examples authorized for redistribution.
- Unsafe: nonpublic organization, customer, project, infrastructure, and dataset names, hostnames, URLs, configuration, and operational details. Replace them with safe examples or preferences, even when essential to the technique.

