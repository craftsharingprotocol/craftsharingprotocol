import {readFile} from "node:fs/promises";
import {JSDOM} from "jsdom";
import {createInspector} from "../../src/csp_inspector/frontend/inspector.js";

export const html = (await readFile(new URL("../../src/csp_inspector/index.html", import.meta.url), "utf8"))
  .replace("__TOKEN__", "test-token").replace("__STYLE_NONCE__", "test-nonce")
  .replace("__CRAFT_DOCUMENT_FILENAME__", "CRAFT.md")
  .replace("__CRAFT_MANIFEST_FILENAME__", "craft_manifest.json")
  .replace("__CRAFT_INDEX_FILENAME__", "craft_index.json");
export const tick = () => new Promise(resolve => setImmediate(resolve));

export function installWindow(window) {
  Object.defineProperty(window.navigator, "platform", {value: "MacIntel", configurable: true});
  Object.defineProperty(globalThis, "navigator", {value: window.navigator, configurable: true});
  Object.assign(globalThis, {window, document: window.document, MutationObserver: window.MutationObserver,
    Window: window.Window, Event: window.Event, getComputedStyle: window.getComputedStyle});
  window.Range.prototype.getClientRects = () => [];
}

export function createTestInspector(fetch, {visual = false, filenames = {}} = {}) {
  const dom = new JSDOM(html, {pretendToBeVisual: visual});
  const {window} = dom;
  for (const [kind, filename] of Object.entries(filenames)) {
    const field = {craftDocument: "document", craftManifest: "manifest", craftIndex: "index"}[kind];
    window.document.querySelector(`meta[name="csp-inspector-craft-${field}-filename"]`).content = filename;
  }
  installWindow(window);
  const results = new WeakMap();
  const wrappers = new WeakMap();
  const prototype = window.EventTarget.prototype;
  const add = prototype.addEventListener;
  const remove = prototype.removeEventListener;
  prototype.addEventListener = function(type, listener, options) {
    if (typeof listener !== "function") return add.call(this, type, listener, options);
    if (!wrappers.has(listener)) wrappers.set(listener, function(event) {
      const result = listener.call(this, event);
      results.get(event)?.push(result);
    });
    return add.call(this, type, wrappers.get(listener), options);
  };
  prototype.removeEventListener = function(type, listener, options) {
    return remove.call(this, type, wrappers.get(listener) || listener, options);
  };
  const inspector = createInspector({document: window.document, fetch});
  inspector.preview.showMode();
  function fire(target, type, properties = {}) {
    if (properties.target?.files) Object.defineProperty(target, "files", {value: properties.target.files, configurable: true});
    const Event = type === "keydown" ? window.KeyboardEvent : window.Event;
    const event = new Event(type, {bubbles: true, cancelable: true, ...properties});
    const pending = [];
    results.set(event, pending);
    target.dispatchEvent(event);
    return Promise.all(pending);
  }
  return {dom, window, document: window.document, inspector, fire};
}
