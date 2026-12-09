import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import {after, test} from "node:test";
import {JSDOM} from "jsdom";
import {buildEditor} from "../build-editor.mjs";
import {installWindow} from "./support/application.mjs";

const dom = new JSDOM('<meta name="csp-inspector-style-nonce" content="test-nonce"><meta name="csp-inspector-craft-document-filename" content="ENTRY.md"><textarea id="file-content"></textarea><div id="yaml-editor"></div><button id="send">Send</button>', {pretendToBeVisual: true});
installWindow(dom.window);
const {EditorView} = await import("@codemirror/view");
const {undo} = await import("@codemirror/commands");
const {foldable, forceParsing} = await import("@codemirror/language");
const {yamlLanguage} = await import("@codemirror/lang-yaml");
const {markdownLanguage} = await import("@codemirror/lang-markdown");
await import("../src/csp_inspector/yaml-editor.js");
const source = document.getElementById("file-content");
function show(path, text, encoding = "text") {
  source.value = text;
  window.yamlEditor.show(path, encoding, text);
  return EditorView.findFromDOM(document.querySelector(".cm-editor"));
}
after(() => {
  EditorView.findFromDOM(document.querySelector(".cm-editor"))?.destroy();
  dom.window.close();
});

test("YAML gets highlighting, line numbers, guides, folding and nonced styles", () => {
  const text = 'name: example\nsettings:\n  enabled: true\n  retries: 3\n';
  const view = show("references/settings.yml", text);
  assert.equal(view.state.doc.toString(), text);
  assert.equal(source.hidden, true);
  assert.ok(document.querySelector(".cm-lineNumbers"));
  assert.ok(document.querySelector(".cm-foldGutter"));
  assert.ok(document.querySelector(".cm-line span"));
  assert.ok(document.querySelector(".cm-indent-guide"));
  assert.ok([...document.querySelectorAll("style")].every(style => style.nonce === "test-nonce"));
});

test("the configured Craft entrypoint highlights YAML frontmatter and Markdown without changing document bytes", () => {
  const text = '---\nname: café\nsettings:\n  enabled: true\n---\n# Retry\n\n**Wait** before retrying.\n<img src=x onerror=window.executed=true>\n';
  let changes = 0;
  const onInput = () => changes++;
  source.addEventListener("input", onInput);
  try {
    const view = show("ENTRY.md", text);
    assert.ok(forceParsing(view, view.state.doc.length));
    assert.equal(source.hidden, true);
    assert.equal(view.contentDOM.getAttribute("aria-label"), "Craft document content");
    assert.equal(view.state.sliceDoc(), text);
    assert.equal(source.value, text);
    assert.equal(changes, 0);
    assert.ok(yamlLanguage.isActiveAt(view.state, text.indexOf("name:") + 1));
    assert.ok(markdownLanguage.isActiveAt(view.state, text.indexOf("# Retry") + 2));
    const line = view.state.doc.line(3);
    assert.ok(foldable(view.state, line.from, line.to));
    assert.ok(document.querySelector(".cm-lineNumbers"));
    assert.ok(document.querySelector(".cm-indent-guide"));
    assert.equal(window.executed, undefined);
    assert.equal(document.querySelector("#yaml-editor img"), null);
  } finally {
    source.removeEventListener("input", onInput);
  }
});

for (const [label, path, draft] of [
  ["YAML", "references/config.yaml", "name: example\n"],
  ["configured Craft entrypoint", "ENTRY.md", "---\nname: example\n---\n# Retry\n"],
]) {
  test(`${label} editing, Tab indentation and undo update the original file input`, () => {
    const view = show(path, draft);
    view.dispatch({selection: {anchor: draft.indexOf("name:")}});
    view.contentDOM.dispatchEvent(new window.KeyboardEvent("keydown", {key: "Tab", code: "Tab", bubbles: true, cancelable: true}));
    assert.equal(source.value, draft.replace("name:", "  name:"));
    assert.equal(undo(view), true);
    assert.equal(source.value, draft);
    const from = draft.indexOf("example");
    view.dispatch({changes: {from, to: from + 7, insert: "café"}});
    assert.equal(source.value, draft.replace("example", "café"));
  });

  test(`${label} Find shortcuts do not open a Find/Replace panel`, () => {
    const view = show(path, draft);
    view.focus();
    for (const modifiers of [{ctrlKey: true}, {metaKey: true}]) {
      for (const key of ["f", "g", "F3"]) {
        view.contentDOM.dispatchEvent(new window.KeyboardEvent("keydown", {key, ...modifiers, bubbles: true, cancelable: true}));
        assert.ok(!document.querySelector("#yaml-editor .cm-search"));
      }
    }
    assert.equal(source.value, draft);
  });

  test(`Cmd+Enter sends from the ${label} editor without inserting a blank line`, () => {
    const view = show(path, draft);
    const send = document.getElementById("send");
    let sends = 0;
    const onSend = () => { sends++; };
    send.addEventListener("click", onSend);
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
      send.removeEventListener("click", onSend);
      send.disabled = false;
    }
  });
}

test("opening a file does not rewrite it or execute its text", () => {
  let changes = 0;
  const onInput = () => changes++;
  source.addEventListener("input", onInput);
  show("references/settings.yml", 'name: "<img src=x onerror=window.executed=true>"\n');
  assert.equal(changes, 0);
  assert.equal(window.executed, undefined);
  assert.equal(document.querySelector("#yaml-editor img"), null);
  source.removeEventListener("input", onInput);
});

test("switching to Markdown or Base64 restores the plain input", () => {
  show("references/SKILL.md", "# Skill\n");
  assert.equal(source.hidden, false);
  assert.equal(document.getElementById("yaml-editor").hidden, true);
  show("references/settings.yml", "AAE=", "base64");
  assert.equal(source.hidden, false);
  show("ENTRY.md", "AAE=", "base64");
  assert.equal(source.hidden, false);
  show("references/settings.yml", "name: restored\n");
  assert.equal(source.hidden, true);
  assert.equal(EditorView.findFromDOM(document.querySelector(".cm-editor")).state.doc.toString(), "name: restored\n");
});

test("committed editor bundle and license notices match their sources", async () => {
  const {bundle, licenses} = await buildEditor(false);
  assert.equal(bundle, await readFile(new URL("../src/csp_inspector/yaml-editor.bundle.js", import.meta.url), "utf8"));
  assert.equal(licenses, await readFile(new URL("../src/csp_inspector/yaml-editor.LICENSE.txt", import.meta.url), "utf8"));
});
