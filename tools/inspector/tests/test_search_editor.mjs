import {createTestInspector} from "./support/application.mjs";
import assert from "node:assert/strict";
import {after, test} from "node:test";

import {contract} from "./support/fixtures.mjs";
const search = contract.methods.find(method => method.name === "crafts/search");
const assetFetch = contract.methods.find(method => method.name === "crafts/assets/fetch") ?? {
  name: "crafts/assets/fetch", params: [
    {name: "craft_uri", required: true, schema: {type: "string"}},
    {name: "path", required: true, schema: {type: "string"}},
    {name: "accept", schema: {type: "array", minItems: 1, uniqueItems: true,
      items: {$ref: "#/components/schemas/TestAssetForm"}, default: ["text", "base64"]}},
  ],
};
let requests = 0;
const fetch = async () => {
  requests++;
  return {ok: true, json: async () => ({methods: [search.name, "crafts/fetch", assetFetch.name], read_methods: [search.name, "crafts/fetch", assetFetch.name],
    examples: {[search.name]: {"store_uris": ["csp+demo://example/store"], query: {text: "retry"}},
      "crafts/fetch": {"craft_uri": "csp+demo://example/store#craft_4z3gq4mysx9j79mr9dby5grfgq"}},
    parameters: Object.fromEntries([...contract.methods, assetFetch].map(method => [method.name, method.params])),
    schemas: {...contract.components.schemas, TestAssetForm: {type: "string", enum: ["text", "base64", "url"]}}})};
};
const {dom, inspector} = createTestInspector((...args) => window.fetch(...args), {visual: true});
const {window} = dom;
const {document} = window;
window.fetch = fetch;
const {EditorView} = await import("@codemirror/view");
const {isolateHistory, undo} = await import("@codemirror/commands");
await import("../src/csp_inspector/yaml-editor.js");
await inspector.methods.loadMethods();
const source = document.getElementById("params");
const editor = () => EditorView.findFromDOM(document.querySelector("#search-editor .cm-editor"));
const control = label => document.querySelector(`button[aria-label="${label}"]`);
const menu = () => document.querySelector('#request-lookups:not([hidden])');
const choice = label => [...menu().querySelectorAll("#lookup-values button")].find(button => button.querySelector("code")?.textContent === label);
function show(value, method = "crafts/search") {
  inspector.methods.select(method);
  source.value = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  source.dispatchEvent(new Event("input", {bubbles: true}));
  return editor();
}
after(() => { editor()?.destroy(); dom.window.close(); });

test("Cmd+Enter sends from the JSON editor without inserting a blank line", () => {
  const view = show({query: {text: "retry"}});
  const draft = source.value;
  const send = document.getElementById("send");
  const click = send.click;
  let sends = 0;
  send.click = () => { sends++; };
  try {
    view.focus();
    for (const disabled of [false, true]) {
      send.disabled = disabled;
      const event = new window.KeyboardEvent("keydown", {key: "Enter", code: "Enter", metaKey: true, bubbles: true, cancelable: true});
      view.contentDOM.dispatchEvent(event);
      assert.equal(event.defaultPrevented, true);
      assert.equal(view.state.sliceDoc(), draft);
      assert.equal(source.value, draft);
    }
    assert.equal(sends, 1);
  } finally {
    send.click = click;
    send.disabled = false;
  }
});

test("search request has inline add/edit controls and remains editable JSON", () => {
  show({query: {text: "retry"}, target: "all"});
  assert.equal(source.hidden, true);
  assert.ok(control("Add request field"));
  assert.ok(control("Add query field"));
  assert.ok(control("Edit query.text"));
  assert.ok(control("Edit target"));
  assert.ok(document.querySelector('#search-editor [aria-label="JSON request parameters"]'));
  assert.ok(document.querySelector("#search-editor .cm-line span"));
  assert.equal(document.getElementById("search-options"), null);
});

test("add controls occupy display-only rows with field indentation and leave JSON unchanged", () => {
  const text = JSON.stringify({query: {text: "retry"}, target: "all"}, null, 4);
  const view = show(text);
  for (const [label, indent] of [["Add request field", "    "], ["Add query field", "        "]]) {
    const row = control(label).closest(".cm-search-add-row");
    assert.ok(row);
    assert.equal(row.querySelector("span").textContent, indent);
    assert.ok(!row.closest(".cm-line"));
    assert.ok(row.nextElementSibling.textContent.trim().startsWith("}"));
  }
  assert.equal(view.state.sliceDoc(), text);
  assert.equal(source.value, text);
  assert.equal(view.state.doc.lines, text.split("\n").length);
  for (const compact of ['{"query":{"text":"retry"}}', '{"query":{}}', '{}']) {
    show(compact);
    assert.ok(control("Add request field").closest(".cm-search-add-row"));
    assert.equal(source.value, compact);
    assert.equal(editor().state.doc.lines, 1);
  }
});

test("adding a field from its inline menu preserves the request and sends nothing", () => {
  const value = {query: {text: "retry"}, filters: {tag: "python"}, limit: 25};
  show(value);
  control("Add request field").click();
  assert.ok(choice("target"));
  assert.equal(choice("filters.tag"), undefined);
  assert.equal(choice("limit"), undefined);
  assert.equal(document.getElementById("lookup-query").hidden, false);
  choice("target").click();
  const result = JSON.parse(source.value);
  assert.deepEqual({...result, target: undefined}, {...value, target: undefined});
  assert.equal(result.target, "metadata");
  assert.ok(!menu());
  assert.equal(requests, 1);
});

test("pencil shows every enum value including the current one and updates only that field", () => {
  show({query: {text: "retry"}, target: "all", limit: 25});
  editor().dispatch({annotations: isolateHistory.of("full")});
  control("Edit target").click();
  assert.deepEqual([...menu().querySelectorAll("code")].map(node => node.textContent), ['"all"', '"metadata"', '"content"']);
  assert.equal(document.getElementById("lookup-query").hidden, false);
  choice('"content"').click();
  assert.deepEqual(JSON.parse(source.value), {query: {text: "retry"}, target: "content", limit: 25});
  assert.equal(editor().state.sliceDoc(editor().state.selection.main.from, editor().state.selection.main.to), "content");
  assert.equal(undo(editor()), true);
  assert.equal(JSON.parse(source.value).target, "all");
  assert.equal(requests, 1);
});

test("adding Accept writes its default and editing applies staged choices, including an empty array", () => {
  const value = {craft_uri: "example", path: "references/asset.txt"};
  const defaultAccept = { ...value, accept: ["text", "base64"] };
  const checks = () => [...menu().querySelectorAll('input[type="checkbox"]')];
  const action = label => [...menu().querySelectorAll("#lookup-actions button")].find(button => button.textContent === label);
  show(value, assetFetch.name);
  control("Add request field").click();
  choice("accept").click();
  assert.deepEqual(JSON.parse(source.value), defaultAccept);
  assert.equal(menu(), null);

  control("Edit accept").click();
  assert.deepEqual(checks().map(input => input.parentElement.textContent), ['"text"', '"base64"', '"url"']);
  assert.deepEqual(checks().map(input => input.checked), [true, true, false]);
  checks()[2].click();
  assert.deepEqual(JSON.parse(source.value), defaultAccept);
  document.getElementById("lookup-close").click();
  assert.deepEqual(JSON.parse(source.value), defaultAccept);

  control("Edit accept").click();
  checks()[0].click();
  checks()[1].click();
  assert.deepEqual(JSON.parse(source.value), defaultAccept);
  assert.ok(!action("Apply").disabled);
  action("Apply").click();
  assert.deepEqual(JSON.parse(source.value), {...value, accept: []});
  assert.equal(menu(), null);

  control("Edit accept").click();
  assert.ok(checks().every(input => !input.checked));
  action("Use default").click();
  assert.deepEqual(JSON.parse(source.value), defaultAccept);
  assert.equal(menu(), null);
  assert.equal(requests, 1);
});

test("Accept applies only to the selected batch request and discards choices on draft edits", () => {
  const value = {craft_uri: "example", path: "references/asset.txt"};
  const apply = () => [...menu().querySelectorAll("#lookup-actions button")].find(button => button.textContent === "Apply");
  const batch = [{...value, accept: ["base64"]}, {...value, accept: ["url", "text", "url"]}];
  show(batch, assetFetch.name);
  control("Edit request 2.accept").click();
  menu().querySelectorAll('input[type="checkbox"]')[1].click();
  assert.deepEqual(JSON.parse(source.value), batch);
  apply().click();
  assert.deepEqual(JSON.parse(source.value), [batch[0], {...value, accept: ["url", "text", "base64"]}]);

  control("Edit request 2.accept").click();
  menu().querySelectorAll('input[type="checkbox"]')[1].click();
  editor().dispatch({changes: {from: 0, insert: " "}});
  assert.equal(menu(), null);
  assert.deepEqual(JSON.parse(source.value), [batch[0], {...value, accept: ["url", "text", "base64"]}]);
  assert.equal(requests, 1);
});

test("nested plus only offers its object's missing fields and boolean pencils offer both values", () => {
  show({query: {text: "retry"}});
  control("Add query field").click();
  assert.equal(choice("target"), undefined);
  choice("case_sensitive").click();
  control("Edit query.case_sensitive").click();
  assert.ok(choice("true"));
  assert.ok(choice("false"));
  choice("true").click();
  assert.deepEqual(JSON.parse(source.value), {query: {text: "retry", "case_sensitive": true}});
});

test("query matching defaults to keywords and preserves phrase selections", () => {
  show({query: {text: "retry timeout"}});
  control("Add query field").click();
  choice("match").click();
  assert.deepEqual(JSON.parse(source.value), {query: {text: "retry timeout", match: "keywords"}});
  control("Edit query.match").click();
  assert.deepEqual([...menu().querySelectorAll("code")].map(node => node.textContent), ['"keywords"', '"phrase"']);
  choice('"phrase"').click();
  assert.deepEqual(JSON.parse(source.value), {query: {text: "retry timeout", match: "phrase"}});
  assert.equal(requests, 1);
});

test("root plus offers direct fields and missing objects get their own nested plus", () => {
  const value = {query: {text: "test", "case_sensitive": false}};
  show(value);
  control("Add request field").click();
  const fields = [...menu().querySelectorAll("code")].map(node => node.textContent);
  assert.ok(fields.every(field => !field.includes(".")));
  assert.ok(fields.includes("filters"));
  assert.ok(!fields.includes("max-age-seconds"));
  assert.equal(choice("query"), undefined);
  assert.equal(choice("query.match"), undefined);
  choice("filters").click();
  assert.deepEqual(JSON.parse(source.value), {...value, filters: {}});
  control("Add filters field").click();
  assert.deepEqual([...menu().querySelectorAll("code")].map(node => node.textContent).sort(), ["author", "id", "kind", "tag"]);
  assert.match(menu().textContent, /Match a complete Craft ID exactly/);
  choice("id").click();
  assert.deepEqual(JSON.parse(source.value), {...value, filters: {id: "<id>"}});
  control("Add filters field").click();
  choice("tag").click();
  assert.deepEqual(JSON.parse(source.value), {...value, filters: {id: "<id>", tag: "<tag>"}});
  control("Add query field").click();
  assert.deepEqual([...menu().querySelectorAll("code")].map(node => node.textContent), ["match"]);
  show({...value, "store_uris": ["csp+demo://example/store"], filters: {}, target: "all", limit: 25});
  assert.equal(control("Add request field"), null);
  control("Add query field").click();
  assert.deepEqual([...menu().querySelectorAll("code")].map(node => node.textContent), ["match"]);
  assert.equal(requests, 1);
});

test("free text pencils select the exact JSON value and direct edits support undo", () => {
  const view = show({query: {text: 'retry "quoted"'}, extension: {text: "other"}});
  control("Edit query.text").click();
  assert.ok(!menu());
  const selection = view.state.selection.main;
  assert.equal(view.state.sliceDoc(selection.from, selection.to), 'retry \\"quoted\\"');
  view.dispatch({changes: {from: selection.from, to: selection.to, insert: "café"}});
  assert.equal(JSON.parse(source.value).query.text, "café");
  assert.ok(control("Edit query.text"));
  assert.equal(undo(view), true);
  assert.equal(JSON.parse(source.value).query.text, 'retry "quoted"');
});

test("menus support keyboard navigation, Escape, and outside dismissal", () => {
  show({target: "all"});
  control("Edit target").click();
  assert.ok(document.activeElement === choice('"all"'));
  document.activeElement.dispatchEvent(new window.KeyboardEvent("keydown", {key: "ArrowDown", bubbles: true, cancelable: true}));
  assert.ok(document.activeElement === choice('"metadata"'));
  document.activeElement.dispatchEvent(new window.KeyboardEvent("keydown", {key: "Escape", bubbles: true, cancelable: true}));
  assert.ok(!menu());
  control("Edit target").click();
  document.getElementById("response").dispatchEvent(new Event("pointerdown", {bubbles: true}));
  assert.ok(!menu());
});

test("lookup, add, and preset choices share one panel with close, search, and focus restoration", () => {
  show({"craft_uri": "csp+demo://example/store#craft_4z3gq4mysx9j79mr9dby5grfgq", target: "all"});
  const lookup = control("Fetch Craft URIs");
  lookup.click();
  const panel = menu();
  const add = control("Add request field");
  add.click();
  assert.equal(menu(), panel);
  assert.equal(panel.parentElement, document.body);
  assert.equal(lookup.getAttribute("aria-expanded"), "false");
  assert.equal(add.getAttribute("aria-expanded"), "true");
  assert.equal(document.getElementById("lookup-title").textContent, "Add field");
  assert.equal(document.getElementById("lookup-store").hidden, true);
  assert.equal(document.getElementById("lookup-actions").children.length, 0);
  assert.equal(document.getElementById("lookup-query").hidden, false);
  assert.equal(document.querySelector(".cm-search-menu"), null);
  add.click();
  assert.equal(menu(), null);
  assert.equal(document.activeElement, add);
  const edit = control("Edit target");
  edit.click();
  assert.equal(menu(), panel);
  assert.equal(choice('"all"').getAttribute("aria-current"), "true");
  document.getElementById("lookup-close").click();
  assert.equal(menu(), null);
  assert.equal(document.activeElement, edit);
  assert.equal(requests, 1);
});

test("field search highlights labels and help without losing choices or changing the draft", () => {
  const view = show({query: {text: "retry"}});
  const draft = source.value;
  control("Add query field").click();
  const input = document.getElementById("lookup-query");
  input.value = "phrase";
  input.dispatchEvent(new Event("input"));
  assert.ok(choice("match").querySelector("small mark"));
  assert.equal(menu().querySelectorAll("#lookup-values button").length, 2);
  input.value = "MATCH";
  input.dispatchEvent(new Event("input"));
  assert.equal(choice("match").querySelector("code mark").textContent, "match");
  assert.ok(choice("match").querySelector("small").textContent.includes("Phrase"));
  assert.equal(source.value, draft);
  const stale = choice("match");
  view.dispatch({changes: {from: 0, to: view.state.doc.length, insert: '{"target":"all"}'}});
  assert.equal(menu(), null);
  stale.click();
  assert.equal(source.value, '{"target":"all"}');
  assert.equal(requests, 1);
});

test("a pending backend lookup cannot replace an Add field panel", async () => {
  show({"craft_uri": "csp+demo://example/store#craft_4z3gq4mysx9j79mr9dby5grfgq"});
  const fetch = window.fetch;
  let release;
  window.fetch = () => new Promise(resolve => { release = resolve; });
  try {
    control("Fetch Craft URIs").click();
    document.querySelector("#lookup-actions button").click();
    control("Add request field").click();
    release({ok: true, json: async () => ({result: {hits: [{craft: {uri: "csp+demo://other/store#old", name: "Old lookup"}}]}})});
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(document.getElementById("lookup-title").textContent, "Add field");
    assert.ok(choice("target"));
    assert.ok(!document.getElementById("lookup-values").textContent.includes("Old lookup"));
  } finally { window.fetch = fetch; }
});

test("incomplete JSON, invalid batches, and method changes preserve drafts without stale controls", () => {
  for (const text of ['{"query":', '[]', '[{}, null]', '[{} , []]', "null"]) {
    show(text);
    assert.equal(source.value, text);
    assert.equal(document.querySelectorAll(".cm-search-control").length, 0);
  }
  show({target: "all"});
  control("Edit target").click();
  inspector.methods.select("crafts/fetch");
  assert.equal(document.getElementById("search-editor").hidden, false);
  assert.equal(source.hidden, true);
  assert.ok(!menu());
  assert.equal(requests, 1);
});

test("batch add and preset controls change only the selected request", () => {
  const first = {query: {text: "first"}, target: "all", limit: 25};
  const second = {query: {text: "second"}, target: "metadata"};
  const view = show([first, second]);
  assert.ok(control("Add request 1.query field"));
  control("Add request 2 field").click();
  assert.ok(choice("filters"));
  assert.equal(choice("query"), undefined);
  choice("filters").click();
  control("Add request 2.filters field").click();
  choice("tag").click();
  control("Edit request 2.target").click();
  choice('"content"').click();
  assert.deepEqual(JSON.parse(source.value), [first, {...second, target: "content", filters: {tag: "<tag>"}}]);
  assert.equal(view.state.sliceDoc(view.state.selection.main.from, view.state.selection.main.to), "content");
  assert.equal(requests, 1);
});

test("batch free-text edits select the right occurrence and support undo", () => {
  const batch = [{query: {text: "same"}}, {query: {text: "same"}}];
  const view = show(batch);
  control("Edit request 2.query.text").click();
  const {from, to} = view.state.selection.main;
  view.dispatch({changes: {from, to, insert: "second"}});
  assert.deepEqual(JSON.parse(source.value), [batch[0], {query: {text: "second"}}]);
  assert.equal(undo(view), true);
  assert.deepEqual(JSON.parse(source.value), batch);
});

test("batch examples expose scoped discovery and preserve edits across navigation", () => {
  inspector.methods.select("crafts/fetch");
  const menu = document.getElementById("request-examples");
  menu.value = "batch";
  menu.dispatchEvent(new Event("change"));
  assert.ok(control("Fetch Craft URIs for request 1"));
  assert.ok(control("Fetch Craft URIs for request 2"));
  control("Edit request 2.craft_uri").click();
  const view = editor(), {from, to} = view.state.selection.main;
  view.dispatch({changes: {from, to, insert: "csp+demo://other/store#craft_4z3gq4mysx9j79mr9dby5grfgq"}});
  const edited = source.value;
  inspector.methods.select("crafts/search");
  inspector.methods.select("crafts/fetch");
  assert.equal(source.value, edited);
  assert.equal(editor().state.sliceDoc(), edited);
  assert.equal(requests, 1);
});

test("other methods use their advertised fields without fetching values or sending writes", () => {
  for (const method of ["crafts/fetch", "crafts/assets/fetch", "stores/search", "crafts/deprecate", "crafts/revisions/revoke"]) {
    inspector.methods.select(method);
    source.value = "{}";
    source.dispatchEvent(new Event("input", {bubbles: true}));
    assert.ok(control("Add request field"), method);
    control("Add request field").click();
    const advertised = contract.methods.find(item => item.name === method);
    const first = advertised.params[0].name;
    assert.ok(choice(first), method);
    choice(first).click();
    assert.ok(Object.hasOwn(JSON.parse(source.value), first));
    assert.ok(control(first === "query" ? "Add query field" : `Edit ${first}`));
  }
  assert.equal(requests, 1);
});

test("JSON fetch icons sit on the right beside edit icons and open without fetching", () => {
  inspector.methods.select("crafts/fetch");
  const value = "csp+demo://example/store#craft_4z3gq4mysx9j79mr9dby5grfgq";
  source.value = JSON.stringify({"craft_uri": value}, null, 2);
  source.dispatchEvent(new Event("input", {bubbles: true}));
  const lookup = control("Fetch Craft URIs");
  assert.ok(lookup.closest(".cm-line"));
  assert.ok(lookup.querySelector("svg[aria-hidden=true]"));
  let preceding = "";
  for (let sibling = lookup.previousSibling; sibling; sibling = sibling.previousSibling) preceding = sibling.textContent + preceding;
  assert.ok(preceding.includes(value));
  assert.ok(control("Edit craft_uri").compareDocumentPosition(lookup) & window.Node.DOCUMENT_POSITION_FOLLOWING);
  assert.ok(control("Edit craft_uri").classList.contains("request-icon"));
  assert.ok(lookup.classList.contains("request-icon"));
  assert.equal(document.getElementById("request-lookups").hidden, true);
  lookup.click();
  assert.equal(document.getElementById("request-lookups").hidden, false);
  assert.equal(document.getElementById("lookup-title").textContent, "Craft URI");
  assert.equal(document.activeElement, document.getElementById("lookup-store"));
  document.activeElement.dispatchEvent(new window.KeyboardEvent("keydown", {key: "Escape", bubbles: true}));
  assert.equal(document.getElementById("request-lookups").hidden, true);
  assert.equal(document.activeElement, lookup);
  assert.equal(requests, 1);
});

test("untrusted JSON keys and text never become markup or unsafe control paths", () => {
  show('{"query":{"text":"<img src=x onerror=alert(1)>"},"__proto__":{"polluted":true}}');
  assert.ok(!document.querySelector("#search-editor img[src], #search-editor [onerror]"));
  assert.ok(!control("Edit __proto__.polluted"));
  assert.equal({}.polluted, undefined);
});

test("request preview follows inline edits and choices before any request is sent", () => {
  const view = show({query: {text: "retry"}});
  const json = document.getElementById("display-json");
  json.checked = true;
  json.dispatchEvent(new Event("change"));
  const preview = () => JSON.parse(document.getElementById("raw-preview").textContent);
  assert.equal(document.getElementById("sent-request"), null);
  assert.deepEqual(preview(), {jsonrpc: "2.0", id: "<assigned on Send>", method: "crafts/search", params: {query: {text: "retry"}}});
  control("Edit query.text").click();
  const selection = view.state.selection.main;
  view.dispatch({changes: {from: selection.from, to: selection.to, insert: "café"}});
  assert.equal(preview().params.query.text, "café");
  control("Add request field").click();
  choice("target").click();
  assert.equal(preview().params.target, "metadata");
  control("Edit target").click();
  choice('"content"').click();
  assert.equal(preview().params.target, "content");
  const raw = document.getElementById("display-raw");
  raw.checked = true;
  raw.dispatchEvent(new Event("change"));
  assert.equal(document.getElementById("raw-preview").hidden, false);
  assert.equal(document.getElementById("json-preview").hidden, true);
  assert.equal(requests, 1);
  assert.equal(document.getElementById("request-state").textContent, "Preview");
  const summary = document.getElementById("display-summary");
  summary.checked = true;
  summary.dispatchEvent(new Event("change"));
});

test("inline search choices and typed JSON survive navigation until the current method is reset", async () => {
  show({query: {text: "my search"}, target: "all"});
  control("Edit target").click();
  choice('"content"').click();
  control("Add request field").click();
  choice("limit").click();
  const draft = source.value;
  inspector.methods.select("crafts/fetch");
  source.value = '{"craft_uri":"csp+https://github.com/owner/custom#craft_30c8df95ex9xqs8cb9pxsdmx4p"}';
  source.dispatchEvent(new Event("input", {bubbles: true}));
  const fetchDraft = source.value;
  inspector.methods.select("crafts/search");
  assert.equal(editor().state.sliceDoc(), draft);
  assert.equal(JSON.parse(source.value).target, "content");
  control("Add request field").click();
  assert.equal(choice("target"), undefined);
  assert.equal(choice("limit"), undefined);
  const menu = document.getElementById("request-examples");
  menu.value = "single";
  menu.dispatchEvent(new Event("change"));
  assert.deepEqual(JSON.parse(source.value), {"store_uris": ["csp+demo://example/store"], query: {text: "retry"}});
  inspector.methods.select("crafts/fetch");
  assert.equal(source.value, fetchDraft);
});
