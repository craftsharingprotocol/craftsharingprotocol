import {examples, fetched} from "../support/fixtures.mjs";

export {discovery, examples, fetched, result, uri, revision} from "../support/fixtures.mjs";

const referenceEvidence = [{kind: "artifact", summary: "No duplicate charges occurred in 100 retries.", result: "success",
  allowed_audience: {scope: "public"}, references: [
    {type: "url", value: "https://ci.example.com/runs/123"},
    {type: "file", value: "references/retry-results.json"},
  ]}];

function assetLink(path, size) {
  const method = "crafts/assets/fetch";
  const {craft_uri} = examples[method];
  return {method, params: {craft_uri, path, accept: ["url"]}, result: {
    asset: {size, url: "https://storage.example/object?temporary-access=example"},
  }};
}

export const responseExamples = {
  evidence: {method: "crafts/fetch", result: {
    ...fetched,
    craft: {...fetched.craft, revision: {...fetched.craft.revision, metadata: {...fetched.craft.revision.metadata, evidence: referenceEvidence}}},
  }},
  "file-link": assetLink("content/large.png", 12_000_000),
  "preview-image": assetLink("content/image.png", 1_048_576),
  "preview-unsupported": assetLink("content/unknown.bin", 1_048_576),
  empty: {method: "crafts/search", result: {hits: [], skipped: [], errors: []}},
  large: {method: "stores/search", params: {limit: 101}, result: {
    hits: Array.from({length: 101}, (_, index) => ({store: {
      uri: `csp+demo://example/store-${index + 1}`,
      browser_url: `https://example.com/${"x".repeat(200)}/store-${index + 1}`,
    }})),
  }},
};
