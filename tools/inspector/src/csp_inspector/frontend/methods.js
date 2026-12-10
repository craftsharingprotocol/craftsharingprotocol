const METHOD_ORDER = [
  "rpc.discover",
  "auth/whoami",
  "stores/search",
  "stores/resolve",
  "crafts/search",
  "crafts/list",
  "crafts/fetch",
  "crafts/assets/fetch",
  "stores/create",
  "stores/update",
  "crafts/publish",
  "crafts/update",
  "crafts/deprecate",
  "crafts/undeprecate",
  "crafts/revisions/revoke",
  "crafts/revisions/unrevoke",
  "crafts/delete",
  "crafts/revisions/delete",
];

export class MethodNavigation {
  constructor({document, ui, state, view, editor, preview, files, lookups, api, draft}) {
    Object.assign(this, {document, ui, state, view, editor, preview, files, lookups, api, draft});
    this.ui.methodSelectNode.addEventListener("change", () => this.select(this.ui.methodSelectNode.value));
    this.ui.requestExamplesNode.addEventListener("change", () => {
      const method = this.state.selected;
      if (!method) return;
      const variant = this.ui.requestExamplesNode.value;
      let params;
      if (variant === "batch") {
        if (this.state.writeMethods.has(method)) return;
        const example = this.state.examples[method] || {};
        params = [example, example];
      } else if (variant !== "single") {
        const name = variant.slice("named:".length);
        const examples = this.state.namedExamples[method] || {};
        if (!variant.startsWith("named:") || !Object.hasOwn(examples, name)) return;
        params = examples[name];
      }
      this.select(method, true, params);
      this.ui.requestExamplesNode.value = variant;
      this.ui.statusNode.textContent = "Example loaded";
    });
    this.ui.requestBodyNode.addEventListener("input", () => { this.ui.requestExamplesNode.value = ""; });
    for (const editor of [this.ui.paramsNode, this.ui.fileContent]) editor.addEventListener("keydown", (event) => {
      if (
        event.key !== "Enter" || !event.metaKey || event.shiftKey || event.ctrlKey ||
        event.altKey || event.isComposing || event.repeat
      ) return;
      event.preventDefault();
      if (!this.ui.sendNode.disabled) this.ui.sendNode.click();
    });
  }

  showExamples = () => {
    const placeholder = this.view.textNode("option", "Examples…");
    Object.assign(placeholder, {value: "", disabled: true, hidden: true});
    this.ui.requestExamplesNode.replaceChildren(placeholder);
    for (const [value, label] of [["single", "Single request"],
      ...(!this.state.writeMethods.has(this.state.selected) ? [["batch", "Batch request"]] : []),
      ...Object.keys(this.state.namedExamples[this.state.selected] || {}).map(name => [`named:${name}`, name])]) {
      const option = this.view.textNode("option", label);
      option.value = value;
      this.ui.requestExamplesNode.append(option);
    }
    this.ui.requestExamplesNode.value = "";
    this.ui.requestExamplesNode.disabled = !this.state.selected;
  };

  select = (method, reset = false, params) => {
    this.ui.methodSelectNode.value = method;
    if (method === this.state.selected && !reset) return;
    const draft = this.draft.select(method, reset, params);
    this.state.exampleGeneration += 1;
    this.ui.statusNode.textContent = "Ready";
    this.ui.stdioUserNode.hidden = true;
    this.files.showEditor(draft);
    if (draft) this.ui.fileStatus.textContent = draft.fileStatus;
    this.ui.sendNode.disabled = this.state.exchanging;
    this.showExamples();
    this.editor.showSearchOptions();
    this.lookups.closeLookup(false);
    this.preview.updateRequestPreview();
    for (const menu of [this.ui.methodsNode, this.ui.writeMethodsNode]) {
      for (const button of menu.querySelectorAll("button")) {
        button.classList.toggle("active", button.dataset.method === method);
        button.setAttribute("aria-current", String(button.dataset.method === method));
      }
    }
  };

  refreshExamples = async () => {
    const generation = ++this.state.exampleGeneration;
    try {
      const response = await this.api.methods(true);
      const body = await response.json();
      if (response.ok && generation === this.state.exampleGeneration) {
        this.state.examples = Object.assign(Object.create(null), body.examples);
      }
    } catch {}
  };

  loadMethods = async () => {
    try {
      const response = await this.api.methods();
      if (!response.ok) throw new Error("Discovery failed");
      const { methods, read_methods: readMethods, replayable_methods: replayableMethods, examples: requestExamples, named_examples: namedExamples, preview_types: previewTypes, auto_preview_max_bytes: autoPreviewMaxBytes, error_names: names, error_action_text: actions, search_failures: searchFailures, parameters: advertisedParams, schemas: definitions, max_file_bytes: uploadLimit, discovery_document: discoveryDocument } = await response.json();
      const orderedMethods = [
        ...METHOD_ORDER.filter(method => methods.includes(method)),
        ...methods.filter(method => !METHOD_ORDER.includes(method)),
      ];
      this.state.maxFileBytes = uploadLimit || 0;
      const readable = new Set(readMethods);
      this.state.replayableMethods = new Set(replayableMethods);
      this.state.readableMethods = readable;
      this.state.writeMethods = new Set(methods.filter((method) => !readable.has(method)));
      this.state.examples = Object.assign(Object.create(null), requestExamples);
      this.state.namedExamples = Object.assign(Object.create(null), namedExamples);
      this.state.previewTypes = Object.assign(Object.create(null), previewTypes);
      this.state.autoPreviewMaxBytes = autoPreviewMaxBytes || 0;
      this.state.errorNames = Object.assign(Object.create(null), names);
      this.state.errorActionText = Object.assign(Object.create(null), actions);
      this.state.searchFailures = Array.isArray(searchFailures) ? searchFailures : [];
      this.state.parameters = Object.assign(Object.create(null), advertisedParams);
      this.state.schemas = Object.assign(Object.create(null), definitions);
      this.state.discoveryDocument = discoveryDocument;
      const readOptions = this.document.createElement("optgroup");
      const writeOptions = this.document.createElement("optgroup");
      readOptions.label = "Read only";
      writeOptions.label = "Write actions";
      for (const method of orderedMethods) {
        const button = this.document.createElement("button");
        button.type = "button";
        button.dataset.method = method;
        button.textContent = method;
        button.addEventListener("click", () => this.select(method));
        const write = this.state.writeMethods.has(method);
        (write ? this.ui.writeMethodsNode : this.ui.methodsNode).append(button);
        (write ? writeOptions : readOptions).append(this.view.textNode("option", method));
      }
      this.ui.writeMethodsNode.hidden = this.state.writeMethods.size === 0;
      this.document.getElementById("write-title").hidden = this.state.writeMethods.size === 0;
      if (methods.length) {
        this.ui.methodSelectNode.replaceChildren(...[readOptions, writeOptions].filter(group => group.childElementCount));
        this.ui.methodSelectNode.disabled = false;
        this.select(orderedMethods[0]);
        this.ui.sendNode.disabled = false;
        this.ui.statusNode.textContent = "Ready";
      } else {
        this.ui.statusNode.textContent = "No methods advertised";
      }
    } catch (error) {
      this.ui.statusNode.textContent = error.message;
    }
  };
}
