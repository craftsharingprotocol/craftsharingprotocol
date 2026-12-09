import assert from "node:assert/strict";
import {test, mock} from "node:test";
import {JSDOM} from "jsdom";
import {createInspector} from "../src/csp_inspector/frontend/inspector.js";
import {discovery} from "./support/fixtures.mjs";
import {createTestInspector, html, installWindow, tick} from "./support/application.mjs";

test("Inspector instances keep navigation, drafts, and API calls in their own document", async () => {
  const documents = [new JSDOM(html), new JSDOM(html)];
  const calls = [[], []];
  try {
    const inspectors = documents.map((dom, index) => createInspector({document: dom.window.document,
      fetch: async (path, options) => {
        calls[index].push({path, options});
        return {ok: true, json: async () => ({methods: ["stores/resolve", "crafts/fetch"],
          read_methods: ["stores/resolve", "crafts/fetch"], examples: {"stores/resolve": {"store_uri": `csp+demo://team${index}/store`},
            "crafts/fetch": {"craft_uri": `csp+demo://team${index}/store#craft_4z3gq4mysx9j79mr9dby5grfgq`}}})};
      }}));
    assert.deepEqual(calls, [[], []]);
    await Promise.all(inspectors.map(inspector => inspector.methods.loadMethods()));
    const [first, second] = inspectors;
    first.ui.paramsNode.value = "{ unfinished";
    first.methods.select("crafts/fetch");
    assert.equal(second.state.selected, "stores/resolve");
    assert.equal(JSON.parse(second.ui.paramsNode.value)["store_uri"], "csp+demo://team1/store");
    first.methods.select("stores/resolve");
    assert.equal(first.ui.paramsNode.value, "{ unfinished");
    assert.deepEqual(calls.map(calls => calls.map(call => call.path)), [["/api/methods"], ["/api/methods"]]);
  } finally {
    documents.forEach(dom => dom.window.close());
  }
});

test("the browser entry point discovers methods and enables its initial request", async () => {
  const dom = new JSDOM(html);
  installWindow(dom.window);
  const calls = [];
  mock.method(globalThis, "fetch", async path => {
    calls.push(path);
    return {ok: true, json: async () => discovery};
  });
  try {
    await import("../src/csp_inspector/app.js");
    await tick();
    const {document} = dom.window;
    assert.deepEqual(calls, ["/api/methods"]);
    assert.equal(document.getElementById("methods").children[0].textContent, "rpc.discover");
    assert.equal(document.getElementById("send").disabled, false);
    assert.equal(document.getElementById("status").textContent, "Ready");
    assert.equal(document.getElementById("display-json").checked, true);
    assert.equal(document.getElementById("request-preview").hidden, false);
    assert.equal(document.getElementById("json-response").hidden, false);
    assert.equal(document.getElementById("response-title").textContent, "Example response");
    assert.equal(JSON.parse(document.getElementById("raw-response").textContent).result.info.version,
      discovery.discovery_document.info.version);
  } finally {
    mock.restoreAll();
    dom.window.close();
  }
});

test("response examples follow navigation and batch drafts until a request is sent", async () => {
  const calls = [];
  const raw = ' {"jsonrpc":"2.0","id":42,"result":{"hits":[]}} ';
  const {dom, document, inspector, fire} = createTestInspector(async path => {
    calls.push(path);
    return {ok: true, headers: {get: () => "application/json"},
      json: async () => path === "/api/methods" ? discovery : {response: raw}};
  });
  const {ui} = inspector;
  try {
    await inspector.methods.loadMethods();
    inspector.methods.select("crafts/update");
    assert.match(document.getElementById("request-fields").textContent, /Expected Index Digest/);
    inspector.methods.select("stores/search");
    assert.ok(JSON.parse(ui.rawResponseNode.textContent).result.hits.length);
    ui.requestExamplesNode.value = "batch";
    await fire(ui.requestExamplesNode, "change");
    assert.equal(ui.responseTitleNode.textContent, "Example batch response");
    assert.deepEqual(JSON.parse(ui.rawResponseNode.textContent).map(reply => reply.id), [0, 1]);
    assert.equal(ui.responseTimeNode.textContent, "");
    assert.equal(ui.responseSizeNode.textContent, "");
    assert.deepEqual(calls, ["/api/methods"]);
    await fire(ui.sendNode, "click");
    assert.equal(ui.responseTitleNode.textContent, "Response");
    assert.equal(ui.rawResponseNode.textContent, raw);
    inspector.methods.select("stores/resolve");
    assert.equal(ui.rawResponseNode.textContent, raw);
    assert.deepEqual(calls, ["/api/methods", "/api/exchange"]);
  } finally {
    dom.window.close();
  }
});

test("Craft write response examples show each operation's effect on the index", async () => {
  const {dom, inspector} = createTestInspector(async () => ({ok: true, json: async () => discovery}));
  try {
    await inspector.methods.loadMethods();
    const exampleIndex = operation => {
      inspector.methods.select(`crafts/${operation}`);
      assert.equal(inspector.ui.responseTitleNode.textContent, "Example response");
      return JSON.parse(inspector.ui.rawResponseNode.textContent).result.craft.index;
    };

    const published = exampleIndex("publish");
    assert.deepEqual(Object.keys(published.revisions), [published.default_revision_digest]);
    assert.equal(Object.hasOwn(published, "deprecated"), false);

    const updated = exampleIndex("update");
    assert.equal(updated.id, published.id);
    assert.notEqual(updated.default_revision_digest, published.default_revision_digest);
    assert.deepEqual(Object.keys(updated.revisions), [published.default_revision_digest, updated.default_revision_digest]);
    assert.deepEqual(updated.revisions[published.default_revision_digest], published.revisions[published.default_revision_digest]);

    const deprecated = exampleIndex("deprecate");
    assert.equal(deprecated.default_revision_digest, updated.default_revision_digest);
    assert.ok(deprecated.deprecated.reason);

    const undeprecated = exampleIndex("undeprecate");
    assert.equal(undeprecated.default_revision_digest, deprecated.default_revision_digest);
    assert.equal(Object.hasOwn(undeprecated, "deprecated"), false);
  } finally {
    dom.window.close();
  }
});
