import {basicSetup, minimalSetup} from "codemirror";
import {countColumn, EditorState, Prec, RangeSetBuilder, StateField} from "@codemirror/state";
import {Decoration, EditorView, keymap, ViewPlugin, WidgetType, lineNumbers,
  highlightActiveLineGutter, highlightActiveLine, dropCursor, rectangularSelection, crosshairCursor} from "@codemirror/view";
import {indentWithTab} from "@codemirror/commands";
import {foldGutter, foldKeymap, indentOnInput, bracketMatching} from "@codemirror/language";
import {autocompletion, closeBrackets, closeBracketsKeymap, completionKeymap} from "@codemirror/autocomplete";
import {json, jsonLanguage} from "@codemirror/lang-json";
import {markdown} from "@codemirror/lang-markdown";
import {yaml, yamlFrontmatter} from "@codemirror/lang-yaml";
import {oneDark} from "@codemirror/theme-one-dark";

const host = document.getElementById("yaml-editor");
const source = document.getElementById("file-content");
const nonce = document.querySelector('meta[name="csp-inspector-style-nonce"]').content;
const craftDocumentFilename = document.querySelector('meta[name="csp-inspector-craft-document-filename"]').content;
const guide = Decoration.mark({class: "cm-indent-guide"});
const indentation = ViewPlugin.fromClass(class {
  constructor(view) { this.decorations = this.build(view); }
  update(update) {
    if (update.docChanged || update.viewportChanged) this.decorations = this.build(update.view);
  }
  build(view) {
    const ranges = new RangeSetBuilder();
    let previous = -1;
    for (const {from, to} of view.visibleRanges) {
      for (let position = from; position <= to;) {
        const line = view.state.doc.lineAt(position);
        if (line.from > previous) {
          const spaces = line.text.match(/^ */)[0].length;
          for (let column = 0; column + 2 <= spaces; column += 2) ranges.add(line.from + column, line.from + column + 1, guide);
          previous = line.from;
        }
        position = line.to + 1;
      }
    }
    return ranges.finish();
  }
}, {decorations: plugin => plugin.decorations});

let view;
let path;
const yamlSetup = [
  keymap.of([...closeBracketsKeymap, ...completionKeymap, ...foldKeymap]), minimalSetup,
  lineNumbers(), highlightActiveLineGutter(), highlightActiveLine(), dropCursor(),
  foldGutter(), indentOnInput(), bracketMatching(), closeBrackets(), autocompletion(),
  rectangularSelection(), crosshairCursor(), EditorState.allowMultipleSelections.of(true),
];
const extensions = [
  yamlSetup, oneDark, indentation, EditorState.tabSize.of(2),
  EditorView.cspNonce.of(nonce),
  keymap.of([indentWithTab]),
  Prec.high(keymap.of([{key: "Mod-Enter", run: () => { document.getElementById("send").click(); return true; }}])),
  EditorView.theme({
    "&": {fontSize: "12px"},
    ".cm-scroller": {fontFamily: "var(--mono)", minHeight: "330px", maxHeight: "55vh", overflow: "auto"},
    ".cm-content": {padding: "14px 0"},
    ".cm-gutters": {borderRight: "1px solid #3b414e"},
    ".cm-indent-guide": {boxShadow: "inset 1px 0 #454b59"},
  }),
  EditorView.updateListener.of(update => {
    if (!update.docChanged) return;
    source.value = update.state.sliceDoc();
    source.dispatchEvent(new Event("input", {bubbles: true}));
  }),
];
function state(text, nextPath) {
  const craft = nextPath === craftDocumentFilename;
  return EditorState.create({doc: text, extensions: [extensions,
    craft ? yamlFrontmatter({content: markdown()}) : yaml(),
    EditorView.contentAttributes.of({"aria-label": craft ? "Craft document content" : "YAML file content", spellcheck: "false"}),
  ]});
}

window.yamlEditor = {
  show(nextPath, encoding, text) {
    const active = (nextPath === craftDocumentFilename || /\.ya?ml$/i.test(nextPath)) && encoding === "text";
    host.hidden = !active;
    source.hidden = active;
    if (!active) return;
    if (!view) {
      view = new EditorView({parent: host, state: state(text, nextPath)});
    } else if (path !== nextPath || view.state.sliceDoc() !== text) {
      view.setState(state(text, nextPath));
    }
    path = nextPath;
    view.requestMeasure();
  },
};

const searchHost = document.getElementById("search-editor");
const params = document.getElementById("params");
let searchView, getOptions, applyOption, requestMethod, lookupControls;

function searchFields(text) {
  const value = JSON.parse(text);
  if (!value || typeof value !== "object" || (Array.isArray(value) &&
      (!value.length || value.some(item => !item || typeof item !== "object" || Array.isArray(item))))) return [];
  const fields = [];
  function visit(node, path, depth = 0) {
    if (depth > 5) return;
    if (node.name === "Object") {
      const property = node.getChild("Property");
      const prefix = property && text.slice(text.lastIndexOf("\n", property.from - 1) + 1, property.from);
      const indent = property && /^[\t ]*$/.test(prefix) ? prefix : "  ".repeat(path.length + 1);
      fields.push({path, adding: true, from: node.to - 1, to: node.to - 1, indent});
      for (let child = node.firstChild; child; child = child.nextSibling) {
        if (child.name !== "Property") continue;
        const key = child.firstChild;
        const name = JSON.parse(text.slice(key.from, key.to));
        if (!["__proto__", "prototype", "constructor"].includes(name)) visit(key.nextSibling.nextSibling, [...path, name], depth + 1);
      }
    } else {
      fields.push({path, adding: false, from: node.from, to: node.to, quoted: node.name === "String"});
    }
  }
  const root = jsonLanguage.parser.parse(text).topNode.firstChild;
  if (Array.isArray(value)) {
    let index = 0;
    for (let child = root.firstChild; child; child = child.nextSibling) {
      if (child.name === "Object") visit(child, [index++]);
    }
  } else visit(root, []);
  return fields;
}

function focusField(view, field) {
  view.dispatch({selection: {anchor: field.from + Number(!!field.quoted), head: field.to - Number(!!field.quoted)}, scrollIntoView: true});
  view.focus();
}

class SearchControl extends WidgetType {
  constructor(field) { super(); this.field = field; }
  eq(other) { return JSON.stringify(this.field) === JSON.stringify(other.field); }
  get estimatedHeight() { return this.field.adding ? 24 : -1; }
  toDOM(view) {
    const field = this.field;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "cm-search-control request-icon";
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    for (const [key, value] of Object.entries({viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "1.75", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true"})) svg.setAttribute(key, value);
    const shape = document.createElementNS("http://www.w3.org/2000/svg", "path");
    shape.setAttribute("d", field.adding ? "M12 5v14M5 12h14" : "M15 5l4 4M4 20l4-1L20 7a2.83 2.83 0 0 0-4-4L4 15Z");
    svg.append(shape);
    button.append(svg);
    const name = (Number.isInteger(field.path[0]) ? [`request ${field.path[0] + 1}`, ...field.path.slice(1)] : field.path).join(".") || "request";
    const label = field.adding ? `Add ${name} field` : `Edit ${name}`;
    button.setAttribute("aria-label", label);
    if (getOptions(field.path, field.adding, view.state.sliceDoc()).length) {
      button.setAttribute("aria-haspopup", "dialog");
      button.setAttribute("aria-controls", "request-lookups");
      button.setAttribute("aria-expanded", "false");
    }
    button.title = label;
    button.addEventListener("click", () => {
      const text = view.state.sliceDoc();
      const options = getOptions(field.path, field.adding, text);
      if (options.length) {
        lookupControls.choose(field, button, options, option => {
          applyOption(option);
          const path = JSON.stringify(option.path);
          const next = searchFields(view.state.sliceDoc()).find(next => !next.adding && JSON.stringify(next.path) === path);
          if (next) focusField(view, next);
          else view.focus();
        }, () => view.state.sliceDoc() === text);
      } else {
        lookupControls.close(false);
        focusField(view, field);
      }
    });
    if (!field.adding) return button;
    const row = document.createElement("div");
    row.className = "cm-search-add-row";
    const indent = document.createElement("span");
    indent.textContent = field.indent;
    row.append(indent, button);
    return row;
  }
}

class LookupControl extends WidgetType {
  constructor(path) { super(); this.path = path; }
  eq(other) { return JSON.stringify(this.path) === JSON.stringify(other.path); }
  toDOM() { return lookupControls.control(this.path); }
}

function searchDecorations(state) {
  try {
    return Decoration.set(searchFields(state.sliceDoc())
      .filter(field => !field.adding || getOptions(field.path, true, state.sliceDoc()).length)
      .flatMap(field => {
        const line = state.doc.lineAt(field.to);
        const pos = field.adding && /^[\t ]*$/.test(line.text.slice(0, field.to - line.from)) ? line.from : field.to;
        const controls = [Decoration.widget({widget: new SearchControl(field), block: field.adding, side: field.adding ? -1 : 1}).range(pos)];
        if (!field.adding && lookupControls?.available(field.path)) {
          controls.push(Decoration.widget({widget: new LookupControl(field.path), side: 2}).range(field.to));
        }
        return controls;
      }), true);
  } catch { return Decoration.none; }
}
const searchControls = StateField.define({
  create: searchDecorations,
  update: (value, transaction) => transaction.docChanged ? searchDecorations(transaction.state) : value,
  provide: field => EditorView.decorations.from(field),
});
const requestWrapIndent = EditorView.decorations.compute(["doc", EditorState.tabSize], state => {
  const ranges = new RangeSetBuilder();
  for (let number = 1; number <= state.doc.lines; number++) {
    const line = state.doc.line(number);
    const whitespace = line.text.match(/^[\t ]+(?=\S)/)?.[0];
    if (!whitespace) continue;
    const columns = countColumn(whitespace, state.tabSize);
    const indent = `min(${columns}ch, 25%)`;
    ranges.add(line.from, line.from, Decoration.line({
      attributes: {style: `margin-inline-start: ${indent}; text-indent: calc(-1 * ${indent})`},
    }));
  }
  return ranges.finish();
});
window.searchEditor = {
  show(active, text, options, apply, method, lookup) {
    const wasActive = !searchHost.hidden;
    searchHost.hidden = !active;
    if (!active) return;
    params.hidden = true;
    getOptions = options;
    applyOption = apply;
    lookupControls = lookup;
    const config = () => EditorState.create({doc: text, extensions: [
      basicSetup, json(), oneDark, searchControls, requestWrapIndent, EditorView.lineWrapping, EditorView.cspNonce.of(nonce),
      EditorView.contentAttributes.of({"aria-label": "JSON request parameters", spellcheck: "false"}),
      EditorView.theme({"&": {fontSize: "12px"}, ".cm-scroller": {fontFamily: "var(--mono)", maxHeight: "55vh", overflow: "auto"}, ".cm-content": {padding: "14px 0"}}),
      keymap.of([indentWithTab]),
      Prec.high(keymap.of([{key: "Mod-Enter", run: () => { const send = document.getElementById("send"); if (!send.disabled) send.click(); return true; }}])),
      EditorView.updateListener.of(update => {
        if (!update.docChanged) return;
        const changed = update.state.sliceDoc();
        if (params.value === changed) return;
        params.value = changed;
        params.dispatchEvent(new Event("input", {bubbles: true}));
      }),
    ]});
    if (!searchView) searchView = new EditorView({parent: searchHost, state: config()});
    else if (!wasActive || requestMethod !== method) searchView.setState(config());
    else if (searchView.state.sliceDoc() !== text) searchView.dispatch({changes: {from: 0, to: searchView.state.doc.length, insert: text}});
    requestMethod = method;
    searchView.requestMeasure();
  },
};
