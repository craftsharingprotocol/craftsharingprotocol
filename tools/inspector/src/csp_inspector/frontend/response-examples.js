const data = {
  "store": {
    "metadata": {
      "uri": "csp+demo://example/store",
      "name": "example-library",
      "description": "Crafts shared by the team",
      "tags": [
        "team"
      ],
      "guidelines": "Review a Craft before using it.",
      "curator": {
        "name": "Alice",
        "uri": "example.com/alice"
      }
    },
    "metadata_digest": "sha256:7e12fa8241a49adedb5775ed4b04ce2a6a5fef5ea1c453d39452e981f6684a6e",
    "audience": {
      "scope": "personal"
    }
  },
  "fetch": {
    "craft": {
      "revision": {
        "metadata": {
          "csp_spec": "0.19.0",
          "id": "craft_4z3gq4mysx9j79mr9dby5grfgq",
          "name": "hello-world",
          "description": "An example craft",
          "kinds": [
            "procedure"
          ],
          "applicability_contexts": [
            "Demonstrating CSP publication"
          ],
          "provenance": [
            {
              "action": "created",
              "at": "2026-10-21T00:00:00.000Z",
              "by": "github.com/your-username",
              "environment": {
                "csp.client.name": "sdk",
                "csp.client.version": "0.1.0"
              }
            }
          ]
        },
        "content": {
          "text": "Say hello.\n"
        },
        "manifest": {
          "csp_spec": "0.19.0",
          "craft_document": {
            "sha256": "ce9603f2a6ba0a413e3b7f1bfebbcb53dcc9065d7fa9aef3b69e4c166b4796d4",
            "size": 400
          },
          "assets": {
            "references/first-craft-signals.csv": {
              "executable": false,
              "media_type": "text/csv",
              "sha256": "a9c6aaab230b07e5529d2a87db4faff0572d3e156ec8d8497778b001b154086c",
              "size": 43
            }
          }
        },
        "digest": "sha256:c0ba0c0a09330b76224280cf67c9fb317cf0a8d08ab6dd9ae6692d6fc995f25f"
      },
      "index": {
        "csp_spec": "0.19.0",
        "default_revision_digest": "sha256:c0ba0c0a09330b76224280cf67c9fb317cf0a8d08ab6dd9ae6692d6fc995f25f",
        "deprecated": {
          "at": "2026-10-21T00:00:00.000Z",
          "by": "example.com/alice",
          "reason": "Use the new greeting"
        },
        "id": "craft_4z3gq4mysx9j79mr9dby5grfgq",
        "revisions": {
          "sha256:c0ba0c0a09330b76224280cf67c9fb317cf0a8d08ab6dd9ae6692d6fc995f25f": {
            "by": "example.com/alice",
            "published_at": "2026-10-21T00:00:00.000Z"
          }
        },
        "updated_at": "2026-10-21T00:00:00.000Z"
      },
      "index_digest": "sha256:4dc58f8d9c2bd393d2e204316593df956e652e0c5bd792e860e229c924ea90d8"
    }
  },
  "search": {
    "hits": [
      {
        "craft": {
          "uri": "csp+demo://example/store#craft_4z3gq4mysx9j79mr9dby5grfgq",
          "revision": {
            "digest": "sha256:c0ba0c0a09330b76224280cf67c9fb317cf0a8d08ab6dd9ae6692d6fc995f25f",
            "metadata": {
              "name": "hello-world",
              "description": "An example craft",
              "kinds": [
                "procedure"
              ],
              "applicability_contexts": [
                "Demonstrating CSP publication"
              ]
            },
            "authors": [
              "github.com/your-username"
            ]
          },
          "updated_at": "2026-10-21T00:00:00.000Z",
          "deprecated": true
        },
        "matches": [
          {
            "field": "name",
            "text": "hello-world"
          }
        ],
        "matches_truncated": false
      }
    ],
    "skipped": [],
    "errors": []
  },
  "storeUpdate": {
    "store": {
      "metadata_digest": "sha256:03ae10777160daac8714f461ca3dd31ceae3f8b6299bad84008b7103665e6ba8"
    }
  },
  "storeCreate": {
    "store": {
      "uri": "csp+demo://example/inspector-by5grfgq",
      "metadata_digest": "sha256:81d00e00a8d1be9357ea12893d0307406a60a3f2f2cdd9d64146b44bd3b9784d",
      "audience": {
        "scope": "personal"
      }
    }
  }
};

export const fetched = data.fetch;
const {index, index_digest} = fetched.craft;
const mutation = {craft: {index, index_digest}};
const {deprecated, ...publishedIndex} = index;
const updatedRevision = "sha256:3280dd92f15da2e851e806acd172363a9cd2ea36d696dbc90aa14eac04f60202";
const updatedAt = "2026-10-22T00:00:00.000Z";
const updatedIndex = {
  ...publishedIndex,
  default_revision_digest: updatedRevision,
  updated_at: updatedAt,
  revisions: {...index.revisions, [updatedRevision]: {by: "example.com/alice", published_at: updatedAt}},
};
const deprecatedAt = "2026-10-23T00:00:00.000Z";
const deprecatedIndex = {...updatedIndex, updated_at: deprecatedAt, deprecated: {...deprecated, at: deprecatedAt}};
const undeprecatedIndex = {...updatedIndex, updated_at: "2026-10-24T00:00:00.000Z"};
const store = data.store.metadata.uri;
const {manifest} = fetched.craft.revision;
const path = "references/first-craft-signals.csv";
export const responses = {
  "auth/whoami": {user_uri: "github.com/alice"},
  "stores/resolve": {store: data.store},
  "stores/search": {hits: [{store: {uri: store, browser_url: "https://example.com/team/crafts"}},
    {store: {uri: "csp+demo://team/library"}}]},
  "crafts/fetch": fetched,
  "crafts/assets/fetch": {asset: {size: manifest.assets[path].size, text: "signal_id,next_step\nexample,Draft a lesson\n"}},
  "crafts/search": data.search,
  "crafts/list": {crafts: data.search.hits.map(({craft: {uri, revision: {digest, metadata: {name, kinds}}, updated_at, deprecated}}) =>
    ({uri, revision: {digest, metadata: {name, kinds}}, updated_at, deprecated, default_revision_revoked: false}))},
  "crafts/publish": {craft: {index: publishedIndex, index_digest: "sha256:8cf1d051da34ac0c44816225ea36649d4db14751dcab62a52dfa492139e63193"}},
  "crafts/update": {craft: {index: updatedIndex, index_digest: "sha256:b41e5b3004056fe56f2d658e033beb10b424b78a42dec2e930259e7bd552e9ae"}},
  "crafts/deprecate": {craft: {index: deprecatedIndex, index_digest: "sha256:1f1ecb3e77842d02f2ff22e4e46e0a9895b19f6dc158bd752db7c74b8b3f3e51"}},
  "crafts/undeprecate": {craft: {index: undeprecatedIndex, index_digest: "sha256:55c07ad3253993b387bbd5a36879c30d10513e42889042df78c8cf02a64b60da"}},
  "crafts/revisions/revoke": mutation,
  "crafts/revisions/unrevoke": mutation,
  "crafts/delete": {
    craft: {tombstone: {csp_spec: index.csp_spec, id: index.id, "updated_at": "2026-10-02T08:00:00.000Z",
      deleted: {at: "2026-10-02T08:00:00.000Z", by: "github.com/your-username", reason: "Published to the wrong store"}}},
  },
  "crafts/revisions/delete": mutation,
  "stores/create": data.storeCreate,
  "stores/update": data.storeUpdate,
};
