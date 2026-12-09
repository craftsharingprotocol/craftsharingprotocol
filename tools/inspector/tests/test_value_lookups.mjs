import {createTestInspector, tick} from "./support/application.mjs";
import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

import {contract} from "./support/fixtures.mjs";
const uri = "csp+demo://example/store#craft_4z3gq4mysx9j79mr9dby5grfgq";
const digest = "sha256:" + "a".repeat(64);
const state = {craft: {index_digest: digest, revision: {digest, manifest: {craft_document: {}}, content: {text: ""}},
  index: {revisions: {[digest]: {by: "github.com/alice"}}}}};
const summary = (uri, name) => ({uri, revision: {digest, metadata: {name}}});
let dom, window, document, inspector, calls, respond;
const node = id => document.getElementById(id);
function open(label) {
  const value = params();
  const path = label.includes("publisher") ? ["by"]
    : {"Fetch Craft URIs": ["craft_uri"], "Fetch Store URIs": ["store_uri"], "Fetch index digest": ["expected_index_digest"],
      "Fetch asset paths": ["path"], "Fetch default revision files": ["revision", "document"],
      "Fetch store metadata digest": ["expected_metadata_digest"]}[label];
  const button = inspector.lookups.lookupControl(path);
  assert.ok(button, label);
  document.body.append(button);
  button.click();
  return button;
}
const click = async label => {
  if (node("request-lookups").hidden || ![...node("lookup-actions").children].some(item => item.getAttribute("aria-label") === label)) open(label);
  const button = [...node("lookup-actions").children].find(item => item.getAttribute("aria-label") === label);
  assert.ok(button, label);
  button.click();
  await tick();
};
const params = () => JSON.parse(node("params").value);
function edit(value) {
  node("params").value = JSON.stringify(value);
  node("params").dispatchEvent(new window.Event("input"));
}

beforeEach(async () => {
  calls = [];
  respond = async () => ({jsonrpc: "2.0", id: 1, result: state});
  const fetch = async (url, options) => {
    if (url === "/api/methods") return {ok: true, json: async () => ({
      methods: contract.methods.map(item => item.name),
      read_methods: ["rpc.discover", "crafts/search", "crafts/fetch", "crafts/assets/fetch", "stores/resolve", "stores/search"],
      parameters: Object.fromEntries(contract.methods.map(item => [item.name, item.params])),
      schemas: contract.components.schemas,
      error_names: {1012: "Revoked"},
      examples: {"crafts/fetch": {"craft_uri": uri}, "crafts/update": {"craft_uri": uri, by: "github.com/me", expected_index_digest: "old"}},
    })};
    const request = JSON.parse(options.body);
    calls.push({url, ...request});
    const body = await respond(request);
    return {ok: true, json: async () => body};
  };
  ({dom, window, document, inspector} = createTestInspector(fetch));
  await inspector.methods.loadMethods();
});
afterEach(() => dom.window.close());

test("store metadata digest lookup resolves only on Fetch and preserves replacement fields", async () => {
  inspector.methods.select("stores/update");
  const metadata = {name: "Edited store", description: "My unsent change"};
  const before = {"store_uri": "csp+demo://example/store", metadata: metadata, expected_metadata_digest: "old"};
  edit(before);
  open("Fetch store metadata digest");
  assert.deepEqual(calls, []);
  respond = async () => ({result: {store: {metadata: {name: "Current store", description: "Reviewed server data"}, metadata_digest: digest, audience: {scope: "personal"}}}});
  await click("Fetch store metadata digest");
  assert.deepEqual(calls, [{url: "/api/request", method: "stores/resolve", params: {"store_uri": before["store_uri"]}}]);
  assert.deepEqual(params(), before);
  assert.match(node("lookup-values").textContent, /Reviewed server data/);
  assert.equal(node("lookup-values").querySelector("small").textContent,
    JSON.stringify({name: "Current store", description: "Reviewed server data"}, null, 2));
  node("lookup-query").value = "Reviewed";
  node("lookup-query").dispatchEvent(new window.Event("input"));
  assert.equal(node("lookup-values").querySelector("small mark").textContent, "Reviewed");
  node("lookup-values").firstChild.click();
  assert.deepEqual(params(), {...before, expected_metadata_digest: digest});
  assert.equal(calls.length, 1);
});

test("store digest choices cannot outlive edits or a change of target store", async () => {
  inspector.methods.select("stores/update");
  const before = {"store_uri": "csp+demo://example/store", metadata: {name: "My draft"}, expected_metadata_digest: "old"};
  edit(before);
  respond = async () => ({result: {store: {metadata: {name: "Current store"}, metadata_digest: digest}}});
  await click("Fetch store metadata digest");
  const stale = node("lookup-values").firstChild;
  const changed = {...before, "store_uri": "csp+demo://other/store"};
  edit(changed);
  stale.click();
  assert.deepEqual(params(), changed);
  open("Fetch store metadata digest");
  assert.equal(node("lookup-values").children.length, 0);
  assert.equal(calls.length, 1);
  let release;
  respond = () => new Promise(resolve => { release = resolve; });
  await click("Fetch store metadata digest");
  const edited = {...changed, metadata: {name: "Newer draft"}};
  edit(edited);
  release({result: {store: {metadata: {name: "Current store"}, metadata_digest: digest}}});
  await tick();
  assert.deepEqual(params(), edited);
  assert.equal(node("lookup-values").children.length, 0);
});

test("store digest lookup requires a target and preserves drafts on read failure", async () => {
  inspector.methods.select("stores/update");
  for (const store of ["", "<store_uri>"]) {
    const before = {"store_uri": store, metadata: {name: "My draft"}, expected_metadata_digest: "old"};
    edit(before);
    await click("Fetch store metadata digest");
    assert.match(node("lookup-status").textContent, /Choose a Store URI/);
    assert.deepEqual(params(), before);
  }
  assert.deepEqual(calls, []);
  const before = {"store_uri": "csp+demo://example/store", metadata: {name: "My draft"}, expected_metadata_digest: "old"};
  edit(before);
  respond = async () => ({error: {code: 1001, message: "No access"}});
  await click("Fetch store metadata digest");
  assert.match(node("lookup-status").textContent, /No access/);
  assert.deepEqual(params(), before);
  assert.equal(node("lookup-values").children.length, 0);
  inspector.state.readableMethods.delete("stores/resolve");
  assert.equal(inspector.lookups.lookupControl(["expected_metadata_digest"]), null);
});

function openBatch(path) {
  const button = inspector.lookups.lookupControl(path);
  assert.ok(button);
  document.body.append(button);
  button.click();
  return button;
}

test("batch Craft lookup uses the selected request's store and isolates its cached choices", async () => {
  inspector.methods.select("crafts/fetch");
  const first = {"craft_uri": uri, note: "keep first"};
  const second = {"craft_uri": uri.replace("example/store", "other/store"), note: "keep second"};
  edit([first, second]);
  const button = openBatch([1, "craft_uri"]);
  assert.equal(button.getAttribute("aria-label"), "Fetch Craft URIs for request 2");
  assert.equal(node("lookup-store").value, "csp+demo://other/store");
  assert.deepEqual(calls, []);
  const chosen = "csp+demo://other/store#craft_00000000008008000000000000";
  respond = async () => ({result: {hits: [{craft: summary(chosen, "Other Craft")}]}});
  await click("Fetch Craft URIs");
  assert.deepEqual(calls[0].params, {"store_uris": ["csp+demo://other/store"]});
  node("lookup-values").firstChild.click();
  assert.deepEqual(params(), [first, {...second, "craft_uri": chosen}]);
  openBatch([0, "craft_uri"]);
  assert.equal(node("lookup-store").value, "csp+demo://example/store");
  assert.equal(node("lookup-values").children.length, 0);
  assert.equal(calls.length, 1);
});

test("batch Store search preserves an array-valued field and its sibling request", async () => {
  inspector.methods.select("crafts/search");
  const first = {"store_uris": ["csp+demo://first/store"], query: {text: "first"}};
  const second = {"store_uris": ["csp+demo://second/store"], query: {text: "second"}};
  edit([first, second]);
  openBatch([1, "store_uris"]);
  respond = async () => ({result: {hits: [{store: {uri: "csp+demo://selected/store"}}]}});
  await click("Fetch Store URIs");
  node("lookup-values").firstChild.click();
  assert.deepEqual(params(), [first, {...second, "store_uris": ["csp+demo://selected/store"]}]);
});

test("batch file lookup pins and updates only its own request", async () => {
  inspector.methods.select("crafts/assets/fetch");
  const first = {"craft_uri": uri, path: "content/first.md"};
  const second = {"craft_uri": uri.replace("example/store", "second/store"), path: "content/second.md"};
  edit([first, second]);
  const manifest = {craft_document: {}, assets: {"content/chosen.png": {}}};
  respond = async () => ({result: {...state, craft: {...state.craft, revision: {...state.craft.revision, manifest}}}});
  openBatch([1, "path"]);
  await click("Fetch asset paths");
  assert.deepEqual(calls.map(call => call.params), [
    {"craft_uri": second["craft_uri"]},
  ]);
  [...node("lookup-values").children].find(button => button.textContent === "content/chosen.png").click();
  assert.deepEqual(params(), [first, {"craft_uri": second["craft_uri"] + "@" + digest, path: "content/chosen.png"}]);
  assert.equal(calls.length, 1);
});

test("reordering a batch while a lookup is pending cannot overwrite either request", async () => {
  inspector.methods.select("crafts/fetch");
  const batch = [{"craft_uri": uri}, {"craft_uri": uri.replace("example/store", "other/store")}];
  edit(batch);
  let release;
  respond = () => new Promise(resolve => { release = resolve; });
  openBatch([1, "craft_uri"]);
  const pending = inspector.lookups.lookupValuesFor("craft", [1, "craft_uri"]);
  edit([...batch].reverse());
  release({result: {hits: [{craft: summary(uri, "Stale choice")}]}});
  await pending;
  assert.deepEqual(params(), [...batch].reverse());
  assert.equal(node("request-lookups").hidden, true);
  assert.equal(node("lookup-values").children.length, 0);
});

test("method navigation, opening lookups, focus, and typing never fetch values", () => {
  for (const method of ["crafts/fetch", "crafts/update", "crafts/publish", "crafts/assets/fetch"]) {
    inspector.methods.select(method);
    open("Fetch Craft URIs");
    node("lookup-store").focus();
    node("lookup-store").value = "csp+demo://typed/store";
    node("lookup-store").dispatchEvent(new window.Event("input"));
    node("lookup-query").value = "typed";
    node("lookup-query").dispatchEvent(new window.Event("input"));
  }
  assert.deepEqual(calls, []);
});

test("Craft lookup requires its Store URI before Fetch and places local search after Fetch", async () => {
  inspector.methods.select("crafts/fetch");
  open("Fetch Craft URIs");
  const store = node("lookup-store"), query = node("lookup-query"), actions = node("lookup-actions");
  assert.equal(store.required, true);
  assert.equal(query.hidden, true);
  assert.ok(store.compareDocumentPosition(actions) & window.Node.DOCUMENT_POSITION_FOLLOWING);
  assert.ok(actions.compareDocumentPosition(query) & window.Node.DOCUMENT_POSITION_FOLLOWING);
  store.value = "   ";
  store.dispatchEvent(new window.Event("input"));
  assert.equal(actions.firstChild.disabled, true);
  await click("Fetch Craft URIs");
  assert.equal(calls.length, 0);
  await inspector.lookups.lookupValuesFor("craft", ["craft_uri"]);
  assert.equal(calls.length, 0);
  assert.match(node("lookup-status").textContent, /Enter a Store URI/);
  store.value = "csp+demo://example/store";
  store.dispatchEvent(new window.Event("input"));
  assert.equal(actions.firstChild.disabled, false);
});

test("Craft search highlights literal matches locally without hiding results or sending calls", async () => {
  inspector.methods.select("crafts/fetch");
  const original = node("params").value;
  open("Fetch Craft URIs");
  respond = async () => ({result: {hits: [{craft: summary(uri, "<img src=x>")}, {craft: summary(uri, "Other")}], skipped: [{reason: "result_limit"}], errors: []}});
  await click("Fetch Craft URIs");
  assert.deepEqual(calls, [{url: "/api/request", method: "crafts/search", params: {"store_uris": ["csp+demo://example/store"]}}]);
  assert.equal(node("lookup-query").hidden, false);
  node("lookup-query").value = "<IMG src=x>";
  node("lookup-query").dispatchEvent(new window.Event("input"));
  node("lookup-query").dispatchEvent(new window.KeyboardEvent("keydown", {key: "Enter", bubbles: true}));
  assert.equal(node("lookup-values").querySelector("mark").textContent, "<img src=x>");
  assert.equal(node("lookup-values").children.length, 2);
  assert.equal(node("params").value, original);
  assert.match(node("lookup-status").textContent, /Incomplete results/);
  assert.equal(node("lookup-values").querySelector("img"), null);
  assert.equal(node("lookup-filter"), null);
  assert.ok([...node("lookup-values").children].every(button => !button.hidden));
  node("lookup-query").value = "";
  node("lookup-query").dispatchEvent(new window.Event("input"));
  assert.equal(node("lookup-values").querySelector("mark"), null);
  node("lookup-values").firstChild.click();
  assert.equal(params()["craft_uri"], uri);
  assert.equal(calls.length, 1);
});

test("index digests and publisher history require separate reads and selections", async () => {
  inspector.methods.select("crafts/update");
  await click("Fetch index digest");
  assert.equal(params().expected_index_digest, "old");
  assert.equal(calls[0].method, "crafts/fetch");
  node("lookup-values").firstChild.click();
  assert.equal(params().expected_index_digest, digest);
  await click("Fetch publisher history");
  assert.equal(params().by, "github.com/me");
  assert.match(node("lookup-values").getAttribute("aria-description"), /authenticated publisher/);
  node("lookup-values").firstChild.click();
  assert.equal(params().by, "github.com/alice");
  assert.equal(calls.length, 2);
});

test("revision deletion retries look up the current index when the default is revoked", async () => {
  inspector.methods.select("crafts/revisions/delete");
  const unpinned = uri.replace("/store#", "/team@store#");
  const deleted = `${unpinned}@sha256:${"b".repeat(64)}`;
  edit({"craft_uri": deleted, expected_index_digest: "old"});
  respond = async request => request.params["craft_uri"] === unpinned
    ? {error: {code: 1012, message: "revoked", data: {default_revision_digest: digest}}}
    : {result: state};
  await click("Fetch index digest");
  assert.deepEqual(calls.map(call => call.params["craft_uri"]), [unpinned, `${unpinned}@${digest}`]);
  node("lookup-values").firstChild.click();
  assert.equal(params().expected_index_digest, digest);
  assert.equal(params()["craft_uri"], deleted);
});

test("every fetched value list has local search, including digests, publishers, and store search results", async () => {
  for (const [label, method, result, query] of [
    ["Fetch index digest", "crafts/update", state, "sha256"],
    ["Fetch publisher history", "crafts/update", state, "alice"],
    ["Fetch Store URIs", "stores/resolve", {hits: [{store: {uri: "csp+demo://example/store"}}]}, "example"],
  ]) {
    inspector.methods.select(method);
    respond = async () => ({result});
    await click(label);
    const count = calls.length;
    assert.equal(node("lookup-query").hidden, false);
    assert.ok(node("lookup-actions").compareDocumentPosition(node("lookup-query")) & window.Node.DOCUMENT_POSITION_FOLLOWING);
    node("lookup-query").value = query;
    node("lookup-query").dispatchEvent(new window.Event("input"));
    assert.equal(node("lookup-values").querySelector("mark").textContent, query);
    assert.ok([...node("lookup-values").children].every(button => !button.hidden));
    node("lookup-close").click();
    open(label);
    assert.equal(node("lookup-query").value, query);
    assert.equal(node("lookup-values").querySelector("mark").textContent, query);
    assert.equal(calls.length, count);
  }
  assert.equal(calls.at(-1).method, "stores/search");
  assert.deepEqual(calls.at(-1).params, {});
  assert.equal(node("lookup-store").hidden, true);
});

test("Store URI choices start with Fetch and reveal search only after fetching results", async () => {
  inspector.methods.select("stores/resolve");
  open("Fetch Store URIs");
  assert.equal(node("lookup-store").hidden, true);
  assert.equal(node("lookup-query").hidden, true);
  assert.equal(calls.length, 0);
  respond = async () => ({result: {hits: [{store: {uri: "csp+demo://first/store"}}, {store: {uri: "csp+demo://second/store"}}]}});
  await click("Fetch Store URIs");
  assert.deepEqual(calls, [{url: "/api/request", method: "stores/search", params: {}}]);
  assert.equal(node("lookup-query").hidden, false);
  node("lookup-query").value = "second";
  node("lookup-query").dispatchEvent(new window.Event("input"));
  assert.equal(node("lookup-values").querySelector("mark").textContent, "second");
  assert.equal(node("lookup-values").children.length, 2);
  assert.equal(calls.length, 1);
  node("lookup-values").lastChild.click();
  assert.equal(params()["store_uri"], "csp+demo://second/store");
});

test("reopening fetched values preserves choices and selections without another call", async () => {
  inspector.methods.select("crafts/update");
  await click("Fetch index digest");
  node("lookup-close").click();
  open("Fetch index digest");
  assert.equal(node("lookup-values").firstChild.textContent, digest);
  assert.equal(node("lookup-status").textContent, "1 values");
  node("lookup-values").firstChild.click();
  assert.equal(params().expected_index_digest, digest);
  open("Fetch index digest");
  assert.equal(node("lookup-values").children.length, 1);
  assert.equal(calls.length, 1);
  inspector.methods.select("crafts/fetch");
  inspector.methods.select("crafts/update");
  open("Fetch index digest");
  assert.equal(node("lookup-values").children.length, 1);
  assert.equal(calls.length, 1);
  edit({...params(), "craft_uri": uri.replace("example", "other")});
  open("Fetch index digest");
  assert.equal(node("lookup-values").children.length, 0);
  assert.equal(calls.length, 1);
});

test("cached searches retain scope and text, and Fetch explicitly refreshes results", async () => {
  inspector.methods.select("crafts/fetch");
  open("Fetch Craft URIs");
  node("lookup-store").value = "csp+demo://custom/store";
  respond = async () => ({result: {hits: [{craft: summary(uri, "Retry")}], skipped: [{}]}});
  await click("Fetch Craft URIs");
  node("lookup-query").value = "retry";
  node("lookup-query").dispatchEvent(new window.Event("input"));
  node("lookup-close").click();
  open("Fetch Craft URIs");
  assert.equal(node("lookup-store").value, "csp+demo://custom/store");
  assert.equal(node("lookup-query").value, "retry");
  assert.match(node("lookup-values").firstChild.textContent, /Retry/);
  assert.equal(node("lookup-values").querySelector("mark").textContent, "Retry");
  assert.match(node("lookup-status").textContent, /Incomplete results/);
  assert.equal(calls.length, 1);
  node("lookup-query").value = "empty";
  node("lookup-query").dispatchEvent(new window.Event("input"));
  assert.equal(node("lookup-values").children.length, 1);
  assert.equal(node("lookup-values").querySelector("mark"), null);
  assert.equal(calls.length, 1);
  respond = async () => ({result: {hits: []}});
  await click("Fetch Craft URIs");
  assert.equal(calls.length, 2);
  node("lookup-close").click();
  open("Fetch Craft URIs");
  assert.equal(node("lookup-query").value, "empty");
  assert.equal(node("lookup-status").textContent, "0 values");
  assert.equal(node("lookup-values").children.length, 0);
  assert.equal(calls.length, 2);
});

test("pending results for an edited search scope are neither shown nor cached", async () => {
  inspector.methods.select("crafts/fetch");
  let release;
  respond = () => new Promise(resolve => { release = resolve; });
  await click("Fetch Craft URIs");
  node("lookup-store").value = "csp+demo://other/store";
  node("lookup-store").dispatchEvent(new window.Event("input"));
  release({result: {hits: [{craft: summary(uri, "Old scope")}]}});
  await tick();
  assert.equal(node("lookup-values").children.length, 0);
  node("lookup-close").click();
  open("Fetch Craft URIs");
  assert.equal(node("lookup-values").children.length, 0);
  assert.equal(calls.length, 1);
});

test("late or previously displayed choices cannot overwrite edits or another method", async () => {
  inspector.methods.select("crafts/update");
  let release;
  respond = () => new Promise(resolve => { release = resolve; });
  await click("Fetch index digest");
  edit({"craft_uri": uri, expected_index_digest: "edited"});
  release({result: state});
  await tick();
  assert.equal(node("lookup-values").children.length, 0);
  assert.equal(node("request-lookups").hidden, true);
  respond = async () => ({result: state});
  await click("Fetch index digest");
  const stale = node("lookup-values").firstChild;
  edit({"craft_uri": uri, expected_index_digest: "new edits"});
  stale.click();
  assert.equal(params().expected_index_digest, "new edits");
  await click("Fetch index digest");
  const old = node("lookup-values").firstChild;
  inspector.methods.select("crafts/fetch");
  old.click();
  assert.deepEqual(params(), {"craft_uri": uri});
});

test("RPC failures preserve drafts and no write method can be used for lookups", async () => {
  inspector.methods.select("crafts/update");
  const before = node("params").value;
  respond = async () => ({error: {code: 1001, message: "No access"}});
  await click("Fetch index digest");
  assert.match(node("lookup-status").textContent, /No access/);
  assert.equal(node("params").value, before);
  await assert.rejects(inspector.lookups.lookupRead("crafts/update", {}), /not advertised as a read/);
  assert.equal(calls.length, 1);
});

test("asset path lookup lists only assets and pins selection without fetching content", async () => {
  inspector.methods.select("crafts/assets/fetch");
  edit({"craft_uri": uri, path: "old"});
  const manifest = {craft_document: {}, assets: {"references/nested/tool.bin": {}, "references/extra.json": {}}};
  respond = async () => ({result: {...state, craft: {...state.craft, revision: {...state.craft.revision, manifest}}}});
  await click("Fetch asset paths");
  assert.deepEqual(calls.map(call => call.method), ["crafts/fetch"]);
  assert.deepEqual([...node("lookup-values").children].map(item => item.textContent), ["references/extra.json", "references/nested/tool.bin"]);
  assert.equal(node("lookup-query").hidden, false);
  node("lookup-query").value = "references";
  node("lookup-query").dispatchEvent(new window.Event("input"));
  assert.deepEqual([...node("lookup-values").querySelectorAll("mark")].map(mark => mark.textContent.toLowerCase()), ["references", "references"]);
  assert.equal(node("lookup-values").children.length, 2);
  assert.equal(calls.length, 1);
  assert.deepEqual(params(), {"craft_uri": uri, path: "old"});
  node("lookup-values").firstChild.click();
  assert.deepEqual(params(), {"craft_uri": `${uri}@${digest}`, path: "references/extra.json"});
  assert.equal(calls.length, 1);
  open("Fetch asset paths");
  assert.equal(node("lookup-values").children.length, 2);
  assert.equal(node("lookup-query").value, "references");
  assert.equal(node("lookup-values").querySelectorAll("mark").length, 2);
  node("lookup-values").lastChild.click();
  assert.equal(params().path, "references/nested/tool.bin");
  assert.equal(calls.length, 1);
});

test("path lookup retains an older revision pin even when publication has moved", async () => {
  inspector.methods.select("crafts/assets/fetch");
  const pinned = `${uri}@${digest}`;
  edit({"craft_uri": pinned, path: "old"});
  respond = async () => ({result: {craft: {...state.craft, index: {"default_revision_digest": "new"}}}});
  await click("Fetch asset paths");
  assert.equal(calls[0].params["craft_uri"], pinned);
  assert.equal(calls.length, 1);
});

test("loading files is explicit, preserves other fields, and never sends an update", async () => {
  inspector.methods.select("crafts/update");
  edit({"craft_uri": uri, by: "github.com/me", expected_index_digest: digest, source_craft_uri: uri, revision: {document: ""}});
  inspector.files.openFiles();
  const publication = {revision: {document: "metadata", assets: {"references/tool.bin": {base64: "AP8="}}}};
  window.confirm = () => false;
  await click("Fetch default revision files");
  assert.equal(calls.length, 0);
  window.confirm = () => true;
  respond = async () => publication;
  await click("Fetch default revision files");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/api/update-files");
  assert.equal(inspector.state.fileDraft.params.source_craft_uri, uri);
  assert.equal(inspector.state.fileDraft.files[1].base64, "AP8=");
  assert.equal(node("file-editor").hidden, false);
  assert.match(node("file-status").textContent, /No update sent/);
  assert.equal(node("request-lookups").hidden, true);
});

test("loading revision files keeps the JSON editor selected", async () => {
  const draft = {"craft_uri": uri, expected_index_digest: digest, revision: {document: "old"}};
  inspector.state.examples["crafts/update"] = draft;
  inspector.methods.select("crafts/update");
  node("request-json").click();
  window.confirm = () => true;
  const revision = {document: "loaded"};
  respond = async () => ({revision});
  await click("Fetch default revision files");
  assert.equal(node("request-json").checked, true);
  assert.equal(node("file-editor").hidden, true);
  assert.deepEqual(params(), {...draft, revision});
  assert.equal(node("status").textContent, "Loaded verified files.");
  assert.deepEqual(calls.map(call => call.url), ["/api/update-files"]);
  node("request-json").click();
  assert.equal(node("file-editor").hidden, false);
  assert.equal(node("file-content").value, "loaded");
});

test("file loading cannot replace a draft edited or uploaded during the read", async () => {
  inspector.methods.select("crafts/update");
  edit({"craft_uri": uri, by: "github.com/me", expected_index_digest: digest,
    revision: {document: "old"}});
  inspector.files.openFiles();
  window.confirm = () => true;
  let release;
  respond = () => new Promise(resolve => { release = resolve; });
  await click("Fetch default revision files");
  node("add-file").click();
  release({revision: {document: "replacement"}});
  await tick();
  assert.equal(inspector.state.fileDraft.files.length, 2);
  assert.equal(inspector.state.fileDraft.files[0].text, "old");
  assert.match(node("lookup-status").textContent, /Request changed/);
  inspector.state.uploading = true;
  await click("Fetch default revision files");
  assert.equal(calls.length, 1);
  assert.match(node("lookup-status").textContent, /uploads to finish/);
});

test("request inputs and Files heading have compact, field-specific search icons", () => {
  inspector.methods.select("crafts/update");
  edit({"craft_uri": uri, by: "github.com/me", expected_index_digest: digest,
    revision: {document: "old"}});
  inspector.files.openFiles();
  assert.equal(node("request-lookups").hidden, true);
  const fields = [...node("request-fields").children];
  assert.deepEqual(fields.map(field => field.querySelector("button").getAttribute("aria-label")), ["Fetch Craft URIs", "Fetch publisher options", "Fetch index digest"]);
  assert.ok(fields.every(field => field.querySelector("label input") && !field.querySelector("label button")));
  fields[1].querySelector("button").click();
  assert.equal(node("lookup-title").textContent, "By");
  assert.deepEqual([...node("lookup-actions").children].map(button => button.textContent), ["History"]);
  assert.equal(node("lookup-query").hidden, true);
  for (const button of node("lookup-actions").children) {
    assert.ok(button.getAttribute("aria-label").startsWith("Fetch "));
    assert.match(button.title, /^Call backend:/);
    assert.ok(button.lastElementChild.matches("svg[aria-hidden=true]"));
  }
  assert.equal(node("lookup-filter"), null);
  const files = node("load-files-control").querySelector("button");
  assert.ok(files.closest(".files-heading"));
  files.click();
  assert.equal(node("lookup-title").textContent, "Craft Document");
  assert.equal(node("lookup-store").hidden, true);
  assert.deepEqual([...node("lookup-actions").children].map(button => button.textContent), ["Fetch"]);
  assert.equal(node("lookup-status").parentElement, node("lookup-actions").parentElement);
  assert.equal(calls.length, 0);
});

test("Escape, close, outside clicks, and toggling dismiss without fetching", () => {
  inspector.methods.select("crafts/fetch");
  const anchor = open("Fetch Craft URIs");
  assert.equal(anchor.getAttribute("aria-expanded"), "true");
  document.dispatchEvent(new window.KeyboardEvent("keydown", {key: "Escape", bubbles: true}));
  assert.equal(node("request-lookups").hidden, true);
  assert.equal(anchor.getAttribute("aria-expanded"), "false");
  assert.equal(document.activeElement, anchor);
  anchor.click();
  node("lookup-close").click();
  assert.equal(node("request-lookups").hidden, true);
  anchor.click();
  anchor.click();
  assert.equal(node("request-lookups").hidden, true);
  anchor.click();
  node("response").dispatchEvent(new window.Event("pointerdown", {bubbles: true}));
  assert.equal(node("request-lookups").hidden, true);
  assert.equal(calls.length, 0);
});

test("dismissing a pending lookup cannot repopulate another field's picker", async () => {
  inspector.methods.select("crafts/update");
  let release;
  respond = () => new Promise(resolve => { release = resolve; });
  await click("Fetch index digest");
  node("lookup-close").click();
  open("Fetch Craft URIs");
  release({result: state});
  await tick();
  assert.equal(node("lookup-title").textContent, "Craft URI");
  assert.equal(node("lookup-values").children.length, 0);
  assert.equal(node("lookup-status").textContent, "");
  assert.equal(params().expected_index_digest, "old");
});
