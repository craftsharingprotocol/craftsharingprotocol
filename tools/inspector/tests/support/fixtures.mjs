import {readFileSync} from "node:fs";
import {fetched, responses} from "../../src/csp_inspector/frontend/response-examples.js";

export {fetched};

const read = path => JSON.parse(readFileSync(new URL(path, import.meta.url), "utf8"));
export const contract = read("../../../../specification/spec/openrpc.json");
const backend = read("./examples.json");
export const uri = backend.examples["crafts/fetch"]["craft_uri"];
export const revision = fetched.craft.revision.digest;
export const examples = {...backend.examples,
  "crafts/assets/fetch": {...backend.examples["crafts/assets/fetch"], "craft_uri": `${uri}@${revision}`}};
export const errorNames = Object.fromEntries(Object.entries(contract.components.errors).map(([name, error]) => [error.code, name]));
const localErrors = read("../../../../sdk/error_codes.json")["operation-errors"];
const namedErrors = {...contract["x-csp-errors"], ...contract["x-csp-client-errors"], ...localErrors,
  ...Object.fromEntries(contract["x-csp-jsonrpc-errors"].filter(error => error.name).map(error => [error.name, error]))};
// The same table the server sends: named errors by name, unnamed JSON-RPC errors by number.
export const errorActionText = Object.fromEntries([
  ...Object.entries(namedErrors).map(([name, error]) => [name, contract["x-csp-error-actions"][error.action]]),
  ...contract["x-csp-jsonrpc-errors"].filter(error => !error.name).map(error => [String(error.code), contract["x-csp-error-actions"][error.action]]),
]);
export const searchFailures = contract["x-csp-search-failures"];
export const discovery = {
  discovery_document: contract,
  methods: contract.methods.map(method => method.name),
  read_methods: backend.read_methods,
  parameters: Object.fromEntries(contract.methods.map(method => [method.name, method.params])),
  schemas: contract.components.schemas,
  examples, max_file_bytes: 33554432, error_names: errorNames, error_action_text: errorActionText, search_failures: searchFailures,
};
export function result(method, params) {
  if (method === "rpc.discover") return contract;
  if (method === "crafts/assets/fetch") {
    const file = examples["crafts/publish"].revision.assets?.[params.path];
    if (!file) throw new Error(`No fixture file: ${params.path}`);
    const bytes = Object.hasOwn(file, "text") ? Buffer.from(file.text, "utf8") : Buffer.from(file.base64, "base64");
    const content = Object.hasOwn(file, "text") ? {text: file.text} : {base64: file.base64};
    return {asset: {size: bytes.length, ...content}};
  }
  if (!Object.hasOwn(responses, method)) throw new Error(`No response fixture: ${method}`);
  return responses[method];
}
