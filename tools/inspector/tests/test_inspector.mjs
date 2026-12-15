import {publicationParams} from "../src/csp_inspector/frontend/draft.js";
import assert from "node:assert/strict";
import {test, mock} from "node:test";
import {createTestInspector} from "./support/application.mjs";

import {contract, errorActionText, errorNames, examples, searchFailures} from "./support/fixtures.mjs";

function reply(body, raw = JSON.stringify(body), request = null) {
  return {ok: true, headers: {get: () => "application/json"}, json: async () => Array.isArray(body.methods) ? {...body, error_names: errorNames, error_action_text: errorActionText, search_failures: searchFailures}
    : body.inspector_error ? {...body, request} : {request, response: raw}, text: async () => raw};
}
let dom, window, document, inspector, fire, fetch, valueNode, jsonNode, renderResult, now, nextTimer;
const intervals = new Map();
test.beforeEach(() => {
  fetch = async () => reply({methods: [], scheme: "demo"});
  ({dom, window, document, inspector, fire} = createTestInspector((...args) => fetch(...args)));
  inspector.state.errorNames = errorNames;
  inspector.state.errorActionText = errorActionText;
  inspector.state.searchFailures = searchFailures;
  inspector.state.autoPreviewMaxBytes = 10_000_000;
  ({valueNode, jsonNode} = inspector.view);
  ({renderResult} = inspector.response);
  now = 0;
  nextTimer = 0;
  intervals.clear();
  mock.method(performance, "now", () => now);
  mock.method(globalThis, "setInterval", callback => { const id = ++nextTimer; intervals.set(id, callback); return id; });
  mock.method(globalThis, "clearInterval", id => intervals.delete(id));
});
test.afterEach(() => { mock.restoreAll(); dom.window.close(); });
function displayedText(node) {
  return [...node.childNodes].map(child => child.nodeType === 3 ? child.data : displayedText(child)).join("\n");
}
function display(mode) {
  const node = document.getElementById(`display-${mode}`);
  node.checked = true;
  return fire(node, "change");
}
function expand(node) {
  node.open = true;
  fire(node, "toggle");
  return node.children[1];
}
function findFold(node, title) {
  return [...node.children].find(child => child.localName === "details" && child.children[0].textContent.startsWith(title));
}

test("nested JSON opens by default and can still be folded", () => {
  const tree = jsonNode({ result: [{ value: false }, null] }, null, true);
  const result = tree.children[1].children[0];
  assert.equal(result.localName, "details");
  assert.equal(result.open, true);
  assert.equal(result.children.length, 2);
  assert.equal(result.children[0].children[0].className, "json-key");
  result.open = false;
  fire(result, "toggle");
  assert.equal(result.children.length, 2);
  result.open = true;
  fire(result, "toggle");
  assert.equal(result.children[1].children.length, 2);
  assert.match(result.children[1].children[1].children[1].textContent, /null/);
});

test("detached binary cards do not expose or fetch the backend URL", () => {
  let reads = 0;
  fetch = async () => { reads++; throw new Error("unexpected download"); };
  const url = "https://storage.example/file?temporary=example";
  const card = renderResult({asset: {size: 1048576, url}}).children[0];
  assert.equal(findFold(card, "Base64"), undefined);
  assert.equal(findFold(card, "Text"), undefined);
  assert.equal(findFold(card, "URL"), undefined);
  assert.equal(card.querySelector("button"), null);
  assert.equal(card.textContent.includes(url), false);
  assert.equal(card.querySelector("a,img,video,audio,iframe"), null);
  assert.equal(reads, 0);
});

for (const [mime, element] of [["image/png", "img"], ["video/mp4", "video"],
  ["audio/mpeg", "audio"], ["application/pdf", "iframe"]]) {
  test(`${mime} previews use verified local blobs and release them on the next request`, async () => {
    inspector.state.previewTypes = {[mime]: element === "img" ? "image" : element === "iframe" ? "pdf" : element};
    const created = [], revoked = [], calls = [];
    window.URL.createObjectURL = blob => { created.push(blob); return "blob:verified-file"; };
    window.URL.revokeObjectURL = url => revoked.push(url);
    fetch = async (path, options) => {
      calls.push([path, JSON.parse(options.body)]);
      return {ok: true, headers: {get: () => mime}, blob: async () => new Blob(["verified bytes"], {type: mime})};
    };
    const input = {...examples["crafts/assets/fetch"], path: "content/media"};
    const card = renderResult({asset: {size: 14, base64: "secret"}}, input);
    document.getElementById("response").append(card);
    assert.equal(card.textContent.includes("secret"), false);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(card.querySelector("button"), null);
    assert.deepEqual(calls, [["/api/file-preview", {craft_uri: input.craft_uri, path: input.path}]]);
    const media = card.querySelector(element);
    assert.equal(media.src, "blob:verified-file");
    assert.equal(created[0].type, mime);
    if (["audio", "video"].includes(element)) {
      assert.equal(media.controls, true);
      assert.equal(media.autoplay, false);
      assert.equal(media.preload, "metadata");
    }
    if (element === "iframe") assert.equal(media.title, "PDF preview: content/media");
    inspector.media.clear();
    assert.deepEqual(revoked, ["blob:verified-file"]);
  });
}

test("unsupported automatic previews stay unrendered without adding a button", async () => {
  const input = {...examples["crafts/assets/fetch"], path: "content/unknown"};
  const response = {asset: {size: 12, url: "https://untrusted"}};
  const card = renderResult(response, input);
  document.getElementById("response").append(card);
  fetch = async () => ({ok: false, json: async () => ({inspector_error: {message: "Unsupported media type"}})});
  await new Promise(resolve => setImmediate(resolve));
  assert.match(card.textContent, /Unsupported media type/);
  assert.equal(card.querySelector("button"), null);
  fetch = async () => ({ok: true, headers: {get: () => "text/html"}, blob: () => {throw new Error("must not read");}});
  const unknown = renderResult(response, input);
  document.getElementById("response").append(unknown);
  await new Promise(resolve => setImmediate(resolve));
  assert.match(unknown.textContent, /not supported/);
  assert.equal(unknown.querySelector("img,video,audio,iframe,object,embed,button"), null);
});

test("a superseded preview does not allocate a blob URL", async () => {
  inspector.state.previewTypes = {"image/png": "image"};
  let release;
  fetch = async () => ({ok: true, headers: {get: () => "image/png"}, blob: () => new Promise(resolve => {release = resolve;})});
  window.URL.createObjectURL = () => {throw new Error("stale preview");};
  const card = renderResult({asset: {size: 12, base64: ""}}, {...examples["crafts/assets/fetch"], path: "content/image.png"});
  document.getElementById("response").append(card);
  await new Promise(resolve => setImmediate(resolve));
  inspector.media.clear();
  release(new Blob());
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(card.querySelector("img"), null);
});

test("a browser decoding failure releases its automatic preview", async () => {
  inspector.state.previewTypes = {"image/png": "image"};
  const revoked = [];
  window.URL.createObjectURL = () => "blob:broken-image";
  window.URL.revokeObjectURL = url => revoked.push(url);
  fetch = async () => ({ok: true, headers: {get: () => "image/png"}, blob: async () => new Blob()});
  const card = renderResult({asset: {size: 12, base64: ""}}, {...examples["crafts/assets/fetch"], path: "content/broken.png"});
  document.getElementById("response").append(card);
  await new Promise(resolve => setImmediate(resolve));
  await fire(card.querySelector("img"), "error");
  assert.equal(card.querySelector("img"), null);
  assert.match(card.textContent, /could not be previewed/);
  assert.equal(card.querySelector("button"), null);
  inspector.media.clear();
  assert.deepEqual(revoked, ["blob:broken-image"]);
});

for (const size of [9_999_999, 10_000_000, 10_000_001]) {
  test(`preview size boundary: ${size} bytes`, async () => {
    const calls = [];
    fetch = async (path, options) => {
      calls.push(JSON.parse(options.body));
      return {ok: false, json: async () => ({inspector_error: {message: "Test preview unavailable"}})};
    };
    const card = renderResult({asset: {size, base64: ""}}, {...examples["crafts/assets/fetch"], path: "content/media"});
    document.getElementById("response").append(card);
    await new Promise(resolve => setImmediate(resolve));
    const button = card.querySelector("button");
    if (size > 10_000_000) {
      assert.equal(calls.length, 0);
      assert.equal(button.textContent, "Load preview (10.0 MB)");
      await fire(button, "click");
      assert.equal(calls[0].confirm, true);
    } else {
      assert.equal(button, null);
      assert.equal(calls[0].confirm, undefined);
    }
    assert.equal(calls.length, 1);
  });
}

test("verified size overrides a smaller size in the original response", async () => {
  const calls = [];
  fetch = async (path, options) => {
    calls.push(JSON.parse(options.body));
    return calls.length === 1 ? {status: 413, json: async () => ({size: 12_000_000})}
      : {ok: false, json: async () => ({inspector_error: {message: "Preview unavailable"}})};
  };
  const card = renderResult({asset: {size: 12, base64: ""}}, {...examples["crafts/assets/fetch"], path: "content/media"});
  document.getElementById("response").append(card);
  await new Promise(resolve => setImmediate(resolve));
  const button = card.querySelector("button");
  assert.equal(button.textContent, "Load preview (12.0 MB)");
  assert.equal(card.querySelector("img,video,audio,iframe"), null);
  await fire(button, "click");
  assert.deepEqual(calls.map(call => call.confirm), [undefined, true]);
});

test("very large collections wait for explicit expansion", () => {
  const tree = jsonNode({ entries: Array.from({ length: 101 }, (_, index) => index) });
  const entries = tree.children[1].children[0];
  assert.equal(entries.open, false);
  assert.equal(entries.children.length, 1);
  entries.open = true;
  fire(entries, "toggle");
  assert.equal(entries.children[1].children.length, 101);
});

test("long strings fold without losing bytes or interpreting keys as markup", () => {
  const long = "<script>" + "x".repeat(200);
  const tree = jsonNode({ "<img>": long }, null, true);
  const child = tree.children[1].children[0];
  const summary = child.children[0];
  const excerpt = `"<img>": ${JSON.stringify(long.slice(0, 90))}… (${long.length} characters)`;
  assert.equal(child.localName, "details");
  assert.equal(child.open, false);
  assert.equal(summary.textContent, excerpt);
  assert.equal(child.children.length, 1);
  child.open = true;
  fire(child, "toggle");
  const content = child.children[1];
  assert.equal(content.textContent, JSON.stringify(long));
  assert.equal(child.querySelector("img, script"), null);
  child.open = false;
  fire(child, "toggle");
  assert.equal(summary.textContent, excerpt);
  child.open = true;
  fire(child, "toggle");
  assert.equal(child.children.length, 2);
  assert.equal(child.children[1], content);
});



test("large collections wait for explicit expansion", () => {
  const tree = valueNode(Array.from({length: 101}, (_, index) => index));
  assert.equal(tree.open, false);
  assert.equal(tree.children.length, 1);
  tree.open = true;
  fire(tree, "toggle");
  assert.equal(tree.children[1].children.length, 202);
});

test("viewer text never interprets keys or file content as markup", () => {
  const content = "<script>" + "x".repeat(200);
  const tree = valueNode({"<img>": content});
  assert.equal(tree.children[1].children[0].textContent, "<img>");
  const field = tree.children[1].children[1].children[0];
  assert.equal(field.localName, "details");
  assert.equal(field.children[1].textContent, content);
});

test("only a fresh Cmd+Enter sends from the editor", () => {
  const editor = document.getElementById("params");
  const send = document.getElementById("send");
  let clicks = 0;
  let prevented = 0;
  send.click = () => { clicks += 1; };
  const keydown = (overrides = {}) => {
    const event = new window.KeyboardEvent("keydown", {
    key: "Enter",
    metaKey: false,
    shiftKey: false,
    ctrlKey: false,
    altKey: false,
    repeat: false,
    isComposing: false,
    bubbles: true,
    cancelable: true,
    ...overrides,
  });
    editor.dispatchEvent(event);
    if (event.defaultPrevented) prevented++;
  };
  send.disabled = false;
  keydown();
  keydown({ ctrlKey: true });
  keydown({ metaKey: true, shiftKey: true });
  keydown({ metaKey: true, isComposing: true });
  keydown({ metaKey: true, repeat: true });
  keydown({ metaKey: true });
  send.disabled = true;
  keydown({ metaKey: true });
  assert.equal(clicks, 1);
  assert.equal(prevented, 2);
});

test("advertised methods follow the workflow within backend-defined read and write groups", async () => {
  const methods = ["extensions/write-b", "crafts/update", "crafts/fetch", "stores/update", "extensions/read",
    "rpc.discover", "stores/create", "crafts/search", "stores/resolve", "stores/search", "extensions/write-a",
    "crafts/assets/fetch", "crafts/revisions/revoke", "crafts/publish", "crafts/deprecate"];
  const reads = ["extensions/read", "rpc.discover", "stores/search", "stores/resolve", "crafts/search",
    "crafts/fetch", "crafts/assets/fetch"];
  const requests = [];
  fetch = async path => {
    requests.push(path);
    return reply({methods, read_methods: reads, examples: {}, parameters: {}, schemas: {}});
  };
  await inspector.methods.loadMethods();
  const names = id => [...document.getElementById(id).children].map(button => button.dataset.method);
  assert.deepEqual(names("methods"), ["rpc.discover", "stores/search", "stores/resolve", "crafts/search",
    "crafts/fetch", "crafts/assets/fetch", "extensions/read"]);
  assert.deepEqual(names("write-methods"), ["stores/create", "stores/update", "crafts/publish", "crafts/update",
    "crafts/deprecate", "crafts/revisions/revoke", "extensions/write-b", "extensions/write-a"]);
  assert.equal(inspector.state.selected, "rpc.discover");
  assert.deepEqual(requests, ["/api/methods"]);
});

test("workflow ordering omits unsupported methods and preserves unknown method order", async () => {
  const methods = ["extensions/read-b", "crafts/fetch", "stores/resolve", "extensions/read-a"];
  fetch = async () => reply({methods, read_methods: methods, examples: {}, parameters: {}, schemas: {}});
  await inspector.methods.loadMethods();
  assert.deepEqual([...document.getElementById("methods").children].map(button => button.dataset.method),
    ["stores/resolve", "crafts/fetch", "extensions/read-b", "extensions/read-a"]);
  assert.equal(document.getElementById("write-methods").hidden, true);
  assert.equal(inspector.state.selected, "stores/resolve");
});

test("advertised methods are grouped and writes prompt before sending", async () => {
  fetch = async (path, options) => {
    if (path === "/api/methods") {
      return reply({
          methods: ["crafts/fetch", "crafts/publish", "examples/future"],
          read_methods: ["crafts/fetch"],
          examples: {
            "crafts/fetch": { "craft_uri": "csp+demo://example/store#craft_4z3gq4mysx9j79mr9dby5grfgq" },
            "crafts/publish": { "craft_uri": "<craft_uri>", files: "<files>", by: "<by>" },
            "examples/future": { target: "<target>" },
          },
          scheme: "demo",
        });
    }
    assert.equal(options.method, "POST");
    return reply({ result: JSON.parse(options.body) });
  };
  await inspector.methods.loadMethods();
  assert.equal(document.getElementById("methods").children.length, 1);
  assert.equal(document.getElementById("write-methods").children.length, 2);
  assert.equal(document.getElementById("write-title").hidden, false);
  inspector.methods.select("crafts/fetch");
  assert.equal(JSON.parse(document.getElementById("params").value)["craft_uri"],
    "csp+demo://example/store#craft_4z3gq4mysx9j79mr9dby5grfgq");
  inspector.methods.select("crafts/publish");
  assert.deepEqual(JSON.parse(document.getElementById("params").value), {
    "craft_uri": "<craft_uri>",
    files: "<files>",
    by: "<by>",
  });
  inspector.methods.select("examples/future");
  assert.deepEqual(JSON.parse(document.getElementById("params").value), { target: "<target>" });
  const send = () => fire(document.getElementById("send"), "click");
  let confirmed = false;
  window.confirm = () => confirmed ;
  document.getElementById("response").textContent = "Previous response";
  document.getElementById("response-time").textContent = "42 ms";
  await send();
  assert.equal(document.getElementById("status").textContent, "Write canceled");
  assert.equal(document.getElementById("response").textContent, "Previous response");
  assert.equal(document.getElementById("response-time").textContent, "42 ms");
  confirmed = true;
  await send();
  assert.equal(document.getElementById("status").textContent, "");
  assert.equal(document.getElementById("response").children[0].localName, "div");
});

test("request examples come from the local API without interpreting method names", async () => {
  fetch = async () => (reply({
      methods: ["stores/resolve", "crafts/fetch", "crafts/search", "crafts/list"],
      read_methods: ["stores/resolve", "crafts/fetch", "crafts/search", "crafts/list"],
      examples: {
        "stores/resolve": { "store_uri": "csp+https://github.com/servicenow/csp-published-hello" },
        "crafts/fetch": { "craft_uri": "csp+https://github.com/servicenow/csp-published-hello#craft_30c8df95ex9xqs8cb9pxsdmx4p" },
        "crafts/search": { query: "from-local-api" },
        "crafts/list": { "store_uri": "csp+https://github.com/servicenow/csp-published-hello" },
      },
      scheme: "csp+https",
    }));
  await inspector.methods.loadMethods();
  inspector.methods.select("stores/resolve");
  assert.equal(JSON.parse(document.getElementById("params").value)["store_uri"], "csp+https://github.com/servicenow/csp-published-hello");
  inspector.methods.select("crafts/fetch");
  assert.equal(JSON.parse(document.getElementById("params").value)["craft_uri"],
    "csp+https://github.com/servicenow/csp-published-hello#craft_30c8df95ex9xqs8cb9pxsdmx4p");
  inspector.methods.select("crafts/search");
  assert.equal(JSON.parse(document.getElementById("params").value).query, "from-local-api");
  inspector.methods.select("crafts/list");
  assert.equal(JSON.parse(document.getElementById("params").value)["store_uri"], "csp+https://github.com/servicenow/csp-published-hello");
});

test("response shows elapsed loading time instead of stale content", async () => {
  inspector.methods.select("crafts/fetch");
  const responseNode = document.getElementById("response");
  const responseTimeNode = document.getElementById("response-time");
  responseNode.textContent = "Old result";
  document.getElementById("json-response").textContent = "Old JSON";
  responseTimeNode.textContent = "42 ms";
  document.getElementById("response-size").textContent = "5 kB";
  now = 100;
  let finish;
  fetch = () => new Promise((resolve) => { finish = resolve; });
  const pending = fire(document.getElementById("send"), "click");
  assert.equal(responseNode.textContent, "Waiting for backend…");
  assert.equal(document.getElementById("json-response").textContent, "Waiting for backend…");
  assert.equal(responseTimeNode.textContent, "0 ms");
  assert.equal(document.getElementById("response-size").textContent, "");
  assert.equal(intervals.size, 1);
  now += 1250;
  for (const tick of intervals.values()) tick();
  assert.equal(responseNode.textContent, "Waiting for backend…");
  assert.equal(responseTimeNode.textContent, "1.3 s");
  finish(reply({ result: { ok: true } }));
  await pending;
  assert.equal(responseTimeNode.textContent, "1.3 s");
  assert.equal(responseNode.children[0].localName, "div");
  assert.equal(document.getElementById("json-response").children[0].localName, "details");
  assert.equal(intervals.size, 0);
});

test("failed transport replaces the response and stops timing", async () => {
  const responseNode = document.getElementById("response");
  responseNode.textContent = "Old result";
  now = 2000;
  fetch = async () => {
    now += 67;
    throw new Error("offline");
  };
  await fire(document.getElementById("send"), "click");
  assert.match(displayedText(responseNode), /No response received\./);
  assert.equal(document.getElementById("json-response").textContent, "No backend response received.");
  assert.equal(document.getElementById("response-time").textContent, "67 ms");
  assert.equal(document.getElementById("response-size").textContent, "");
  assert.equal(intervals.size, 0);
});

for (const [method, batch] of [["crafts/fetch", false], ["extensions/run", false], ["crafts/fetch", true]]) {
  test(`a rich rendering failure preserves the ${method}${batch ? " batch" : ""} exchange`, async () => {
    fetch = async () => reply({methods: [method], read_methods: method === "crafts/fetch" ? [method] : [],
      examples: {[method]: {}}});
    await inspector.methods.loadMethods();
    document.getElementById("params").value = batch ? "[{}]" : "{}";
    window.confirm = () => true;
    const response = {jsonrpc: "2.0", id: batch ? 0 : 2, result: {craft: {revision: {metadata: {tags: 42}}}}};
    const raw = " " + JSON.stringify(batch ? [response] : response) + "\n";
    const request = JSON.stringify(batch ? [{jsonrpc: "2.0", id: 0, method, params: {}}]
      : {jsonrpc: "2.0", id: 2, method, params: {}}) + "\n";
    let calls = 0;
    fetch = async () => { calls++; return reply(JSON.parse(raw), raw, request); };
    await fire(document.getElementById("send"), "click");
    assert.equal(calls, 1);
    assert.equal(document.getElementById("raw-preview").textContent, request);
    assert.equal(document.getElementById("raw-response").textContent, raw);
    assert.equal(document.getElementById("json-preview").children[0].localName, "details");
    assert.equal(document.getElementById("json-response").children[0].localName, "details");
    assert.match(displayedText(document.getElementById("response")), /42/);
    assert.match(displayedText(document.getElementById("response")), /response display failed/i);
    assert.doesNotMatch(displayedText(document.getElementById("response")), /lost|may have been applied/i);
    assert.equal(document.getElementById("status").textContent, "Showing backend JSON");
    assert.equal(document.getElementById("response-size").textContent, `${Buffer.byteLength(raw)} B`);
    assert.equal(intervals.size, 0);
  });
}

test("a lost response to an unknown write requires a fresh decision", async () => {
  fetch = async () => reply({methods: ["extensions/run"], read_methods: [], examples: {"extensions/run": {}}});
  await inspector.methods.loadMethods();
  window.confirm = () => true;
  fetch = async () => { throw new Error("offline"); };
  await fire(document.getElementById("send"), "click");
  assert.equal(document.getElementById("request-state").textContent, "Unknown");
  assert.equal(document.getElementById("raw-response").textContent, "No backend response received.");
  assert.match(document.getElementById("status").textContent, /may or may not have been applied/);
  assert.match(displayedText(document.getElementById("response")), /response was lost/);
  assert.match(document.getElementById("status").textContent, /fresh decision/);
  assert.equal(intervals.size, 0);
});

test("an uncertain outcome for an unknown method requires a fresh decision", async () => {
  const method = "examples/future";
  fetch = async () => reply({methods: [method], read_methods: [], replayable_methods: [], examples: {[method]: {}}});
  await inspector.methods.loadMethods();
  window.confirm = () => true;
  fetch = async () => reply({error: {code: -32603, message: "Internal error"}});
  await fire(document.getElementById("send"), "click");
  assert.match(displayedText(document.getElementById("response")), /Review the current state and obtain a fresh decision/);
  assert.doesNotMatch(document.getElementById("status").textContent, /Resending/);
});

test("invalid JSON leaves the previous response and duration visible", async () => {
  const responseNode = document.getElementById("response");
  const responseTimeNode = document.getElementById("response-time");
  responseNode.textContent = "Previous response";
  responseTimeNode.textContent = "42 ms";
  document.getElementById("params").value = "{";
  await fire(document.getElementById("send"), "click");
  assert.equal(responseNode.textContent, "Previous response");
  assert.equal(responseTimeNode.textContent, "42 ms");
  assert.equal(intervals.size, 0);
});

test("error viewers derive guidance without adding it to the response", async () => {
  inspector.methods.select("crafts/fetch");
  fetch = async () => (reply({error: {code: 1001, message: "<script>missing</script>", data: {diagnostic_id: "a".repeat(32)}}}));
  await fire(document.getElementById("send"), "click");
  const diagnostic = document.getElementById("response").children[0];
  assert.match(diagnostic.className, /response-error/);
  assert.match(displayedText(diagnostic), /<script>missing<\/script>/);
  assert.match(displayedText(diagnostic), /caller's access/);
  assert.match(displayedText(diagnostic), /NotFound \(1001\)/);
  assert.doesNotMatch(displayedText(diagnostic), /rejected|may have been applied/);
  const card = document.getElementById("response").children[0];
  assert.equal(card.localName, "section");
  assert.match(displayedText(card), /Error\n.*Code\nNotFound \(1001\)\nMessage/s);
  assert.equal(card.children[1].children[3].textContent, "<script>missing</script>");
  assert.equal(card.children[1].children[3].children.length, 0);
  const details = findFold(card, "Data");
  assert.equal(details.open, false);
  assert.match(displayedText(expand(details)), /aaaaaaaa/);
  assert.equal(JSON.parse(document.getElementById("raw-response").textContent).error.guidance, undefined);
});

const missingResourceCases = [
  {code: 1001, kind: "store", input: {"store_uri": "csp+demo://submitted/store"}, resource: "Store: csp+demo://submitted/store"},
  {code: 1001, kind: "store", input: {"craft_uri": "csp+demo://user@example/store#craft_original@sha256:abc"}, resource: "Store: csp+demo://user@example/store"},
  {code: 1001, kind: "craft", input: {"craft_uri": "csp+demo://submitted/store#craft_original@sha256:abc"}, resource: "Craft ID: craft_original"},
  {code: 1001, kind: "revision", input: {"craft_uri": "csp+demo://user@example/store#craft_original@sha256:" + "c".repeat(64)}, resource: "Revision: sha256:" + "c".repeat(64)},
  {code: 1001, kind: "file", input: {"craft_uri": "csp+demo://submitted/store#craft_original@sha256:abc", path: "references/<img src=x onerror=alert(1)>.md"}, resource: "Requested path: references/<img src=x onerror=alert(1)>.md"},
  {code: 1008, kind: "craft_manifest", input: {path: "craft_manifest.json"}, resource: "Requested path: craft_manifest.json"},
  {code: 1008, kind: "craft_metadata", input: {path: "CRAFT.md"}, resource: "Requested path: CRAFT.md"},
  {code: 1008, kind: "file", input: {path: "references/<script>literal</script>.md"}, resource: "Requested path: references/<script>literal</script>.md"},
  {code: -32602, kind: "craft_index", reason: "not_in_revision", input: {path: "craft_index.json"}, resource: "Requested path: craft_index.json"},
  {code: 1008, kind: "craft_manifest", input: {path: "references/requested-payload.md"}, resource: "Requested path: references/requested-payload.md"},
];

for (const [index, example] of missingResourceCases.entries()) {
  test(`read resource guidance identifies submitted input ${index}: ${example.kind}`, async () => {
    inspector.methods.select("crafts/assets/fetch");
    document.getElementById("params").value = JSON.stringify(example.input);
    const data = {resource: {kind: example.kind}, ...(example.reason ? {reason: example.reason} : {})};
    const body = {error: {code: example.code, message: "Request failed", data}};
    const raw = " " + JSON.stringify(body) + "\n";
    fetch = async () => {
      document.getElementById("params").value = JSON.stringify({path: "edited-after-send"});
      return reply(body, raw);
    };
    await fire(document.getElementById("send"), "click");
    const diagnostic = document.getElementById("response").children[0];
    assert.ok(displayedText(diagnostic).includes(`(${example.code})`));
    assert.ok(displayedText(diagnostic).includes(example.resource));
    if (example.kind === "craft_index") assert.match(displayedText(diagnostic), /Use crafts\/fetch and read index/);
    if (example.kind === "craft_manifest") assert.match(displayedText(diagnostic), /Craft integrity manifest/);
    if (example.kind === "craft_metadata") assert.match(displayedText(diagnostic), /Craft metadata/);
    if (example.code === 1008) assert.match(displayedText(diagnostic), /missing or invalid/);
    assert.doesNotMatch(displayedText(diagnostic), /edited-after-send/);
    assert.equal(diagnostic.children[2].children.length, 0);
    assert.equal(document.getElementById("raw-response").textContent, raw);
  });
}

test("batch missing resources use request IDs and literal submitted text", async () => {
  inspector.methods.select("crafts/assets/fetch");
  document.getElementById("params").value = JSON.stringify(missingResourceCases.map(example => example.input));
  const body = missingResourceCases.map((example, id) => ({jsonrpc: "2.0", id, error: {
    code: example.code, message: "Request failed", data: {
      resource: {kind: example.kind}, ...(example.reason ? {reason: example.reason} : {}),
    },
  }})).reverse();
  const raw = " " + JSON.stringify(body) + " ";
  fetch = async () => reply(body, raw);
  await fire(document.getElementById("send"), "click");
  const cards = document.getElementById("response").children[0].children;
  for (const [index, error] of body.entries()) {
    assert.equal(cards[index].children[2].localName, "dl");
    const correction = cards[index].children[3];
    assert.ok(correction.textContent.includes(missingResourceCases[error.id].resource));
    assert.equal(correction.children.length, 0);
  }
  assert.equal(document.getElementById("raw-response").textContent, raw);
});

test("read resource fallbacks ignore unknown kinds and foreign numeric errors", async () => {
  for (const [code, kind] of [[1001, "future_kind"], [1001, "constructor"], [-32099, "file"]]) {
    inspector.methods.select("crafts/assets/fetch");
    document.getElementById("params").value = JSON.stringify({path: "references/original.md"});
    const body = {error: {code, message: "Request failed", data: {resource: {kind}}}};
    const raw = JSON.stringify(body);
    fetch = async () => reply(body, raw);
    await fire(document.getElementById("send"), "click");
    const diagnostic = displayedText(document.getElementById("response"));
    assert.match(diagnostic, code === 1001 ? /Check the address/ : /Inspect the response/);
    assert.doesNotMatch(diagnostic, /Requested path:|content\/original.md/);
    assert.equal(document.getElementById("raw-response").textContent, raw);
  }
});

for (const [kind, filename] of [["craft_manifest", "craft_manifest.json"], ["craft_metadata", "CRAFT.md"]]) {
  test(`craft fetch identifies damaged ${filename} without a requested file path`, async () => {
    inspector.methods.select("crafts/fetch");
    document.getElementById("params").value = JSON.stringify({"craft_uri": "csp+demo://submitted/store#craft_original"});
    const body = {error: {code: 1008, message: "invalid-stored-data", data: {resource: {kind}}}};
    const raw = JSON.stringify(body);
    fetch = async () => reply(body, raw);
    await fire(document.getElementById("send"), "click");
    const diagnostic = displayedText(document.getElementById("response"));
    assert.ok(diagnostic.includes(filename));
    assert.match(diagnostic, /missing or invalid/);
    assert.doesNotMatch(diagnostic, /Requested path:/);
    assert.equal(document.getElementById("raw-response").textContent, raw);
  });
}

test("parameter pin guidance preserves the exact backend error response", async () => {
  inspector.methods.select("crafts/assets/fetch");
  const data = {reason: "craft_uri_revision_required", resource: {kind: "revision"}, parameter: "/craft_uri"};
  const body = {jsonrpc: "2.0", id: 7, error: {code: -32602, message: "Invalid params", data}};
  const raw = " " + JSON.stringify(body) + "\n";
  fetch = async () => reply(body, raw);
  await fire(document.getElementById("send"), "click");
  const diagnostic = document.getElementById("response").children[0];
  assert.match(displayedText(diagnostic), /InvalidParameter \(-32602\)/);
  assert.match(displayedText(diagnostic), /craft_uri requires a revision/);
  assert.match(displayedText(diagnostic), /craft\.revision/);
  assert.equal(document.getElementById("raw-response").textContent, raw);
  assert.deepEqual(JSON.parse(raw).error.data, data);
  assert.equal(JSON.parse(raw).error.guidance, undefined);
});

test("error cards show bounded details and derive guidance from the client action", async () => {
  inspector.methods.select("crafts/assets/fetch");
  const data = {retry_after: 42, resource: {kind: "file", path: "references/<b>notes</b>.md"},
    backend: {namespace: "github", reason: "rate_limited", metadata: {resetAt: "2026-11-01T15:04:05Z", nested: {hidden: true}}}};
  fetch = async () => reply({error: {code: 1009, message: "unavailable", data}});
  await fire(document.getElementById("send"), "click");
  const card = displayedText(document.getElementById("response"));
  assert.match(card, /Resource\nfile references\/<b>notes<\/b>\.md/);
  assert.match(card, /Retry After\n42 seconds/);
  assert.match(card, /Backend\ngithub: rate_limited \(resetAt=2026-11-01T15:04:05Z\)/);
  assert.doesNotMatch(card, /hidden|object Object/);
  assert.ok(card.includes(errorActionText.Unavailable));
  fetch = async () => reply({error: {code: 1010, message: "unauthenticated", data: {reason: "authentication_changed"}}});
  await fire(document.getElementById("send"), "click");
  assert.match(displayedText(document.getElementById("response")), /Unauthenticated \(1010\)/);
  assert.match(displayedText(document.getElementById("response")), /Sign in again/);
  fetch = async () => reply([{jsonrpc: "2.0", id: 0, error: {code: -32602, message: "Invalid params", data: {reason: "required", parameter: "/path"}}}]);
  document.getElementById("params").value = JSON.stringify([{}]);
  await fire(document.getElementById("send"), "click");
  assert.match(displayedText(document.getElementById("response")), /Parameter\n\/path/);
});

test("error cards show the diagnostic ID the operator action refers to", async () => {
  inspector.methods.select("crafts/assets/fetch");
  const diagnosticId = "0123456789abcdef0123456789abcdef";
  fetch = async () => reply({error: {code: 1009, message: "unavailable", data: {diagnostic_id: diagnosticId}}});
  await fire(document.getElementById("send"), "click");
  assert.match(displayedText(document.getElementById("response")), new RegExp(`Diagnostic ID\n${diagnosticId}`));
  assert.deepEqual(inspector.response.errorFacts({diagnostic_id: 7})["Diagnostic ID"], undefined);
});

test("internal errors show operator guidance and their diagnostic ID", async () => {
  inspector.methods.select("crafts/assets/fetch");
  const diagnosticId = "fedcba9876543210fedcba9876543210";
  fetch = async () => reply({error: {code: -32603, message: "Internal error", data: {diagnostic_id: diagnosticId}}});
  await fire(document.getElementById("send"), "click");
  const shown = displayedText(document.getElementById("response"));
  assert.match(shown, /Report the failure to the backend operator/);
  assert.match(shown, new RegExp(`Diagnostic ID\n${diagnosticId}`));
});

test("unknown parameter reasons use local fallback guidance without rewriting data", async () => {
  inspector.methods.select("crafts/assets/fetch");
  const body = {error: {code: -32602, message: "Invalid params", data: {reason: "constructor", extension: ["future"]}}};
  const raw = JSON.stringify(body);
  fetch = async () => reply(body, raw);
  await fire(document.getElementById("send"), "click");
  assert.match(displayedText(document.getElementById("response")), /Correct the request/);
  assert.equal(document.getElementById("raw-response").textContent, raw);
  const guidance = inspector.response.guidance;
  for (const reason of ["future_reason", "__proto__", "constructor", "toString", {}, null]) {
    assert.match(guidance("InvalidParameter", reason), /Correct the request/);
  }
});

test("unknown numeric errors cannot supply parameter correction guidance", async () => {
  inspector.methods.select("crafts/assets/fetch");
  const body = {error: {code: -32099, message: "Unknown error", data: {reason: "craft_uri_revision_required"}}};
  fetch = async () => reply(body);
  await fire(document.getElementById("send"), "click");
  const diagnostic = displayedText(document.getElementById("response"));
  assert.match(diagnostic, /RPC error \(-32099\)/);
  assert.doesNotMatch(diagnostic, /craft_uri requires a revision/);
  assert.equal(JSON.parse(document.getElementById("raw-response").textContent).error.data.reason, "craft_uri_revision_required");
});

test("batch parameter errors use pin guidance and preserve opaque foreign data", async () => {
  inspector.methods.select("crafts/assets/fetch");
  document.getElementById("params").value = JSON.stringify([{path: "CRAFT.md"}, {path: "CRAFT.md"}]);
  const data = {reason: "craft_uri_revision_required"};
  const body = [
    {jsonrpc: "2.0", id: 0, error: {code: -32602, message: "Invalid params", data}},
    {jsonrpc: "2.0", id: 1, error: {code: -32099, message: "Unknown error", data}},
  ];
  const raw = " " + JSON.stringify(body) + " ";
  fetch = async () => reply(body, raw);
  await fire(document.getElementById("send"), "click");
  const cards = document.getElementById("response").children[0].children;
  assert.match(cards[0].children[1].textContent, /InvalidParameter \(-32602\)/);
  assert.match(cards[0].children[2].textContent, /craft_uri requires a revision/);
  assert.match(cards[0].children[2].textContent, /craft\.revision/);
  assert.match(cards[1].children[1].textContent, /RPC error \(-32099\)/);
  assert.doesNotMatch(cards[1].children[2].textContent, /craft_uri requires a revision/);
  assert.equal(document.getElementById("raw-response").textContent, raw);
  assert.deepEqual(JSON.parse(raw).map(entry => entry.error.data), [data, data]);
});

test("a retryable write error says the change may have been applied and resending is safe", async () => {
  inspector.state.writeMethods = new Set(["crafts/publish"]);
  inspector.state.replayableMethods = new Set(["crafts/publish"]);
  inspector.methods.select("crafts/publish");
  window.confirm = () => true;
  fetch = async () => (reply({error: {code: 1009, message: "unavailable", data: {retry_after: 5}}}));
  await fire(document.getElementById("send"), "click");
  assert.match(document.getElementById("status").textContent, /Retry with the identical request and the same account/);
  const shown = displayedText(document.getElementById("response"));
  assert.match(shown, /may or may not have been applied/);
  assert.match(shown, /Retry After\n5 seconds/);
});

test("partial searches are visible and a later success clears the incomplete state", async () => {
  inspector.methods.select("crafts/fetch");
  fetch = async () => (reply({result: {hits: [], skipped: [], errors: [{error: {code: 1009, message: "unavailable"}}]}}));
  await fire(document.getElementById("send"), "click");
  assert.equal(document.getElementById("status").textContent, "Partial results");
  assert.match(displayedText(document.getElementById("response")), /Incomplete search/);
  fetch = async () => (reply({result: {hits: [], skipped: [], errors: []}}));
  await fire(document.getElementById("send"), "click");
  assert.equal(document.getElementById("status").textContent, "");
  assert.doesNotMatch(displayedText(document.getElementById("response")), /Incomplete search/);
});

test("losing an HTTP response after submitting a write never implies rejection", async () => {
  inspector.state.writeMethods = new Set(["crafts/publish"]);
  inspector.state.replayableMethods = new Set(["crafts/publish"]);
  inspector.methods.select("crafts/publish");
  window.confirm = () => true;
  let calls = 0;
  fetch = async () => { calls += 1; throw new Error("offline"); };
  await fire(document.getElementById("send"), "click");
  assert.equal(calls, 1);
  assert.match(document.getElementById("status").textContent, /may or may not have been applied/);
  assert.match(displayedText(document.getElementById("response")), /Retry with the identical request and the same account/);
});

test("an unrecognized write error is final", async () => {
  inspector.state.writeMethods = new Set(["crafts/publish"]);
  inspector.state.replayableMethods = new Set(["crafts/publish"]);
  inspector.methods.select("crafts/publish");
  window.confirm = () => true;
  fetch = async () => (reply({error: {code: -32099, message: "Future error", data: {extension: ["future"]}}}));
  await fire(document.getElementById("send"), "click");
  assert.equal(document.getElementById("status").textContent, "Request rejected");
  assert.doesNotMatch(displayedText(document.getElementById("response")), /may or may not have been applied/);
});

test("failed reads preserve resource context without implying a write", async () => {
  inspector.methods.select("crafts/fetch");
  fetch = async () => (reply({error: {code: 1001, message: "not-found", data: {resource: {kind: "revision"}}}}));
  await fire(document.getElementById("send"), "click");
  assert.deepEqual(JSON.parse(document.getElementById("raw-response").textContent).error.data, {resource: {kind: "revision"}});
  assert.doesNotMatch(displayedText(document.getElementById("response")), /may have been applied|rejected/);
  assert.doesNotMatch(document.getElementById("status").textContent, /may or may not have been applied/);
});

test("each display option shows its request and response views", async () => {
  inspector.methods.select("crafts/fetch");
  const raw = ' {"jsonrpc":"2.0","id":7,"result":{"count":9007199254740993,"value":1.2300}}\n';
  let calls = 0;
  fetch = async () => { calls += 1; return reply(JSON.parse(raw), raw); };
  await fire(document.getElementById("send"), "click");
  const views = ["request-preview", "json-preview", "raw-preview", "response", "json-response", "raw-response"];
  const rows = {
    summary: ["response"],
    json: ["request-preview", "json-preview", "json-response"],
    raw: ["request-preview", "raw-preview", "raw-response"],
  };
  const shown = () => views.filter(id => !document.getElementById(id).closest("[hidden]"));
  const options = [...document.querySelectorAll('[role="radiogroup"] input[type="radio"]')];
  assert.deepEqual(options.map(node => [node.value, node.parentElement.textContent.trim()]),
    [["summary", "Summary"], ["json", "JSON"], ["raw", "Raw"]]);
  for (const node of options) assert.deepEqual(node.getAttribute("aria-controls").split(" ").sort(), [...views].sort());
  assert.equal(document.getElementById("display-json").checked, true);
  assert.deepEqual(shown(), rows.json);
  assert.equal(document.getElementById("json-response").children[0].localName, "details");
  const updates = mock.method(inspector.preview, "updateRequestPreview");
  for (const mode of ["raw", "summary", "json", "summary", "raw", "json"]) {
    const before = updates.mock.callCount();
    await display(mode);
    assert.deepEqual(options.filter(node => node.checked).map(node => node.value), [mode]);
    assert.deepEqual(shown(), rows[mode], mode);
    assert.equal(!document.getElementById("request-state").closest("[hidden]"), mode !== "summary", mode);
    assert.equal(updates.mock.callCount(), before + 1, mode);
  }
  assert.equal(calls, 1);
  assert.equal(document.getElementById("raw-response").textContent, raw);
});

test("response size counts original UTF-8 bytes in every display mode", async () => {
  inspector.methods.select("crafts/fetch");
  const raw = ' {"jsonrpc":"2.0","id":8,"result":{"text":"café☕","value":1.2300}}\n';
  fetch = async () => reply(JSON.parse(raw), raw);
  await fire(document.getElementById("send"), "click");
  const size = document.getElementById("response-size");
  const expected = `${Buffer.byteLength(raw, "utf8")} B`;
  assert.equal(size.textContent, expected);
  for (const mode of ["summary", "raw", "json"]) {
    await display(mode);
    assert.equal(size.textContent, expected);
  }
});

test("Craft viewers retain revision metadata and preview entrypoint text on expansion", () => {
  const content = "# Résumé\r\n<script>alert(1)</script>\r\n";
  const result = {
    craft: {
      revision: {
        digest: "sha256:" + "a".repeat(64),
        metadata: {name: "portable-name"},
        manifest: {
          craft_document: {size: Buffer.byteLength(content)},
          assets: {"references/image.png": {size: 12}},
        },
        content: {text: content},
      },
      index: {default_revision_digest: "sha256:" + "b".repeat(64)},
    },
  };
  const card = renderResult(result).children[0];
  assert.match(displayedText(card.children[0]), /portable-name/);
  const revision = findFold(card, "Revision");
  assert.equal(revision.children.length, 1);
  const metadata = displayedText(expand(revision));
  assert.match(metadata, /portable-name/);
  assert.match(metadata, /sha256:aaaaaaaa/);
  assert.match(displayedText(expand(findFold(card, "Index"))), /sha256:bbbbbbbb/);
  assert.doesNotMatch(metadata, /Entrypoint|Format/);
  assert.doesNotMatch(metadata, /<script>/);
  const inventory = expand(findFold(card, "Files"));
  const file = inventory.children[0];
  assert.equal(file.children.length, 1);
  assert.equal(file.children[0].textContent, "CRAFT.md");
  const preview = expand(file);
  assert.doesNotMatch(displayedText(preview), /Media Type/);
  assert.equal(preview.children[1].textContent, content);
  assert.equal(preview.children[1].children.length, 0);
  const other = inventory.children[1];
  expand(other);
  assert.equal(other.children.length, 2);
  assert.match(displayedText(other.children[1]), /12 B/);
  assert.match(displayedText(other), /Preview not included/);
});

test("Craft viewers distinguish empty inline text from unfetched files", () => {
  const card = renderResult({
    craft: {
      revision: {
        metadata: {name: "empty-entrypoint"},
        manifest: {craft_document: {size: 0}, assets: {"references/empty.txt": {size: 0}}},
        content: {text: ""},
      },
    },
  }).children[0];
  assert.match(displayedText(card.children[0]), /empty-entrypoint/);
  const files = expand(findFold(card, "Files")).children;
  const empty = expand(files[0]);
  assert.equal(empty.children[1].localName, "pre");
  assert.equal(empty.children[1].textContent, "");
  assert.doesNotMatch(displayedText(empty), /Preview not included/);
  assert.match(displayedText(expand(files[1])), /Preview not included/);
});

test("supporting files have no inline preview", () => {
  const card = renderResult({
    craft: {
      revision: {
        metadata: {name: "custom-content"},
        manifest: {craft_document: {size: 0}, assets: {"references/data.bin": {size: 16}}},
        content: {text: ""},
      },
    },
  }).children[0];
  const inventory = expand(findFold(card, "Files"));
  assert.doesNotMatch(displayedText(inventory), /Entrypoint/);
  const file = inventory.children[1];
  expand(file);
  assert.equal(file.children.length, 2);
  assert.match(displayedText(file), /16 B/);
});

test("store cards distinguish resolved metadata from store search candidates", () => {
  const card = renderResult({store: {metadata: {name: "Team library", uri: "csp+demo://team/store",
    description: "Reusable team knowledge", tags: ["testing"], guidelines: "Keep examples small.",
    curator: {name: "Alice", uri: "example.com/alice"}}, audience: {scope: "personal"}}}).children[0];
  assert.equal(card.className, "entity-card entity-store");
  assert.ok(card.querySelector(".entity-icon.store-mark"));
  assert.match(displayedText(card), /Team library/);
  assert.match(displayedText(card), /personal/);
  assert.match(displayedText(card), /#testing/);
  assert.match(displayedText(card), /Alice/);
  assert.doesNotMatch(displayedText(card), /Keep examples small/);
  assert.match(displayedText(expand(findFold(card, "Guidelines"))), /Keep examples small/);
  const search = renderResult({hits: [{store: {uri: "csp+demo://team/store", browser_url: "https://example.com/team/store"},
    match: {field: "description", text: "API resilience patterns"}}, {store: {uri: "csp+demo://other/store"}}]});
  assert.match(displayedText(search.children[0]), /Hits · 2/);
  assert.equal(search.children[1].className, "entity-card entity-store");
  const link = search.children[1].querySelector("a");
  assert.equal(link.textContent, "Open store");
  assert.equal(link.href, "https://example.com/team/store");
  assert.equal(link.target, "_blank");
  assert.equal(link.rel, "noopener noreferrer");
  assert.equal(search.children[2].querySelector("a"), null);
  assert.match(displayedText(search.children[2]), /csp\+demo:\/\/other\/store/);
  assert.doesNotMatch(displayedText(search), /personal|Curator/);
  assert.match(displayedText(expand(findFold(search.children[1], "Matches"))), /description|API resilience patterns/);
});

test("store search cards only link to valid HTTPS browser URLs", () => {
  for (const browser_url of ["http://example.com", "javascript:alert(1)", "file:///tmp/store",
    "https://alice@example.com/store", "https://example.com:invalid/store", "https://example.com/%xx"]) {
    const view = renderResult({hits: [{store: {uri: "csp+demo://team/store", browser_url}}]});
    assert.equal(view.querySelector("a"), null, browser_url);
  }
});

test("resolved stores explain an unavailable audience observation", () => {
  const card = renderResult({store: {metadata: {name: "Team library", uri: "csp+demo://team/store"}}}).children[0];
  assert.match(displayedText(card), /Audience/);
  assert.match(displayedText(card), /unavailable/);
  assert.doesNotMatch(displayedText(card), /personal|public/);
});

test("created store cards show the acknowledged URI, actual audience scope and metadata digest", () => {
  const digest = "sha256:" + "a".repeat(64);
  const browser_url = "https://example.com/team/store";
  const card = renderResult({store: {uri: "csp+demo://team/store", metadata_digest: digest,
    audience: {scope: "personal"}, browser_url}}).children[0];
  assert.equal(card.className, "entity-card entity-store");
  assert.equal(card.querySelector("a").href, browser_url);
  assert.equal(card.querySelector("a").textContent, "Open store");
  assert.match(displayedText(card), /csp\+demo:\/\/team\/store/);
  assert.match(displayedText(card), /personal/);
  assert.match(displayedText(expand(findFold(card, "Metadata Digest"))), new RegExp(digest));
});

test("updated store cards show the committed metadata digest", () => {
  const digest = "sha256:" + "a".repeat(64);
  const card = renderResult({store: {metadata_digest: digest}}).children[0];
  assert.equal(card.className, "entity-card entity-store");
  assert.match(displayedText(expand(findFold(card, "Metadata Digest"))), new RegExp(digest));
});

test("Craft cards open the backend's selected revision from publication, search and list", () => {
  const browser_url = "https://example.com/team/store/revisions/selected/CRAFT.md";
  const craft = {revision: {digest: "sha256:selected", metadata: {name: "Test craft"}}, browser_url};
  for (const result of [
    {craft: {index: {id: "example", default_revision_digest: "sha256:selected"}, browser_url}},
    {hits: [{craft, matches: []}]},
    {crafts: [craft]},
  ]) {
    const link = renderResult(result).querySelector("a");
    assert.equal(link.href, browser_url);
    assert.equal(link.textContent, "Open Craft");
  }
});

test("Craft cards expose real lifecycle warnings and fold guidance and history", () => {
  const card = renderResult({craft: {
    revision: {
      digest: "sha256:old",
      metadata: {
        name: "Test craft", description: "A useful technique", kinds: ["tutorial"], tags: ["tests"],
        provenance: [{by: "example.com/alice"}],
        applicability_contexts: ["Writing tests"], exclusion_contexts: ["Production data"],
      },
    },
    index: {
      default_revision_digest: "sha256:new",
      deprecated: {reason: "Replaced"},
      revisions: {"sha256:old": {revoked: {reason: "Unsafe"}}},
    },
  }}).children[0];
  assert.equal(card.className, "entity-card entity-craft");
  for (const label of ["A useful technique", "tutorial", "#tests", "Deprecated", "Revoked"]) {
    assert.ok(displayedText(card).includes(label), label);
  }
  assert.doesNotMatch(displayedText(card), /Writing tests|Production data|Unsafe/);
  assert.match(displayedText(expand(findFold(card, "Applicability Contexts"))), /Writing tests/);
  assert.match(displayedText(expand(findFold(card, "Exclusion Contexts"))), /Production data/);
  assert.match(displayedText(expand(findFold(card, "Revoked"))), /Unsafe/);
  const history = findFold(card, "Provenance");
  assert.equal(history.children.length, 1);
  expand(history);
  expand(history);
  assert.equal(history.children.length, 2);
  assert.match(displayedText(history), /example.com\/alice/);
  assert.doesNotMatch(displayedText(card), /Authors/);
});

test("Craft List cards show lifecycle flags and the row timestamp", () => {
  const revision = name => ({digest: "sha256:example", metadata: {name, kinds: ["procedure"]}});
  const updated_at = "2026-09-21T13:07:00.000Z";
  const [active, deprecated, revoked] = renderResult({crafts: [
    {revision: revision("active-default"), updated_at, deprecated: false, default_revision_revoked: false},
    {revision: revision("deprecated-craft"), updated_at, deprecated: true, default_revision_revoked: false},
    {revision: revision("revoked-default"), updated_at, deprecated: false, default_revision_revoked: true},
  ]}).children;
  assert.equal(active.querySelector(".card-badge.warning"), null);
  assert.equal(deprecated.querySelector(".card-badge.warning").textContent, "Deprecated");
  assert.match(displayedText(deprecated), /2026-09-21T13:07:00.000Z/);
  assert.equal(findFold(deprecated, "Index"), undefined);
  assert.equal(revoked.querySelector(".card-badge.warning").textContent, "Revoked");
  assert.equal(findFold(revoked, "Revoked"), undefined);
});

test("Craft Search cards use the flat timestamp and deprecation flag", () => {
  const card = renderResult({hits: [{craft: {
    revision: {metadata: {name: "retired-craft"}},
    updated_at: "2026-09-21T13:07:00.000Z",
    deprecated: true,
  }, matches: [], matches_truncated: false}]}).querySelector(".entity-craft");
  assert.equal(card.querySelector(".card-badge.warning").textContent, "Deprecated");
  assert.match(displayedText(card), /2026-09-21T13:07:00.000Z/);
  assert.equal(findFold(card, "Index"), undefined);
});

test("mutation, file and unknown results retain details without claiming verification", () => {
  const publication = renderResult({craft: {index: {id: "craft_identity"}}}).children[0];
  assert.match(displayedText(publication), /craft_identity/);
  const deletion = renderResult({craft: {tombstone: {id: "craft_identity", deleted: {reason: "Wrong store"}}}}).children[0];
  assert.match(displayedText(deletion), /craft_identity/);
  assert.equal(deletion.querySelector(".card-badge.warning").textContent, "Deleted");
  assert.match(displayedText(expand(findFold(deletion, "Tombstone"))), /Wrong store/);
  const content = "<script>example</script>";
  const file = renderResult({asset: {size: new TextEncoder().encode(content).length, text: content}}, {path: "references/example.html"}).children[0];
  assert.equal(file.className, "entity-card entity-file");
  assert.doesNotMatch(displayedText(file), /<script>/);
  const preview = expand(findFold(file, "Text"));
  assert.equal(preview.children[0].textContent, content);
  assert.equal(preview.children[0].children.length, 0);
  const unknown = renderResult({extension: {answer: 42}}).children[0];
  assert.match(displayedText(expand(findFold(unknown, "Extension"))), /42/);
  assert.doesNotMatch(displayedText(publication), /Verified|Trusted/);
});

test("expanded history and evidence keep readable records and nested fields", () => {
  const card = renderResult({craft: {revision: {metadata: {name: "Example", provenance: [
    {action: "created", by: "example.com/alice", at: "2026-10-22", environment: {"csp.client.name": "sdk"}},
    {action: "revised", by: "example.com/bob", at: "2026-10-23", parent: "sha256:parent"},
  ], evidence: [{kind: "test", summary: "<script>Not executed</script>", result: "failure",
    references: [{type: "url", value: "file:///example"}]}]}}}}).children[0];
  const history = expand(findFold(card, "Provenance"));
  assert.equal(history.children.length, 2);
  assert.equal(history.children[0].localName, "article");
  assert.match(displayedText(history), /Created/);
  assert.match(displayedText(history), /Revised/);
  assert.match(displayedText(history), /example.com\/alice/);
  assert.match(displayedText(history), /CSP Client Name/);
  assert.doesNotMatch(displayedText(history), /csp.client.name/);
  const evidence = expand(findFold(card, "Evidence"));
  const record = evidence.children[0];
  assert.equal(record.children[1].textContent, "<script>Not executed</script>");
  assert.equal(record.children[1].children.length, 0);
  assert.match(displayedText(record), /failure/);
  assert.match(displayedText(record), /file:\/\/\/example/);
  const boolean = valueNode(false);
  assert.equal(boolean.textContent, "No");
  assert.equal(valueNode(0).textContent, "0");
  assert.equal(valueNode(null).textContent, "Not provided");
  const digest = "sha256:" + "a".repeat(64);
  assert.equal(valueNode({[digest]: false}).children[1].children[0].textContent, digest);
});

test("evidence displays every file and URL reference as inert text", () => {
  let requests = 0;
  fetch = async () => { requests++; throw new Error("unexpected reference resolution"); };
  const references = [
    {type: "url", value: "https://ci.example.com/runs/123"},
    {type: "file", value: "references/<img src=x onerror=alert(1)>.json"},
    {type: "url", value: "javascript:alert(1)"},
  ];
  const card = renderResult({craft: {revision: {metadata: {name: "Example", evidence: [
    {kind: "test", summary: "Retry validation", references},
  ]}}}}).children[0];
  const record = expand(findFold(card, "Evidence")).children[0];
  const group = record.querySelector(".record-references");
  assert.equal(group.querySelector("h4").textContent, "References");
  assert.deepEqual([...group.querySelectorAll("dt")].map(node => node.textContent), references.map(reference => reference.type));
  assert.deepEqual([...group.querySelectorAll("dd")].map(node => node.textContent), references.map(reference => reference.value));
  assert.equal(group.querySelector("a,img,script,b,iframe,button"), null);
  assert.equal(requests, 0);
});

test("local Inspector failures never appear as raw backend responses", async () => {
  inspector.methods.select("crafts/fetch");
  fetch = async () => reply({inspector_error: {code: "TransportError", message: "connection closed"}});
  await fire(document.getElementById("send"), "click");
  assert.match(displayedText(document.getElementById("response")), /Inspector Error[\s\S]*TransportError/);
  assert.equal(document.getElementById("response-size").textContent, "");
  assert.equal(document.getElementById("raw-response").textContent, "No backend response received.");
  assert.equal(document.getElementById("json-response").textContent, "No backend response received.");
});

for (const [code, retryable] of [
  [-32602, false],
  [1007, false],
  [1009, true],
  [-32099, false],
  [-32603, true],
]) {
  test(`raw mutation error ${code} is ${retryable ? "retryable" : "final"}`, async () => {
    inspector.state.writeMethods = new Set(["crafts/publish"]);
    inspector.state.replayableMethods = new Set(["crafts/publish"]);
    inspector.methods.select("crafts/publish");
    window.confirm = () => true;
    fetch = async () => reply({jsonrpc: "2.0", id: 9, error: {code, message: "failure"}});
    await fire(document.getElementById("send"), "click");
    assert.match(document.getElementById("status").textContent, retryable ? /Retry with the identical request and the same account/ : /Request rejected/);
  });
}


test("shared display settings switch both panels and preserve the captured request", async () => {
  inspector.methods.select("crafts/fetch");
  const disclosure = document.getElementById("request-disclosure");
  assert.equal(document.getElementById("display-json").checked, true);
  assert.equal(disclosure.open, false);
  assert.equal(document.getElementById("request-state").textContent, "Preview");
  const request = '{"jsonrpc":"2.0","id":42,"method":"crafts/fetch","params":{"text":"caf\\u00e9"}}\n';
  let calls = 0;
  fetch = async (path) => {
    assert.equal(path, "/api/exchange");
    calls += 1;
    return reply({jsonrpc: "2.0", id: 42, result: {}}, undefined, request);
  };
  await fire(document.getElementById("send"), "click");
  assert.equal(document.getElementById("display-json").checked, true);
  assert.equal(document.getElementById("request-preview").hidden, false);
  assert.equal(disclosure.open, false);
  assert.equal(document.getElementById("request-state").textContent, "Sent");
  disclosure.querySelector("summary").click();
  assert.equal(disclosure.open, true);
  assert.equal(document.getElementById("json-preview").hidden, false);
  assert.equal(document.getElementById("json-response").hidden, false);
  assert.equal(document.getElementById("raw-response").hidden, true);
  assert.equal(document.getElementById("json-preview").children[0].localName, "details");
  display("raw");
  assert.equal(document.getElementById("raw-preview").hidden, false);
  assert.equal(document.getElementById("json-preview").hidden, true);
  assert.equal(document.getElementById("raw-preview").textContent, request);
  assert.equal(document.getElementById("raw-response").hidden, false);
  assert.equal(document.getElementById("json-response").hidden, true);
  display("summary");
  assert.equal(document.getElementById("request-preview").hidden, true);
  assert.equal(disclosure.open, true);
  assert.equal(document.getElementById("raw-response").hidden, true);
  assert.equal(document.getElementById("response").hidden, false);
  display("raw");
  assert.equal(disclosure.open, true);
  assert.equal(document.getElementById("raw-preview").hidden, false);
  assert.equal(document.getElementById("raw-response").hidden, false);
  display("json");
  assert.equal(document.getElementById("json-preview").hidden, false);
  assert.equal(document.getElementById("json-response").hidden, false);
  assert.equal(document.getElementById("raw-preview").hidden, true);
  assert.equal(document.getElementById("raw-response").hidden, true);
  display("summary");
  assert.equal(calls, 1);
});

test("local refusal clears an earlier sent request instead of inventing an envelope", async () => {
  inspector.methods.select("crafts/fetch");
  fetch = async () => reply({inspector_error: {code: "InvalidParameter", message: "invalid request", data: {}, retryable: false}});
  await fire(document.getElementById("send"), "click");
  assert.equal(document.getElementById("request-state").textContent, "Not sent");
  assert.match(document.getElementById("preview-note").textContent, /No complete request sent/);
  assert.equal(JSON.parse(document.getElementById("raw-preview").textContent).id, "<assigned on Send>");
});

test("lost HTTP responses leave sent-request status unknown", async () => {
  inspector.methods.select("crafts/fetch");
  fetch = async () => { throw new Error("offline"); };
  await fire(document.getElementById("send"), "click");
  assert.equal(document.getElementById("request-state").textContent, "Unknown");
  assert.match(document.getElementById("preview-note").textContent, /Sending may have occurred/);
});

test("streamed single and batch requests render while the backend response is pending", async () => {
  for (const batch of [false, true]) {
    inspector.methods.select("crafts/fetch");
    const params = batch ? [{text: "café"}, {text: "second"}] : {text: "café"};
    document.getElementById("params").value = JSON.stringify(params);
    const calls = (batch ? params : [params]).map((params, index) => ({jsonrpc: "2.0", id: batch ? index : 42, method: "crafts/fetch", params}));
    const request = JSON.stringify(batch ? calls : calls[0]) + "\n";
    let stream;
    fetch = async (_path, options) => {
      assert.equal(options.headers.Accept, "application/x-ndjson");
      return {headers: {get: () => "application/x-ndjson; charset=utf-8"},
        body: new ReadableStream({start(controller) { stream = controller; }})};
    };
    const sending = fire(document.getElementById("send"), "click");
    await new Promise(setImmediate);
    assert.equal(document.getElementById("request-state").textContent, "Sending");
    const bytes = new TextEncoder().encode(JSON.stringify({request}) + "\n");
    for (const byte of bytes) stream.enqueue(Uint8Array.of(byte));
    await new Promise(setImmediate);
    assert.equal(document.getElementById("raw-preview").textContent, request);
    assert.equal(document.getElementById("request-state").textContent, "Sent");
    assert.match(displayedText(document.getElementById("json-preview")), /jsonrpc/);
    assert.equal(document.getElementById("raw-response").textContent, "Waiting for backend…");
    assert.equal(document.getElementById("send").disabled, true);
    display("json");
    assert.equal(document.getElementById("request-preview").hidden, false);
    const replies = calls.map(call => ({jsonrpc: "2.0", id: call.id, result: {text: "café"}}));
    const raw = JSON.stringify(batch ? replies.reverse() : replies[0]) + "\n";
    stream.enqueue(new TextEncoder().encode(JSON.stringify({response: raw}) + "\n"));
    stream.close();
    await sending;
    assert.equal(document.getElementById("raw-response").textContent, raw);
    assert.equal(document.getElementById("send").disabled, false);
    display("summary");
  }
});

test("a lost or truncated response stream preserves an already captured request", async () => {
  for (const failure of ["disconnect", "truncated", "backend"]) {
    inspector.state.writeMethods = new Set(["crafts/publish"]);
    inspector.state.replayableMethods = new Set(["crafts/publish"]);
    inspector.methods.select("crafts/publish");
    window.confirm = () => true;
    const request = '{"jsonrpc":"2.0","id":7,"method":"crafts/publish","params":{}}\n';
    let stream;
    fetch = async () => ({headers: {get: () => "application/x-ndjson"},
      body: new ReadableStream({start(controller) { stream = controller; }})});
    const sending = fire(document.getElementById("send"), "click");
    await new Promise(setImmediate);
    stream.enqueue(new TextEncoder().encode(JSON.stringify({request}) + "\n"));
    await new Promise(setImmediate);
    if (failure === "disconnect") stream.error(new Error("connection lost"));
    else {
      if (failure === "backend") stream.enqueue(new TextEncoder().encode(JSON.stringify({inspector_error: {code: "TransportError", message: "backend exited", data: {}, retryable: true}}) + "\n"));
      stream.close();
    }
    await sending;
    assert.equal(document.getElementById("raw-preview").textContent, request);
    assert.equal(document.getElementById("raw-response").textContent, "No backend response received.");
    assert.match(document.getElementById("status").textContent, /may or may not have been applied/);
  }
});

test("editing a captured request restores its preview without changing the response", async () => {
  inspector.methods.select("crafts/fetch");
  const captured = '{"jsonrpc":"2.0","id":42,"method":"crafts/fetch","params":{}}\n';
  fetch = async () => reply({jsonrpc: "2.0", id: 42, result: {}}, undefined, captured);
  await fire(document.getElementById("send"), "click");
  display("json");
  assert.equal(document.getElementById("raw-preview").textContent, captured);
  assert.equal(document.getElementById("request-state").textContent, "Sent");
  const response = document.getElementById("raw-response").textContent;
  fetch = () => { throw new Error("preview must not send"); };
  inspector.methods.select("crafts/fetch");
  const editor = document.getElementById("params");
  editor.value = JSON.stringify({text: "café <script>"});
  fire(editor, "input");
  assert.deepEqual(JSON.parse(document.getElementById("raw-preview").textContent), {
    jsonrpc: "2.0", id: "<assigned on Send>", method: "crafts/fetch", params: {text: "café <script>"},
  });
  assert.equal(document.getElementById("request-state").textContent, "Preview");
  assert.equal(document.getElementById("raw-response").textContent, response);
  editor.value = '{"text":';
  fire(editor, "input");
  assert.match(document.getElementById("raw-preview").textContent, /Complete valid JSON/);
  assert.match(document.getElementById("json-preview").textContent, /Complete valid JSON/);
  inspector.methods.select("rpc.discover");
  assert.equal(JSON.parse(document.getElementById("raw-preview").textContent).method, "rpc.discover");
  display("summary");
  assert.equal(document.getElementById("request-preview").hidden, true);
});

test("batch preview shows separate JSON-RPC envelopes with positional IDs", () => {
  inspector.methods.select("crafts/fetch");
  display("json");
  const batch = [{"craft_uri": "csp+demo://example/store#one"}, {"craft_uri": "csp+demo://example/store#two"}];
  const editor = document.getElementById("params");
  editor.value = JSON.stringify(batch);
  fire(editor, "input");
  assert.deepEqual(JSON.parse(document.getElementById("raw-preview").textContent), batch.map((params, id) => ({jsonrpc: "2.0", id, method: "crafts/fetch", params})));
  display("summary");
});

test("read batch viewer correlates reversed responses to the requested Crafts", async () => {
  inspector.methods.select("crafts/fetch");
  const inputs = [{"craft_uri": "csp+demo://example/store#good"}, {"craft_uri": "csp+demo://other/store#missing"}];
  document.getElementById("params").value = JSON.stringify(inputs);
  const body = [
    {jsonrpc: "2.0", id: 1, error: {code: 1001, message: "not-found"}},
    {jsonrpc: "2.0", id: 0, result: {
      craft: {revision: {digest: "selected", metadata: {name: "Good Craft"}},
        index: {default_revision_digest: "selected", revisions: {selected: {by: "example.com/publisher"}}}},
    }},
  ];
  const raw = " " + JSON.stringify(body) + " ";
  fetch = async (path, options) => {
    assert.deepEqual(JSON.parse(options.body), {method: "crafts/fetch", params: inputs});
    return reply(body, raw);
  };
  await fire(document.getElementById("send"), "click");
  assert.equal(document.getElementById("status").textContent, "Partial results");
  const cards = document.getElementById("response").children[0].children;
  assert.equal(cards.length, 2);
  assert.match(cards[0].children[0].textContent, /Request 2: .*missing/);
  assert.match(cards[1].children[0].textContent, /Request 1: .*good/);
  assert.match(displayedText(cards[1]), /Published to store by\nexample.com\/publisher/);
  assert.equal(cards[0].className, "response-error");
  assert.notEqual(cards[1].className, "response-error");
  assert.equal(document.getElementById("raw-response").textContent, raw);
});

for (const delivery of [{base64: "aW1hZ2U="}, {url: "https://storage.example/image.png"}]) {
  test(`mixed file batches preview ${Object.keys(delivery)[0]} beside text and per-item errors`, async () => {
    inspector.methods.select("crafts/assets/fetch");
    inspector.state.previewTypes = {"image/png": "image"};
    const uri = "csp+demo://example/store#craft_example@sha256:example";
    const inputs = ["assets/image.png", "references/example.yml", "assets/missing.png"].map(path => ({"craft_uri": uri, path}));
    document.getElementById("params").value = JSON.stringify(inputs);
    const body = [
      {jsonrpc: "2.0", id: 2, error: {code: 1001, message: "not-found"}},
      {jsonrpc: "2.0", id: 1, result: {asset: {size: 13, text: "name: Example"}}},
      {jsonrpc: "2.0", id: 0, result: {asset: {size: 5, ...delivery}}},
    ];
    const raw = JSON.stringify(body);
    const previews = [];
    window.URL.createObjectURL = () => "blob:batch-image";
    window.URL.revokeObjectURL = () => {};
    fetch = async (path, options) => {
      if (path === "/api/exchange") {
        assert.deepEqual(JSON.parse(options.body), {method: "crafts/assets/fetch", params: inputs});
        return reply(body, raw);
      }
      assert.equal(path, "/api/file-preview");
      previews.push(JSON.parse(options.body));
      return {ok: true, headers: {get: () => "image/png"}, blob: async () => new Blob()};
    };
    await fire(document.getElementById("send"), "click");
    await new Promise(resolve => setImmediate(resolve));
    const cards = document.getElementById("response").children[0].children;
    assert.match(cards[0].textContent, /Request 3/);
    assert.equal(cards[0].className, "response-error");
    assert.match(expand(findFold(cards[1].querySelector(".entity-file"), "Text")).textContent, /name: Example/);
    assert.equal(cards[2].querySelector("img").src, "blob:batch-image");
    assert.equal(cards[2].querySelector("button"), null);
    assert.deepEqual(previews, [inputs[0]]);
    assert.equal(document.getElementById("status").textContent, "Partial results");
    assert.equal(document.getElementById("raw-response").textContent, raw);
  });
}

test("write parameter arrays cannot reach confirmation or the HTTP adapter", async () => {
  inspector.state.writeMethods.add("crafts/publish");
  inspector.methods.select("crafts/publish");
  document.getElementById("params").value = "[{}, {}]";
  window.confirm = () => { throw new Error("must not confirm"); };
  fetch = async () => { throw new Error("must not send"); };
  await fire(document.getElementById("send"), "click");
  assert.match(document.getElementById("status").textContent, /Batch inspection is read only/);
});


test("skipped content alone marks a search incomplete", async () => {
  inspector.methods.select("crafts/search");
  const result = {hits: [], skipped: [{path: "references/x", reason: "invalid_utf8"}], errors: []};
  fetch = async () => reply({result});
  await fire(document.getElementById("send"), "click");
  assert.equal(document.getElementById("status").textContent, "Partial results");
  assert.match(displayedText(document.getElementById("response")), /Skipped/);
});

test("search cards use craft names and retain evidence and skipped details", () => {
  const renderResult = inspector.response.renderResult;
  const viewer = renderResult({hits: [{craft: {revision: {metadata: {name: "retry-helper"}}}, matches: [{path: "CRAFT.md", lines: "2:2", text: "Retry-After"}], "matches_truncated": false}], skipped: [{reason: "result_limit"}], errors: []});
  assert.match(displayedText(viewer.children[0]), /Hits · 1/);
  assert.match(displayedText(viewer.children[0]), /Result limit reached/);
  assert.match(displayedText(viewer.children[1]), /retry-helper/);
  assert.match(displayedText(expand(findFold(viewer.children[1], "Matches"))), /Retry-After/);
  assert.match(displayedText(findFold(viewer.children[1], "Matches")), /2:2/);
  assert.match(displayedText(expand(findFold(viewer, "Skipped"))), /result_limit/);
});

test("incomplete and empty collections remain explicit with details available", () => {
  const viewer = renderResult({hits: [], skipped: [], errors: [{error: {code: 1009, message: "unavailable"}}]});
  assert.match(displayedText(viewer), /Hits · 0/);
  assert.match(displayedText(viewer), /Incomplete search/);
  assert.match(findFold(viewer, "Errors").className, /response-error/);
  assert.match(displayedText(expand(findFold(viewer, "Errors"))), /unavailable/);
  assert.match(displayedText(renderResult({hits: []})), /No results returned/);
});

test("search omissions, failures and truncation use their separate response field names", () => {
  const viewer = renderResult({hits: [{craft: {revision: {metadata: {name: "retry-helper"}, authors: ["example.com/alice"]}}, matches: [], "matches_truncated": true}],
    skipped: [{reason: "file_too_large", "craft_uri": "csp+demo://team/store#craft_example", path: "references/log.txt"}],
    errors: [{store: "csp+demo://other/store", error: {code: 1009, message: "unavailable"}}]});
  const card = viewer.children[1];
  assert.match(displayedText(card), /Contributor credits\nexample.com\/alice/);
  assert.doesNotMatch(displayedText(card), /Credited for this revision|Published in this store by|Upstream revision/);
  assert.match(displayedText(expand(findFold(card, "Matches Truncated"))), /Yes/);
  const skipped = displayedText(expand(findFold(viewer, "Skipped")));
  assert.match(skipped, /Craft URI\s+csp\+demo:\/\/team\/store#craft_example/);
  assert.match(skipped, /Reason\s+file_too_large/);
  assert.match(skipped, /Path\s+references\/log.txt/);
  assert.doesNotMatch(skipped, /unavailable/);
  const errors = displayedText(expand(findFold(viewer, "Errors")));
  assert.match(errors, /Store\s+csp\+demo:\/\/other\/store/);
  assert.match(errors, /Code\s+1009/);
  assert.match(errors, /Message\s+unavailable/);
  assert.doesNotMatch(errors, /file_too_large/);
  assert.doesNotMatch(displayedText(viewer), /Coverage|Scope|Technical Details|more available/);
  const empty = renderResult({hits: [], skipped: [], errors: []});
  for (const field of ["Skipped", "Errors"]) {
    assert.match(displayedText(expand(findFold(empty, field))), /0 items/);
  }
});

test("Craft details keep contributor order and use the selected revision's publication", () => {
  const upstream = "csp+demo://origin/library#craft_4z3gq4mysx9j79mr9dby5grfgq@sha256:" + "a".repeat(64);
  const card = renderResult({
    craft: {revision: {digest: "older", metadata: {name: "retry-helper", provenance: [
      {action: "created", by: "example.com/zoe"},
      {action: "revised", by: "example.com/bob"},
      {action: "revised", by: "example.com/alice"},
      {action: "revised", by: "example.com/bob"},
    ]}},
    index: {default_revision_digest: "newer", revisions: {
      older: {by: "example.com/publisher", source: upstream},
      newer: {by: "example.com/charlie", source: "another source"},
    }}},
  }, {"craft_uri": "csp+demo://team/library#craft_4z3gq4mysx9j79mr9dby5grfgq@older"}).children[0];
  const facts = Object.fromEntries([...card.querySelectorAll("dt")].map(term => [term.textContent, term.nextElementSibling.textContent]));
  assert.equal(facts["Contributor credits"], "example.com/zoe, example.com/bob, example.com/alice");
  assert.equal(facts["Credited for this revision"], "example.com/bob");
  assert.equal(facts["Published to library by"], "example.com/publisher");
  assert.equal(facts["Upstream revision"], upstream);
  assert.equal(card.querySelector("a"), null);
  assert.doesNotMatch(displayedText(card), /example.com\/charlie|another source/);
});

test("a first revision credits its creator and names the publisher when the store name is unavailable", () => {
  const result = {
    craft: {revision: {digest: "first", metadata: {name: "retry-helper", provenance: [{action: "created", by: "example.com/alice"}]}},
      index: {default_revision_digest: "first", revisions: {first: {by: "example.com/bob"}}}},
  };
  for (const input of [undefined, {"craft_uri": "csp+file:///#craft"}, {"craft_uri": `csp+demo://team/${"long".repeat(11)}#craft`}]) {
    const card = renderResult(result, input).children[0];
    assert.match(displayedText(card), /Contributor credits\nexample.com\/alice/);
    assert.match(displayedText(card), /Credited for this revision\nexample.com\/alice/);
    assert.match(displayedText(card), /Published in this store by\nexample.com\/bob/);
    assert.doesNotMatch(displayedText(card), /Upstream revision/);
  }
});

test("per-store search failures show action guidance and bounded facts as text", () => {
  const viewer = renderResult({hits: [], skipped: [], errors: [
    {store: "csp+demo://busy/store", error: {code: 1009, message: "<img src=x onerror=alert(1)>", data: {retry_after: 30,
      resource: {kind: "store"}, backend: {namespace: "github", reason: "rate_limited", metadata: {httpStatus: 429}}}}},
    {store: "csp+demo://gone/store", error: {code: 1004, message: "read-only", data: {resource: {kind: "store"}}}},
    {error: {code: 4242, message: "future", data: {retry_after: 5, reason: "rate_limited"}}},
    {store: "csp+demo://text/store", error: {code: "1009", message: "unavailable", data: {retry_after: 9}}},
    {error: {code: 1003, message: "permission-denied"}},
    {store: "csp+demo://broken/store", error: {code: -32603, message: "Internal error", data: {diagnostic_id: "0".repeat(32)}}},
  ]});
  const fold = expand(findFold(viewer, "Errors"));
  const [busy, gone, future, text, storeless, internal] = [...fold.children]
    .filter(child => child.localName === "article").map(displayedText);
  assert.match(busy, /Code\nUnavailable \(1009\)/);
  assert.match(busy, /Message\n<img src=x onerror=alert\(1\)>/);
  assert.match(busy, /Store\ncsp\+demo:\/\/busy\/store/);
  assert.match(busy, /Resource\nstore/);
  assert.match(busy, /Retry After\n30 seconds/);
  assert.match(busy, /Backend\ngithub: rate_limited \(httpStatus=429\)/);
  assert.ok(busy.includes(errorActionText.Unavailable));
  // A code a search cannot carry, or a store-less failure other than Unavailable, is guided as Unavailable.
  assert.match(gone, /Code\nReadOnly \(1004\)/);
  assert.ok(gone.endsWith(errorActionText.Unavailable));
  assert.match(future, /Code\nRPC error \(4242\)/);
  assert.match(future, /Retry After\n5 seconds/);
  assert.ok(future.endsWith(errorActionText.Unavailable));
  assert.doesNotMatch(text, /Code|Retry After/);
  assert.ok(text.endsWith(errorActionText.Unavailable));
  assert.match(storeless, /Code\nPermissionDenied \(1003\)/);
  assert.ok(storeless.endsWith(errorActionText.Unavailable));
  assert.match(internal, /Diagnostic ID\n0{32}/);
  assert.ok(internal.endsWith(errorActionText.Unavailable));
  assert.equal(fold.querySelector("img"), null);
});

test("non-dev read and write responses expose canonical fields without a catch-all section", () => {
  const cases = [
    [{store: {metadata: {name: "Team library", uri: "csp+demo://team/store"}, audience: {scope: "personal"}}},
      ["Store"], ["Audience", "personal"]],
    [{craft: {revision: {digest: "sha256:revision", metadata: {name: "retry-helper"}}, index: {"default_revision_digest": "sha256:current"}, index_digest: "sha256:index"}},
      ["Revision", "Index", "Index Digest"], []],
    [{asset: {size: 1, base64: "AA=="}}, [], ["File", "Size", "1 B"]],
    [{craft: {index: {id: "craft_retry"}, index_digest: "sha256:index", revision: {digest: "sha256:revision"}}},
      ["Index", "Index Digest", "Revision"], []],
    [{permissions: [{role: "reader", status: "active"}]}, ["Permissions"], []],
    [{methods: [{name: "crafts/fetch"}], openrpc: "1.4.1", info: {version: "0.19.0"}},
      ["Methods", "OpenRPC", "Info"], []],
  ];
  for (const [result, sections, labels] of cases) {
    const card = renderResult(result).children[0];
    for (const section of sections) assert.ok(findFold(card, section), section);
    for (const label of labels) assert.ok(displayedText(card).includes(label), label);
    assert.doesNotMatch(displayedText(card), /Technical Details|Request details/);
  }
});

function openTestFiles() {
  inspector.state.writeMethods.add("crafts/update");
  inspector.methods.select("crafts/update");
  const params = {
    craft_uri: "csp+https://github.com/owner/store#example",
    by: "github.com/alice",
    expected_index_digest: "sha256:index",
    revision: {
      document: "<script>original</script>\r\n",
      assets: {"references/settings.yml": {text: "name: example\n"}},
    },
  };
  document.getElementById("params").value = JSON.stringify(params);
  inspector.files.openFiles();
  assert.equal(document.getElementById("file-content").value, params.revision.document.replaceAll("\r\n", "\n"));
  assert.equal(inspector.state.fileDraft.files[0].text, params.revision.document);
  fire(document.getElementById("file-list").children[1], "click");
  return params;
}

function selectJsonEditor(checked) {
  const checkbox = document.getElementById("request-json");
  checkbox.checked = checked;
  return fire(checkbox, "change");
}

test("file preview follows request fields, contents, paths, encoding, new files, and uploads", async () => {
  display("json");
  openTestFiles();
  fetch = () => { throw new Error("preview must not prepare or send"); };
  const preview = () => JSON.parse(document.getElementById("raw-preview").textContent).params;
  const author = document.getElementById("request-fields").children[1].children[0].children[0];
  author.value = "github.com/new-author";
  fire(author, "input");
  assert.equal(preview().by, author.value);
  fire(document.getElementById("file-list").children[1], "click");
  const path = document.getElementById("file-path");
  path.value = "references/note.md";
  fire(path, "input");
  const content = document.getElementById("file-content");
  content.value = "\ufeffCafé <script>\r\n";
  fire(content, "input");
  assert.equal(preview().revision.assets[path.value].text, content.value);
  assert.ok(!Object.hasOwn(preview().revision.assets, "craft_manifest.json"));
  assert.equal(document.getElementById("preview-note").hidden, true);
  const encoded = Buffer.from(content.value).toString("base64");
  const encoding = document.getElementById("file-encoding");
  encoding.value = "base64";
  fire(encoding, "change");
  assert.equal(preview().revision.assets[path.value].base64, encoded);
  fire(document.getElementById("add-file"), "click");
  assert.ok(Object.hasOwn(preview().revision.assets, "references/new-file.md"));
  const bytes = Uint8Array.from([0, 255]);
  await fire(document.getElementById("upload-files"), "change", {target: {files: [
    {name: "image.bin", size: bytes.length, arrayBuffer: async () => bytes.buffer},
  ], value: "chosen"}});
  assert.equal(preview().revision.assets["assets/image.bin"].base64, "AP8=");
  fire(document.getElementById("remove-file"), "click");
  assert.ok(!Object.hasOwn(preview().revision.assets, "assets/image.bin"));
  display("summary");
  inspector.files.closeFiles();
});

test("file edits prepare automatically before write confirmation", async () => {
  const original = openTestFiles();
  assert.equal(document.getElementById("file-editor").hidden, false);
  assert.equal(document.getElementById("params").readOnly, true);
  assert.equal(document.getElementById("file-list").children.length, 2);
  const content = document.getElementById("file-content");
  content.value = "edited";
  fire(content, "input");
  let prepared = false;
  fetch = async (path, options) => {
    assert.equal(path, "/api/prepare");
    const files = JSON.parse(options.body);
    assert.equal(files.files[1].text, "edited");
    prepared = true;
    return {ok: true, json: async () => publicationParams({}, files.files, "CRAFT.md")};
  };
  window.confirm = () => { assert.equal(prepared, true); return false; };
  await fire(document.getElementById("send"), "click");
  assert.equal(document.getElementById("status").textContent, "Write canceled");
  assert.equal(document.getElementById("file-editor").hidden, false);
  assert.equal(JSON.parse(document.getElementById("params").value).by, original.by);
  inspector.files.closeFiles();
});

test("switching to JSON stays local and Send prepares the files without changing the draft", async () => {
  const original = openTestFiles();
  const list = document.getElementById("file-list");
  fire(list.children[0], "click");
  assert.equal(document.getElementById("file-content").value, original.revision.document.replaceAll("\r\n", "\n"));
  const content = document.getElementById("file-content");
  content.value = "<img>Changed café\n";
  fire(content, "input");
  const expected = {...original, revision: {...original.revision, document: content.value}};
  const calls = [];
  fetch = async path => { calls.push(path); throw new Error("Switching editors must stay local"); };
  await selectJsonEditor(true);
  assert.deepEqual(calls, []);
  assert.deepEqual(JSON.parse(document.getElementById("params").value), expected);
  assert.deepEqual(JSON.parse(document.getElementById("raw-preview").textContent).params, expected);
  assert.equal(document.getElementById("request-state").textContent, "Preview");
  assert.equal(document.getElementById("file-editor").hidden, true);
  const editor = document.getElementById("params");
  const edited = editor.value;
  const prepared = {revision: {document: "canonical file"}};
  fetch = async (path, options) => {
    calls.push(path);
    if (path === "/api/methods?refresh=1") return {ok: true, json: async () => ({})};
    const body = JSON.parse(options.body);
    if (path === "/api/prepare") {
      assert.deepEqual(body, {files: [{path: "CRAFT.md", text: expected.revision.document},
        {path: "references/settings.yml", ...expected.revision.assets["references/settings.yml"]}]});
      return {ok: true, json: async () => prepared};
    }
    assert.equal(path, "/api/exchange");
    assert.deepEqual(body, {
      method: "crafts/update",
      params: {
        craft_uri: expected.craft_uri,
        by: expected.by,
        expected_index_digest: expected.expected_index_digest,
        revision: {document: "canonical file"},
      },
      confirm: true,
    });
    return reply({result: {}});
  };
  window.confirm = () => true;
  await fire(document.getElementById("send"), "click");
  assert.deepEqual(calls, ["/api/prepare", "/api/exchange", "/api/methods?refresh=1"]);
  assert.equal(editor.value, edited);
});

test("late captures and responses cannot replace edits or a different method preview", async () => {
  for (const change of ["edit", "method"]) {
    inspector.methods.select("crafts/fetch");
    document.getElementById("params").value = '{"text":"submitted"}';
    let stream;
    fetch = async (_path, options) => {
      assert.deepEqual(JSON.parse(options.body), {method: "crafts/fetch", params: {text: "submitted"}});
      return {headers: {get: () => "application/x-ndjson"},
        body: new ReadableStream({start(controller) { stream = controller; }})};
    };
    const sending = fire(document.getElementById("send"), "click");
    await new Promise(setImmediate);
    if (change === "edit") {
      document.getElementById("params").value = '{"text":"new draft"}';
      fire(document.getElementById("params"), "input");
    } else inspector.methods.select("rpc.discover");
    const preview = document.getElementById("raw-preview").textContent;
    const request = '{"jsonrpc":"2.0","id":9,"method":"crafts/fetch","params":{"text":"submitted"}}\n';
    stream.enqueue(new TextEncoder().encode(JSON.stringify({request}) + "\n"));
    await new Promise(setImmediate);
    assert.equal(document.getElementById("request-state").textContent, "Preview");
    assert.equal(document.getElementById("raw-preview").textContent, preview);
    stream.enqueue(new TextEncoder().encode(JSON.stringify({response: '{"jsonrpc":"2.0","id":9,"result":{}}\n'}) + "\n"));
    stream.close();
    await sending;
    assert.equal(document.getElementById("raw-preview").textContent, preview);
    assert.equal(document.getElementById("request-state").textContent, "Preview");
  }
});

test("sending files shows the captured ID and prepared contents", async () => {
  const original = openTestFiles();
  const prepared = {revision: {document: "canonical file", assets: original.revision.assets}};
  const expected = {...original, revision: {...original.revision, document: "canonical file"}};
  const request = JSON.stringify({jsonrpc: "2.0", id: 84, method: "crafts/update", params: expected}) + "\n";
  window.confirm = () => true;
  fetch = async (path, options) => {
    if (path === "/api/prepare") return {ok: true, json: async () => prepared};
    if (path === "/api/methods?refresh=1") return {ok: true, json: async () => ({examples: {}})};
    const body = JSON.parse(options.body);
    assert.deepEqual(body, {method: "crafts/update", params: expected, confirm: true});
    assert.ok(!options.body.includes("<assigned on Send>") && !options.body.includes("craft_manifest.json"));
    return reply({jsonrpc: "2.0", id: 84, result: {}}, undefined, request);
  };
  await fire(document.getElementById("send"), "click");
  assert.equal(document.getElementById("raw-preview").textContent, request);
  assert.equal(document.getElementById("request-state").textContent, "Sent");
  assert.equal(document.getElementById("preview-note").hidden, true);
});

test("failed preparation keeps file edits and exposes validation errors", async () => {
  const original = openTestFiles();
  fetch = async () => ({ok: false, json: async () => ({inspector_error: {message: "CRAFT.md: invalid metadata"}})});
  await fire(document.getElementById("send"), "click");
  assert.match(document.getElementById("file-status").textContent, /invalid metadata/);
  assert.equal(document.getElementById("file-editor").hidden, false);
  assert.deepEqual(JSON.parse(document.getElementById("params").value), original);
  inspector.files.closeFiles();
});

test("uploads preserve binary bytes and replace matching bundle paths", async () => {
  openTestFiles();
  const bytes = Uint8Array.from([0, 255, 13, 10]);
  const upload = document.getElementById("upload-files");
  Object.defineProperty(upload, "value", {value: "chosen", writable: true, configurable: true});
  const event = {target: {files: [{name: "image.bin", size: bytes.length, arrayBuffer: async () => bytes.buffer}]}};
  assert.equal(upload.value, "chosen");
  await fire(upload, "change", event);
  assert.equal(document.getElementById("file-path").value, "assets/image.bin");
  assert.equal(document.getElementById("file-content").value, Buffer.from(bytes).toString("base64"));
  assert.equal(upload.value, "");
  upload.value = "chosen";
  await fire(upload, "change", event);
  assert.equal(upload.value, "");
  assert.equal(document.getElementById("file-list").children.length, 3);
  const encoding = document.getElementById("file-encoding");
  encoding.value = "text";
  fire(encoding, "change");
  assert.equal(encoding.value, "base64");
  assert.match(document.getElementById("file-status").textContent, /Cannot convert/);
  inspector.files.closeFiles();
});

test("encoding conversion preserves UTF-8 BOM, Unicode, and line endings", async () => {
  openTestFiles();
  const content = document.getElementById("file-content");
  const original = "\ufeffCafé\r\n";
  inspector.state.fileDraft.files[inspector.state.fileIndex].text = original;
  inspector.files.showFiles();
  const encoding = document.getElementById("file-encoding");
  encoding.value = "base64";
  fire(encoding, "change");
  assert.equal(content.value, Buffer.from(original).toString("base64"));
  encoding.value = "text";
  fire(encoding, "change");
  assert.equal(content.value, original.replaceAll("\r\n", "\n"));
  assert.equal(inspector.state.fileDraft.files[inspector.state.fileIndex].text, original);
  inspector.files.closeFiles();
});

test("edits made during preparation cannot be overwritten by a stale result", async () => {
  openTestFiles();
  let resolve;
  fetch = () => new Promise(done => { resolve = done; });
  const pending = fire(document.getElementById("send"), "click");
  fire(document.getElementById("add-file"), "click");
  resolve({ok: true, json: async () => []});
  await pending;
  assert.match(document.getElementById("file-status").textContent, /Files changed/);
  assert.equal(document.getElementById("file-editor").hidden, false);
  inspector.files.closeFiles();
});

test("example selection restores defaults while method changes preserve file drafts without sending", async () => {
  const original = openTestFiles();
  inspector.state.examples["crafts/update"] = original;
  fetch = () => { throw new Error("loading an example must not fetch"); };
  const menu = document.getElementById("request-examples");
  menu.value = "single";
  fire(menu, "change");
  assert.equal(document.getElementById("file-editor").hidden, false);
  assert.equal(document.getElementById("params").hidden, true);
  openTestFiles();
  const content = document.getElementById("file-content");
  content.value = "edited draft";
  fire(content, "input");
  inspector.methods.select("crafts/fetch");
  assert.equal(document.getElementById("request-json").closest("label").hidden, true);
  assert.equal(document.getElementById("file-editor").hidden, true);
  inspector.methods.select("crafts/update");
  assert.equal(document.getElementById("file-content").value, "edited draft");
});

test("method drafts retain exact JSON text, empty input, and incomplete edits independently", () => {
  fetch = () => { throw new Error("navigation must not fetch"); };
  const editor = document.getElementById("params");
  const text = '{\n  "store_uri": "csp+https://github.com/owner/custom"\n}';
  inspector.methods.select("stores/resolve");
  editor.value = text;
  fire(editor, "input");
  inspector.methods.select("crafts/search");
  editor.value = '{"query":';
  fire(editor, "input");
  inspector.methods.select("stores/resolve");
  assert.equal(editor.value, text);
  inspector.methods.select("crafts/search");
  assert.equal(editor.value, '{"query":');
  editor.value = "";
  fire(editor, "input");
  inspector.methods.select("rpc.discover"); inspector.methods.select("crafts/search"); inspector.methods.select("crafts/search");
  assert.equal(editor.value, "");
});

test("navigation keeps the selected file, edited request fields, encoding, and validation message", () => {
  openTestFiles();
  const author = document.getElementById("request-fields").children[1].children[0].children[0];
  author.value = "github.com/edited";
  fire(author, "input");
  const content = document.getElementById("file-content");
  content.value = "name: edited\n";
  fire(content, "input");
  const encoding = document.getElementById("file-encoding");
  encoding.value = "base64";
  fire(encoding, "change");
  const encoded = content.value;
  document.getElementById("file-status").textContent = "Review this draft";
  inspector.methods.select("crafts/search"); inspector.methods.select("crafts/update");
  assert.equal(document.getElementById("file-path").value, "references/settings.yml");
  assert.equal(content.value, encoded);
  assert.equal(encoding.value, "base64");
  assert.equal(document.getElementById("request-fields").children[1].children[0].children[0].value, author.value);
  assert.equal(document.getElementById("file-status").textContent, "Review this draft");
});

test("Publish and Update share the JSON preference while keeping separate drafts", async () => {
  const params = openTestFiles();
  inspector.state.examples["crafts/publish"] = params;
  const calls = [];
  fetch = async path => { calls.push(path); throw new Error("Navigation must stay local"); };
  const checkbox = document.getElementById("request-json");
  await selectJsonEditor(true);
  const editor = document.getElementById("params");
  const text = '{"by": "unfinished';
  editor.value = text;
  fire(editor, "input");
  inspector.methods.select("crafts/fetch");
  assert.equal(checkbox.closest("label").hidden, true);
  inspector.methods.select("crafts/publish");
  assert.equal(checkbox.checked, true);
  assert.deepEqual(JSON.parse(editor.value), params);
  inspector.methods.select("crafts/publish", true);
  assert.equal(checkbox.checked, true);
  await selectJsonEditor(false);
  assert.equal(document.getElementById("file-editor").hidden, false);
  inspector.methods.select("crafts/update");
  assert.equal(editor.value, text);
  assert.equal(editor.hidden, false);
  assert.equal(document.getElementById("file-editor").hidden, true);
  assert.equal(checkbox.checked, true);
  assert.match(document.getElementById("status").textContent, /Cannot edit files/);
  inspector.methods.select("crafts/publish");
  assert.equal(checkbox.checked, false);
  assert.equal(document.getElementById("file-editor").hidden, false);
  assert.deepEqual(calls, []);
});

test("reset replaces only the current draft while background example refresh preserves edits", async () => {
  const editor = document.getElementById("params");
  inspector.methods.select("stores/resolve");
  editor.value = '{"store_uri":"csp+https://github.com/owner/edited"}';
  inspector.methods.select("crafts/search");
  editor.value = '{"query":{"text":"custom"},"target":"content"}';
  fetch = async () => ({ok: true, json: async () => ({examples: {
    "crafts/search": {query: {text: "fresh default"}}, "stores/resolve": {"store_uri": "csp+https://github.com/owner/default"},
  }})});
  await inspector.methods.refreshExamples();
  assert.equal(JSON.parse(editor.value).query.text, "custom");
  const menu = document.getElementById("request-examples");
  menu.value = "single";
  fire(menu, "change");
  assert.deepEqual(JSON.parse(editor.value), {query: {text: "fresh default"}});
  inspector.methods.select("stores/resolve");
  assert.equal(JSON.parse(editor.value)["store_uri"], "csp+https://github.com/owner/edited");
  inspector.methods.select("crafts/search");
  assert.equal(JSON.parse(editor.value).query.text, "fresh default");
});

test("uploads completing after navigation stay with their original method draft", async () => {
  openTestFiles();
  let finish;
  const bytes = Uint8Array.from([0, 255]);
  const upload = fire(document.getElementById("upload-files"), "change", {target: {files: [
    {name: "image.bin", size: 2, arrayBuffer: () => new Promise(resolve => { finish = resolve; })},
  ], value: "chosen"}});
  inspector.methods.select("crafts/search");
  document.getElementById("params").value = '{"query":{"text":"keep this"}}';
  finish(bytes.buffer);
  await upload;
  assert.equal(JSON.parse(document.getElementById("params").value).query.text, "keep this");
  assert.equal(document.getElementById("file-editor").hidden, true);
  inspector.methods.select("crafts/update");
  assert.equal(document.getElementById("file-path").value, "assets/image.bin");
  assert.equal(document.getElementById("file-content").value, "AP8=");
});

test("reset discards a pending upload instead of modifying the replacement draft", async () => {
  const original = openTestFiles();
  let finish;
  const upload = fire(document.getElementById("upload-files"), "change", {target: {files: [
    {name: "discard.bin", size: 1, arrayBuffer: () => new Promise(resolve => { finish = resolve; })},
  ], value: "chosen"}});
  inspector.state.examples["crafts/update"] = original;
  fetch = () => { throw new Error("loading an example must not fetch"); };
  const menu = document.getElementById("request-examples");
  menu.value = "single";
  fire(menu, "change");
  finish(Uint8Array.from([255]).buffer);
  await upload;
  assert.ok(!Array.from(document.getElementById("file-list").children).some(node => node.textContent === "assets/discard.bin"));
});

test("an upload error after navigation is restored with its original draft", async () => {
  openTestFiles();
  let reject;
  const upload = fire(document.getElementById("upload-files"), "change", {target: {files: [
    {name: "image.bin", size: 1, arrayBuffer: () => new Promise((_resolve, fail) => { reject = fail; })},
  ], value: "chosen"}});
  inspector.methods.select("crafts/search");
  reject(new Error("Could not read this file"));
  await upload;
  assert.equal(document.getElementById("file-status").textContent, "");
  inspector.methods.select("crafts/update");
  assert.equal(document.getElementById("file-status").textContent, "Could not read this file");
});

test("malformed file encodings cannot enter the file editor", () => {
  for (const entry of [{path: "references/x", text: "valid", base64: 123},
    {path: "references/x", text: "valid", executable: "true"}, {path: "references/x", base64: false}]) {
    inspector.methods.select("crafts/publish");
    document.getElementById("params").value = JSON.stringify({revision: {document: "example", assets: {"references/x": entry}}});
    inspector.files.openFiles();
    assert.equal(document.getElementById("file-editor").hidden, true);
    assert.match(document.getElementById("status").textContent, /Cannot edit files/);
  }
});

test("publish and update default to file editing while JSON remains editable", async () => {
  const params = openTestFiles();
  inspector.state.examples["crafts/publish"] = params;
  inspector.methods.select("crafts/publish");
  assert.equal(document.getElementById("file-editor").hidden, false);
  assert.equal(document.getElementById("params").hidden, true);
  assert.equal(document.getElementById("request-json").checked, false);
  const author = [...document.querySelectorAll("#request-fields label")].find(label => label.textContent === "By").querySelector("input");
  author.value = "github.com/new-author";
  fire(author, "input");
  await selectJsonEditor(true);
  assert.equal(document.getElementById("params").hidden, false);
  assert.equal(JSON.parse(document.getElementById("params").value).by, "github.com/new-author");
  assert.ok(!Object.hasOwn(JSON.parse(document.getElementById("params").value).revision.assets, "craft_manifest.json"));
  await selectJsonEditor(false);
  assert.equal(document.getElementById("file-editor").hidden, false);
  inspector.files.closeFiles();
});

function publishForm() {
  inspector.state.examples["crafts/publish"] = structuredClone(examples["crafts/publish"]);
  inspector.methods.select("crafts/publish");
  const input = name => [...document.querySelectorAll("#request-fields label")]
    .find(label => label.textContent === name).querySelector("input");
  const generate = () => document.querySelector('[aria-label="Generate another Craft ID"]');
  return {input, generate};
}

test("publish identity controls compose the visible API URI and preserve edits across navigation", async () => {
  const {input, generate} = publishForm();
  const original = structuredClone(inspector.state.fileDraft.files);
  const id = input("Craft ID").value;
  const generated = "craft_30c8df95ex9xqs8cb9pxsdmx4p";
  fetch = async (path, options) => {
    assert.equal(path, "/api/craft_id");
    const body = JSON.parse(options.body);
    const identity = body["craft_id"] || generated;
    return {ok: true, json: async () => ({"craft_id": identity,
      metadata: {text: body.metadata.text.replace(/^id: .*$/m, `id: "${identity}"`)}})};
  };
  assert.equal(generate().textContent, "");
  assert.equal(generate().querySelectorAll("svg").length, 1);
  fire(document.getElementById("file-list").children[0], "click");
  input("Store URI").value = "csp+https://github.com/alice/store";
  fire(input("Store URI"), "input");
  assert.equal(input("Craft URI").value, `csp+https://github.com/alice/store#${id}`);
  await fire(generate(), "click");
  assert.equal(input("Craft ID").value, generated);
  assert.equal(input("Store URI").value, "csp+https://github.com/alice/store");
  assert.match(document.getElementById("file-content").value, new RegExp(`id: "${generated}"`));
  assert.deepEqual(inspector.state.fileDraft.files.slice(1), original.slice(1));
  input("Craft ID").value = id;
  fire(input("Craft ID"), "input");
  await fire(input("Craft ID"), "change");
  assert.deepEqual(inspector.state.fileDraft.files, original);
  assert.equal(inspector.state.fileDraft.params["craft_uri"], `csp+https://github.com/alice/store#${id}`);
  assert.equal(JSON.parse(document.getElementById("raw-preview").textContent).params["craft_uri"], `csp+https://github.com/alice/store#${id}`);
  input("Craft URI").value = `csp+demo://team/library#${generated}`;
  fire(input("Craft URI"), "input");
  await fire(input("Craft URI"), "change");
  assert.equal(input("Store URI").value, "csp+demo://team/library");
  assert.equal(input("Craft ID").value, generated);
  inspector.methods.select("crafts/fetch");
  inspector.methods.select("crafts/publish");
  assert.equal(input("Craft URI").value, `csp+demo://team/library#${generated}`);
  assert.match(document.getElementById("file-content").value, new RegExp(`id: "${generated}"`));
  assert.deepEqual(inspector.state.fileDraft.files.slice(1), original.slice(1));
});

test("late Craft IDs cannot overwrite edits, a reset draft, or another method", async () => {
  for (const change of ["edit", "metadata", "upload", "reset", "navigate"]) {
    inspector.methods.select("crafts/fetch");
    inspector.state.drafts.delete("crafts/publish");
    const {input, generate} = publishForm();
    let finish;
    fetch = () => new Promise(resolve => { finish = resolve; });
    const pending = fire(generate(), "click");
    assert.equal(generate().disabled, true);
    if (change === "edit") {
      input("Craft ID").value = "typed-id";
      fire(input("Craft ID"), "input");
    } else if (change === "metadata") inspector.state.fileDraft.files[0].text += "\n# User edit\n";
    else if (change === "upload") inspector.state.fileDraft.files[0] = {...inspector.state.fileDraft.files[0]};
    else inspector.methods.select(change === "reset" ? "crafts/publish" : "crafts/update", true);
    const snapshot = inspector.preview.requestDraft();
    finish({ok: true, json: async () => ({"craft_id": "late-id"})});
    await pending;
    assert.equal(inspector.preview.requestDraft(), snapshot);
  }
});

test("switching editors waits for the latest identity and keeps an upload started during the wait", async () => {
  const {input, generate} = publishForm();
  const id = "craft_30c8df95ex9xqs8cb9pxsdmx4p";
  const pendingIdentities = [];
  let finishUpload;
  fetch = (path, options) => {
    assert.equal(path, "/api/craft_id");
    const {metadata} = JSON.parse(options.body);
    return new Promise(resolve => { pendingIdentities.push(() => resolve({
      ok: true, json: async () => ({"craft_id": id, metadata}),
    })); });
  };
  const firstIdentity = fire(input("Craft ID"), "change");
  const switching = selectJsonEditor(true);
  const latestIdentity = fire(generate(), "click");
  pendingIdentities[0]();
  await firstIdentity;
  assert.equal(document.getElementById("file-editor").hidden, false);
  const upload = fire(document.getElementById("upload-files"), "change", {target: {files: [
    {name: "image.bin", size: 1, arrayBuffer: () => new Promise(resolve => { finishUpload = resolve; })},
  ], value: "chosen"}});
  pendingIdentities[1]();
  await Promise.all([latestIdentity, switching]);
  assert.equal(document.getElementById("request-json").checked, false);
  assert.equal(document.getElementById("file-editor").hidden, false);
  finishUpload(Uint8Array.from([255]).buffer);
  await upload;
  await selectJsonEditor(true);
  const params = JSON.parse(document.getElementById("params").value);
  assert.equal(params.craft_uri.split("#")[1], id);
  assert.equal(params.revision.assets["assets/image.bin"].base64, "/w==");
});

test("file preparation waits for identity synchronization and sends the selected metadata", async () => {
  const {input, generate} = publishForm();
  const identity = "craft_30c8df95ex9xqs8cb9pxsdmx4p";
  let finish;
  fetch = (path, options) => {
    const body = JSON.parse(options.body);
    if (path === "/api/craft_id") return new Promise(resolve => { finish = () => resolve({ok: true,
      json: async () => ({"craft_id": identity, metadata: {text: body.metadata.text.replace(/^id: .*$/m, `id: ${identity}`)}})}); });
    assert.equal(path, "/api/prepare");
    assert.equal(body["craft_id"], identity);
    assert.match(body.files.find(file => file.path === "CRAFT.md").text, new RegExp(`id: ${identity}`));
    return Promise.resolve({ok: true, json: async () => publicationParams({}, body.files, "CRAFT.md")});
  };
  const pending = fire(generate(), "click");
  const preparing = inspector.files.prepareFiles();
  finish();
  await pending;
  assert.ok(await preparing);
  assert.equal(input("Craft ID").value, identity);
  const params = JSON.parse(document.getElementById("params").value);
  assert.equal(params["craft_uri"], `${input("Store URI").value}#${identity}`);
  assert.deepEqual(Object.keys(params).sort(), ["craft_uri", "revision"]);
});

test("regeneration after a manual ID edit supersedes the pending metadata update", async () => {
  const {input, generate} = publishForm();
  const pending = [];
  fetch = (_path, options) => new Promise(resolve => pending.push({resolve, body: JSON.parse(options.body)}));
  input("Craft ID").value = "craft_30c8df95ex9xqs8cb9pxsdmx4p";
  fire(input("Craft ID"), "input");
  const manual = fire(input("Craft ID"), "change");
  assert.equal(generate().disabled, false);
  const random = fire(generate(), "click");
  const generated = "craft_4z3gq4mysx9j79mr9dby5grfgq";
  const finish = (index, identity) => pending[index].resolve({ok: true, json: async () => ({"craft_id": identity,
    metadata: {text: pending[index].body.metadata.text.replace(/^id: .*$/m, `id: ${identity}`)}})});
  finish(0, pending[0].body["craft_id"]);
  await manual;
  assert.equal(generate().disabled, true);
  finish(1, generated);
  await random;
  assert.equal(input("Craft ID").value, generated);
  assert.match(inspector.state.fileDraft.files[0].text, new RegExp(`id: ${generated}`));
});

test("failed ID generation and invalid publication preparation preserve the draft without sending", async () => {
  const {input, generate} = publishForm();
  const snapshot = inspector.preview.requestDraft();
  fetch = async () => { throw new Error("ID generation failed"); };
  await fire(generate(), "click");
  assert.equal(inspector.preview.requestDraft(), snapshot);
  assert.equal(generate().disabled, false);
  assert.match(document.getElementById("file-status").textContent, /ID generation failed/);
  input("Craft ID").value = "invalid";
  fire(input("Craft ID"), "input");
  const edited = inspector.preview.requestDraft();
  fetch = async (path, options) => {
    assert.equal(path, "/api/prepare");
    assert.equal(JSON.parse(options.body)["craft_id"], "invalid");
    return {ok: false, json: async () => ({inspector_error: {message: "invalid Craft ID"}})};
  };
  await fire(document.getElementById("send"), "click");
  assert.equal(inspector.preview.requestDraft(), edited);
  assert.match(document.getElementById("file-status").textContent, /invalid Craft ID/);
});

test("a late background example refresh cannot replace newer examples", async () => {
  const pending = [];
  fetch = () => new Promise(resolve => pending.push(resolve));
  const first = inspector.methods.refreshExamples();
  const last = inspector.methods.refreshExamples();
  pending[1]({ok: true, json: async () => ({examples: {"rpc.discover": {latest: true}}})});
  await last;
  pending[0]({ok: true, json: async () => ({examples: {"rpc.discover": {old: true}}})});
  await first;
  assert.deepEqual(inspector.state.examples["rpc.discover"], {latest: true});
});

test("a failed background example refresh keeps the current examples", async () => {
  const examples = inspector.state.examples;
  fetch = async () => ({ok: false, json: async () => ({inspector_error: {message: "Backend unavailable"}})});
  await inspector.methods.refreshExamples();
  assert.equal(inspector.state.examples, examples);
});

test("method navigation uses loaded examples without a network request", async () => {
  let calls = 0;
  fetch = async () => {
    calls++;
    return reply({methods: ["rpc.discover", "crafts/fetch"], read_methods: ["rpc.discover", "crafts/fetch"],
      examples: {"rpc.discover": {}, "crafts/fetch": {"craft_uri": "csp+https://github.com/owner/store#live"}}});
  };
  await inspector.methods.loadMethods();
  fetch = async () => { calls++; throw new Error("navigation must be local"); };
  fire(document.getElementById("methods").lastElementChild, "click");
  assert.equal(calls, 1);
  assert.deepEqual(JSON.parse(document.getElementById("params").value), {"craft_uri": "csp+https://github.com/owner/store#live"});
  assert.equal(document.getElementById("status").textContent, "Ready");
});

test("example menu loads independent read calls without sending and preserves other method drafts", async () => {
  const defaults = {"crafts/fetch": {"craft_uri": "csp+demo://example/store#craft_4z3gq4mysx9j79mr9dby5grfgq"},
    "stores/resolve": {"store_uri": "csp+demo://example/store"}};
  fetch = async () => reply({methods: Object.keys(defaults), read_methods: Object.keys(defaults), examples: defaults});
  await inspector.methods.loadMethods();
  fetch = () => { throw new Error("choosing an example must not fetch or send"); };
  inspector.methods.select("stores/resolve");
  document.getElementById("params").value = '{"store_uri":"csp+demo://example/edited"}';
  inspector.methods.select("crafts/fetch");
  const menu = document.getElementById("request-examples");
  assert.deepEqual(Array.from(menu.children).map(option => option.value), ["", "single", "batch"]);
  assert.deepEqual(Array.from(menu.children).map(option => option.textContent), ["Examples…", "Single request", "Batch request"]);
  assert.equal(menu.value, "");
  menu.value = "batch";
  fire(menu, "change");
  const batch = JSON.parse(document.getElementById("params").value);
  assert.deepEqual(batch, [defaults["crafts/fetch"], defaults["crafts/fetch"]]);
  assert.equal(defaults["crafts/fetch"]["craft_uri"], "csp+demo://example/store#craft_4z3gq4mysx9j79mr9dby5grfgq");
  assert.equal(document.getElementById("status").textContent, "Example loaded");
  assert.equal(menu.value, "batch");
  assert.equal(menu.selectedOptions[0].textContent, "Batch request");
  fire(document.getElementById("params"), "input");
  assert.equal(menu.value, "");
  inspector.methods.select("stores/resolve"); inspector.methods.select("crafts/fetch");
  assert.equal(menu.value, "");
  assert.deepEqual(JSON.parse(document.getElementById("params").value), batch);
  menu.value = "single";
  fire(menu, "change");
  assert.deepEqual(JSON.parse(document.getElementById("params").value), defaults["crafts/fetch"]);
  document.getElementById("params").value = "{}";
  menu.value = "single";
  fire(menu, "change");
  assert.deepEqual(JSON.parse(document.getElementById("params").value), defaults["crafts/fetch"]);
  inspector.methods.select("stores/resolve");
  assert.equal(JSON.parse(document.getElementById("params").value)["store_uri"], "csp+demo://example/edited");
});

test("write and unknown methods offer only single examples and cannot load a batch", async () => {
  const defaults = {"crafts/publish": {by: "github.com/alice"}, "extensions/run": {target: "example"}};
  fetch = async () => reply({methods: Object.keys(defaults), read_methods: [], examples: defaults});
  await inspector.methods.loadMethods();
  fetch = () => { throw new Error("choosing an example must not send"); };
  const menu = document.getElementById("request-examples");
  for (const method of Object.keys(defaults)) {
    inspector.methods.select(method);
    assert.deepEqual(Array.from(menu.children).map(option => option.value), ["", "single"]);
    const previous = document.getElementById("params").value;
    menu.value = "batch";
    fire(menu, "change");
    assert.equal(document.getElementById("params").value, previous);
  }
});

test("named examples load only the selected method and open publication files without sending", async () => {
  const method = "crafts/publish";
  const defaults = {"stores/resolve": {store_uri: "csp+demo://example/store"}, [method]: examples[method]};
  const draft = {
    ...defaults[method],
    revision: {...defaults[method].revision, document: defaults[method].revision.document + "\nNamed publication notes.\n"},
  };
  fetch = async () => reply({
    methods: Object.keys(defaults), read_methods: ["stores/resolve"], examples: defaults,
    named_examples: {
      "stores/resolve": {batch: {store_uri: "csp+demo://example/team"}},
      [method]: {"Draft a publication": draft},
    },
  });
  await inspector.methods.loadMethods();
  fetch = () => { throw new Error("choosing a named example must not fetch or send"); };
  const menu = document.getElementById("request-examples");
  assert.deepEqual(Array.from(menu.options).map(option => option.value), ["", "single", "batch", "named:batch"]);
  menu.value = "named:batch";
  await fire(menu, "change");
  assert.deepEqual(JSON.parse(document.getElementById("params").value), {store_uri: "csp+demo://example/team"});
  assert.equal(menu.value, "named:batch");

  inspector.methods.select(method);
  assert.deepEqual(Array.from(menu.options).map(option => option.value), ["", "single", "named:Draft a publication"]);
  menu.value = "named:Draft a publication";
  await fire(menu, "change");
  assert.equal(inspector.state.fileDraft.files[0].text, draft.revision.document);
  assert.equal(inspector.state.fileDraft.params.craft_uri, draft.craft_uri);

  inspector.methods.select("stores/resolve");
  assert.deepEqual(JSON.parse(document.getElementById("params").value), {store_uri: "csp+demo://example/team"});
});

test("batch file examples preserve the revision pin and read revision metadata", async () => {
  const params = {"craft_uri": "csp+demo://example/store#craft_4z3gq4mysx9j79mr9dby5grfgq@sha256:" + "a".repeat(64), path: "CRAFT.md"};
  fetch = async () => reply({methods: ["crafts/assets/fetch"], read_methods: ["crafts/assets/fetch"], examples: {"crafts/assets/fetch": params}});
  await inspector.methods.loadMethods();
  const menu = document.getElementById("request-examples");
  menu.value = "batch";
  fire(menu, "change");
  const batch = JSON.parse(document.getElementById("params").value);
  assert.deepEqual(batch, [params, {...params, path: "CRAFT.md"}]);
});

async function loadSearchOptions() {
  let calls = 0;
  const search = contract.methods.find(method => method.name === "crafts/search");
  fetch = async () => {
    calls += 1;
    return reply({ methods: [search.name], read_methods: [search.name],
      examples: { [search.name]: { "store_uris": ["csp+demo://example/store"], query: { text: "retry" } } },
      parameters: { [search.name]: search.params }, schemas: contract.components.schemas });
  };
  await inspector.methods.loadMethods();
  return () => calls;
}

test("bundled shared scalar aliases retain request field types", () => {
  inspector.state.schemas = contract.components.schemas;
  for (const name of ["CraftUri", "PinnedCraftUri", "StoreUri", "UserUri"]) {
    assert.ok(contract.components.schemas[name].$ref.startsWith("#/components/schemas/"), name);
    assert.equal(inspector.editor.resolveSchema({$ref: `#/components/schemas/${name}`}).type, "string", name);
  }
});

test("inline field choices use schemas and omit fields already present", async () => {
  const calls = await loadSearchOptions();
  document.getElementById("params").value = JSON.stringify({ query: { text: "Retry-After" }, filters: { tag: "python" }, limit: 25 });
  const adding = inspector.editor.searchOptions([], true);
  const names = adding.map(option => option.path.join("."));
  assert.ok(names.includes("target"));
  assert.ok(names.every(name => !name.includes(".")));
  assert.ok(!names.includes("filters.tag") && !names.includes("limit") && !names.includes("query.text"));
  assert.equal(new Set(names).size, names.length);
  const values = inspector.editor.searchOptions(["target"], false);
  assert.deepEqual(Array.from(values, option => option.value), ["metadata", "all", "content"]);
  assert.equal(calls(), 1);
});

test("inline additions create objects at their own level and require text before optional query settings", async () => {
  const calls = await loadSearchOptions();
  const editor = document.getElementById("params");
  editor.value = JSON.stringify({ limit: 25 });
  const options = inspector.editor.searchOptions([], true);
  assert.ok(!options.some(option => option.path.join(".") === "query.case_sensitive"));
  const query = options.find(option => option.path.join(".") === "query");
  inspector.editor.applySearchOption(query);
  assert.deepEqual(JSON.parse(editor.value), { limit: 25, query: {} });
  const children = inspector.editor.searchOptions(["query"], true);
  assert.deepEqual(Array.from(children, option => option.path.join(".")), ["query.text"]);
  const text = children[0];
  inspector.editor.applySearchOption(text);
  assert.deepEqual(JSON.parse(editor.value), { limit: 25, query: { text: "<text>" } });
  assert.ok(inspector.editor.searchOptions(["query"], true).some(option => option.path.join(".") === "query.case_sensitive"));
  assert.equal(calls(), 1);
});

for (const [method, selector, params] of [
  ["crafts/deprecate", "craft_uri", examples["crafts/deprecate"]],
  ["stores/update", "store_uri", examples["stores/update"]],
]) {
  test(`write confirmation displays the stdio identity for ${method}`, async () => {
    const calls = [];
    fetch = async (path, options) => {
      if (path === "/api/methods") {
        return reply({methods: ["auth/whoami", method], read_methods: ["auth/whoami"],
          examples: {[method]: params}, parameters: {}, schemas: {}});
      }
      calls.push([path, JSON.parse(options.body)]);
      return {ok: true, json: async () => ({user_uri: "github.com/alice"})};
    };
    await inspector.methods.loadMethods();
    inspector.methods.select(method);
    let confirmation = "";
    window.confirm = message => { confirmation = message; return false; };
    await fire(document.getElementById("send"), "click");
    assert.deepEqual(calls, [["/api/identity", {[selector]: params[selector]}]]);
    assert.equal(document.getElementById("stdio-user").textContent, "Stdio user github.com/alice");
    assert.match(confirmation, /Stdio user github\.com\/alice/);
  });
}

test("a write edited during the stdio identity lookup needs a fresh confirmation", async () => {
  const params = examples["crafts/deprecate"];
  fetch = async path => {
    if (path === "/api/methods") {
      return reply({methods: ["auth/whoami", "crafts/deprecate"], read_methods: ["auth/whoami"],
        examples: {"crafts/deprecate": params}, parameters: {}, schemas: {}});
    }
    assert.equal(path, "/api/identity");
    document.getElementById("params").value = JSON.stringify({...params, reason: "Edited"});
    return {ok: true, json: async () => ({user_uri: "github.com/alice"})};
  };
  await inspector.methods.loadMethods();
  inspector.methods.select("crafts/deprecate");
  window.confirm = () => assert.fail("the edited request must be reviewed first");
  await fire(document.getElementById("send"), "click");
  assert.equal(document.getElementById("status").textContent, "Request changed. Review it and send again.");
});
