const unpinnedCraftUri = uri => uri.replace(/@sha256:[0-9a-f]{64}$/, "");

export class ValueLookups {
  lookupGeneration = 0;
  lookupAnchor = null;
  lookupEntry = null;
  lookupFetching = false;
  lookupCache = new Map();

  constructor({document, ui, view, state, draft, api}) {
    Object.assign(this, {document, ui, view, state, draft, api});
    this.document.getElementById("lookup-close").addEventListener("click", () => this.closeLookup());
    this.ui.lookupNode.addEventListener("keydown", event => {
      if (!["ArrowDown", "ArrowUp"].includes(event.key) || event.target.matches("input") ||
          this.ui.lookupValues.firstElementChild?.matches("label")) return;
      event.preventDefault();
      const buttons = [...this.ui.lookupValues.children];
      const index = buttons.indexOf(this.document.activeElement);
      const next = index < 0 ? (event.key === "ArrowDown" ? 0 : buttons.length - 1)
        : (index + (event.key === "ArrowDown" ? 1 : buttons.length - 1)) % buttons.length;
      buttons[next]?.focus();
    });
    this.ui.lookupStore.addEventListener("input", () => {
      this.ui.lookupValues.replaceChildren();
      this.ui.lookupStatus.textContent = "";
      this.lookupEntry = null;
      this.ui.lookupQuery.hidden = true;
      this.ui.lookupQuery.value = "";
      this.updateLookupActions();
    });
    this.ui.lookupQuery.addEventListener("input", () => {
      if (this.lookupEntry) this.lookupEntry.query = this.ui.lookupQuery.value;
      this.highlightLookupMatches();
    });
    this.document.addEventListener("keydown", event => {
      if (event.key === "Escape" && !this.ui.lookupNode.hidden) { event.preventDefault(); event.stopPropagation(); this.closeLookup(); }
    });
    this.document.addEventListener("pointerdown", event => {
      if (!this.ui.lookupNode.hidden && !this.ui.lookupNode.contains(event.target) && !event.target.closest(".lookup-icon, .cm-search-control")) this.closeLookup(false);
    });
    this.document.addEventListener("scroll", this.positionLookup, true);
    this.document.defaultView?.addEventListener("resize", this.positionLookup);
  }

  highlightLookupMatches = () => {
    const query = this.ui.lookupQuery.value.trim().toLowerCase();
    for (const button of this.ui.lookupValues.children) {
      for (const node of button.querySelector("code") ? button.querySelectorAll("code, small") : [button]) {
        const text = node.textContent;
        node.replaceChildren();
        let start = 0, match;
        while (query && (match = text.toLowerCase().indexOf(query, start)) !== -1) {
          node.append(this.document.createTextNode(text.slice(start, match)), this.view.textNode("mark", text.slice(match, match + query.length)));
          start = match + query.length;
        }
        node.append(this.document.createTextNode(text.slice(start)));
      }
    }
  };

  updateLookupActions = () => {
    for (const button of this.ui.lookupActions.children) {
      button.disabled = this.lookupFetching || (this.ui.lookupStore.required && !this.ui.lookupStore.value.trim() && button.dataset.kind === "craft");
    }
  };

  lookupContext = (kind, params) => {
    const uri = typeof params["craft_uri"] === "string" ? params["craft_uri"] : "";
    if (kind === "paths") return uri;
    if (kind === "store-digest") return params["store_uri"] || "";
    if (["digest", "publisher"].includes(kind)) return unpinnedCraftUri(uri);
    if (kind === "craft") return params["store_uri"] || params["store_uris"]?.[0] || uri.split("#")[0];
    return "";
  };

  showLookupResult = (entry, path) => {
    this.lookupEntry = entry;
    const generation = this.lookupGeneration;
    const snapshot = JSON.stringify(this.state.fileDraft || this.draft.requestParams());
    const method = this.state.selected;
    this.showValueChoices(entry.choices, value => {
      if (entry.kind === "paths") {
        const prefix = path.slice(0, -1);
        this.draft.setRequestValue([...prefix, "craft_uri"], value.uri);
        this.draft.setRequestValue([...prefix, "path"], value.path);
      } else this.draft.setRequestValue(path, value);
      entry.context = this.lookupContext(entry.kind, this.draft.requestItem(path));
    }, () => {
      try {
        return generation === this.lookupGeneration && this.state.selected === method && snapshot === JSON.stringify(this.state.fileDraft || this.draft.requestParams())
          && this.ui.lookupStore.value === entry.store;
      } catch { return false; }
    });
    this.ui.lookupStatus.textContent = entry.status;
    this.ui.lookupQuery.hidden = false;
    this.ui.lookupQuery.placeholder = entry.kind === "craft" ? "Search Crafts…" : "Search values…";
    this.highlightLookupMatches();
    this.ui.lookupValues.setAttribute("aria-description", entry.kind === "publisher" ? "Choose your authenticated publisher identity." : "");
  };

  lookupRead = async (method, params, {inspectPublication = false} = {}) => {
    if (!this.state.readableMethods.has(method)) throw new Error(`${method} is not advertised as a read method.`);
    const response = await this.api.post("/api/request", {method, params});
    const body = await response.json();
    if (inspectPublication && response.ok && !body.inspector_error && this.state.errorNames[body.error?.code] === "Revoked") {
      const digest = body.error.data?.default_revision_digest;
      if (typeof digest === "string" && /^sha256:[0-9a-f]{64}$/.test(digest)) {
        return this.lookupRead(method, {"craft_uri": `${params["craft_uri"]}@${digest}`});
      }
    }
    if (!response.ok || body.inspector_error || body.error) throw new Error(body.inspector_error?.message || body.error?.message || "Lookup failed.");
    return body.result;
  };

  showValueChoices = (choices, apply, current) => {
    this.ui.lookupValues.replaceChildren();
    for (const choice of choices) {
      const button = this.view.textNode("button", choice.label || String(choice.value));
      if (choice.code) button.replaceChildren(this.view.textNode("code", choice.label));
      if (choice.help) button.append(this.view.textNode("small", choice.help));
      if (choice.current) button.setAttribute("aria-current", "true");
      button.type = "button";
      button.addEventListener("click", () => {
        if (!current()) { this.ui.lookupStatus.textContent = "Request changed. Run the lookup again."; return; }
        this.closeLookup();
        if (apply(choice.value) !== false) this.ui.statusNode.textContent = "Value selected";
      });
      this.ui.lookupValues.append(button);
    }
  };

  lookupValuesFor = async (kind, path) => {
    const generation = ++this.lookupGeneration;
    const method = this.state.selected;
    let snapshot;
    const storeInput = this.ui.lookupStore.value;
    try { snapshot = JSON.stringify(this.state.fileDraft || this.draft.requestParams()); }
    catch (error) { this.ui.lookupStatus.textContent = error.message; return; }
    const current = () => {
      try { return generation === this.lookupGeneration && this.state.selected === method && snapshot === JSON.stringify(this.state.fileDraft || this.draft.requestParams())
        && this.ui.lookupStore.value === storeInput; }
      catch { return false; }
    };
    this.ui.lookupValues.replaceChildren();
    this.ui.lookupStatus.textContent = "Fetching…";
    this.lookupFetching = true;
    this.updateLookupActions();
    try {
      const params = this.draft.requestItem(path);
      const store = this.ui.lookupStore.value.trim();
      let choices, source, result;
      if (kind === "craft") {
        if (!store) throw new Error("Enter a Store URI first.");
        source = "crafts/search";
        result = await this.lookupRead(source, {"store_uris": [store]});
        const pinned = (this.state.parameters[this.state.selected] || []).find(param => param.name === "craft_uri")?.schema?.$ref?.endsWith("/PinnedCraftUri");
        choices = result.hits.map(({craft}) => ({value: pinned ? `${craft.uri}@${craft.revision.digest}` : craft.uri, label: `${craft.revision.metadata.name} (${craft.uri})`}));
      } else if (kind === "paths") {
        const uri = params["craft_uri"];
        if (typeof uri !== "string" || !uri.includes("#")) throw new Error("Choose a Craft URI first.");
        source = "crafts/fetch";
        const fetched = await this.lookupRead(source, {"craft_uri": uri});
        if (!current()) throw new Error("Request changed. Run the lookup again.");
        const pinned = `${unpinnedCraftUri(uri)}@${fetched.craft.revision.digest}`;
        result = fetched;
        const manifest = fetched.craft.revision.manifest;
        const paths = Object.keys(manifest.assets ?? {});
        choices = paths.sort()
          .map(path => ({value: {uri: pinned, path}, label: path}));
      } else if (kind === "update-files") {
        if (this.state.uploading || this.state.preparing) throw new Error("Wait for file preparation or uploads to finish.");
        if (!window.confirm("Replace this Update draft's files with the default revision's files? Unsaved file edits will be replaced.")) {
          this.ui.lookupStatus.textContent = "File loading canceled.";
          return;
        }
        const response = await this.api.post("/api/update-files", {"craft_uri": params["craft_uri"], expected_index_digest: params.expected_index_digest});
        result = await response.json();
        if (!response.ok) throw new Error(result.inspector_error?.message || "File loading failed.");
        if (this.state.uploading || this.state.preparing || !current()) throw new Error("Request changed. Load files again.");
        this.draft.replaceFiles(result);
        this.closeLookup();
        if (this.state.fileDraft) this.ui.fileStatus.textContent = "Loaded verified files. No update sent.";
        else this.ui.statusNode.textContent = "Loaded verified files.";
        return;
      } else if (kind === "store") {
        source = "stores/search";
        result = await this.lookupRead(source, {});
        choices = result.hits.map(({store: {uri}}) => ({value: path.at(-1) === "store_uris" ? [uri] : uri, label: uri}));
      } else if (kind === "store-digest") {
        if (!store || store.startsWith("<")) throw new Error("Choose a Store URI first.");
        source = "stores/resolve";
        result = await this.lookupRead(source, {"store_uri": store});
        const {metadata, metadata_digest} = result.store;
        choices = [{value: metadata_digest, label: metadata_digest, code: true,
          help: JSON.stringify(metadata, null, 2)}];
      } else {
        const uri = params["craft_uri"];
        if (typeof uri !== "string" || !uri.includes("#")) throw new Error("Choose a Craft URI first.");
        source = "crafts/fetch";
        result = await this.lookupRead(source, {"craft_uri": unpinnedCraftUri(uri)}, {inspectPublication: true});
        choices = kind === "digest" ? [{value: result.craft.index_digest}]
          : [...new Set(Object.values(result.craft.index.revisions).map(revision => revision.by))].map(value => ({value}));
      }
      if (!current()) {
        if (generation === this.lookupGeneration) this.ui.lookupStatus.textContent = "Request changed. Run the lookup again.";
        return;
      }
      const partial = result.skipped?.length || result.errors?.length;
      const entry = {kind, context: this.lookupContext(kind, params), store: storeInput, query: this.ui.lookupQuery.value, choices,
        status: `${choices.length} values${partial ? " · Incomplete results" : ""}`};
      this.lookupCache.set(JSON.stringify([this.state.selected, path]), entry);
      this.showLookupResult(entry, path);
      if (choices.length && (this.document.activeElement === this.document.body || this.ui.lookupActions.contains(this.document.activeElement))) this.ui.lookupValues.children[0].focus();
    } catch (error) {
      if (generation === this.lookupGeneration) this.ui.lookupStatus.textContent = error.message;
    } finally {
      if (generation === this.lookupGeneration) {
        this.lookupFetching = false;
        this.updateLookupActions();
        this.positionLookup();
      }
    }
  };

  lookupActionsFor = (path) => {
    const actions = [];
    const name = path.slice(Number.isInteger(path[0]) ? 1 : 0).join(".");
    const add = (label, text, kind, method) => {
      if (this.state.readableMethods.has(method)) actions.push({label, text, kind});
    };
    if (name === "craft_uri") add("Fetch Craft URIs", "Fetch", "craft", "crafts/search");
    if (["store_uri", "store_uris"].includes(name)) add("Fetch Store URIs", "Fetch", "store", "stores/search");
    if (name === "expected_index_digest") add("Fetch index digest", "Fetch", "digest", "crafts/fetch");
    if (name === "expected_metadata_digest") add("Fetch store metadata digest", "Fetch", "store-digest", "stores/resolve");
    if (name === "path" && this.state.selected === "crafts/assets/fetch" && this.state.readableMethods.has("crafts/fetch")) {
      add("Fetch asset paths", "Fetch", "paths", "crafts/assets/fetch");
    }
    if (name === "revision.document" && this.state.selected === "crafts/update"
        && this.state.readableMethods.has("crafts/assets/fetch") && this.state.readableMethods.has("stores/resolve")) {
      add("Fetch default revision files", "Fetch", "update-files", "crafts/fetch");
    }
    if (name === "by") {
      add("Fetch publisher history", "History", "publisher", "crafts/fetch");
    }
    return actions;
  };

  fetchIcon = (kind) => {
    const svg = this.document.createElementNS("http://www.w3.org/2000/svg", "svg");
    for (const [key, value] of Object.entries({viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "1.75", "stroke-linecap": "round", "aria-hidden": "true"})) svg.setAttribute(key, value);
    const shape = this.document.createElementNS("http://www.w3.org/2000/svg", "path");
    shape.setAttribute("d", kind === "search"
      ? "M21 21l-5-5M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Z"
      : "M6 18a4 4 0 0 1-.88-7.9 7 7 0 0 1 13.6-1.6A5 5 0 0 1 20 18M12 12v10m-4-4 4 4 4-4");
    svg.append(shape);
    return svg;
  };

  lookupControl = (path) => {
    const actions = this.lookupActionsFor(path);
    if (!actions.length) return null;
    const button = this.document.createElement("button");
    button.type = "button";
    button.className = "lookup-icon request-icon";
    button.title = path.at(-1) === "by" ? "Fetch publisher options" : actions[0].label;
    if (Number.isInteger(path[0])) button.title += ` for request ${path[0] + 1}`;
    button.setAttribute("aria-label", button.title);
    button.setAttribute("aria-haspopup", "dialog");
    button.setAttribute("aria-controls", "request-lookups");
    button.setAttribute("aria-expanded", "false");
    button.append(this.fetchIcon("search"));
    button.addEventListener("click", () => {
      if (this.lookupAnchor === button && !this.ui.lookupNode.hidden) this.closeLookup();
      else this.openLookup(path, button);
    });
    return button;
  };

  closeLookup = (restoreFocus = true) => {
    ++this.lookupGeneration;
    this.ui.lookupNode.hidden = true;
    this.lookupAnchor?.setAttribute("aria-expanded", "false");
    if (restoreFocus && this.lookupAnchor?.isConnected) this.lookupAnchor.focus();
    this.lookupAnchor = null;
    this.lookupEntry = null;
    this.lookupFetching = false;
    this.ui.lookupValues.replaceChildren();
    this.ui.lookupActions.replaceChildren();
    this.ui.lookupStore.hidden = true;
    this.ui.lookupStore.required = false;
    this.ui.lookupQuery.hidden = true;
    this.ui.lookupQuery.value = "";
    this.ui.lookupValues.setAttribute("aria-description", "");
    this.ui.lookupStatus.textContent = "";
  };

  openRequestPanel = (title, anchor) => {
    if (this.lookupAnchor === anchor && !this.ui.lookupNode.hidden) { this.closeLookup(); return false; }
    this.closeLookup(false);
    this.lookupAnchor = anchor;
    anchor.setAttribute("aria-expanded", "true");
    this.document.getElementById("lookup-title").textContent = title;
    this.ui.lookupNode.hidden = false;
    return true;
  };

  openFieldChoices = (field, anchor, options, apply, current) => {
    if (!field.adding && options[0]?.arrayChoices) {
      this.openArrayChoices(anchor, options[0], apply, current);
      return;
    }
    if (!this.openRequestPanel(field.adding ? "Add field" : this.view.fieldLabel(field.path.at(-1)), anchor)) return;
    const generation = this.lookupGeneration;
    const value = field.path.reduce((value, key) => value?.[key], this.draft.requestParams());
    this.showValueChoices(options.map(option => ({value: option, code: true,
      label: field.adding ? option.path.at(-1) : JSON.stringify(option.value),
      help: field.adding ? option.help : "",
      current: !field.adding && JSON.stringify(option.value) === JSON.stringify(value),
    })), option => {
      if (option.arrayChoices && option.arrayChoices.defaultValue === undefined) {
        this.openArrayChoices(anchor, option, apply, current);
        return false;
      }
      apply(option.arrayChoices ? {...option, value: option.arrayChoices.defaultValue} : option);
    }, () => generation === this.lookupGeneration && current());
    this.ui.lookupQuery.hidden = false;
    this.ui.lookupQuery.placeholder = field.adding ? "Search fields…" : "Search values…";
    this.positionLookup();
    this.ui.lookupValues.firstChild?.focus();
  };

  openArrayChoices = (anchor, option, apply, current) => {
    if (!this.openRequestPanel(this.view.fieldLabel(option.path.at(-1)), anchor)) return;
    const {items, min, max, unique, defaultValue, optional} = option.arrayChoices;
    const value = option.path.reduce((value, key) => value?.[key], this.draft.requestParams());
    const sameValue = (left, right) => JSON.stringify(left) === JSON.stringify(right);
    const initial = value === undefined ? defaultValue : value;
    let selected = Array.isArray(initial) ? initial.filter((item, index) =>
      items.some(choice => sameValue(choice, item)) &&
      (!unique || initial.findIndex(choice => sameValue(choice, item)) === index)) : [];
    const commit = value => {
      if (!current()) { this.closeLookup(); return; }
      this.closeLookup(false);
      apply({...option, value});
    };
    if (defaultValue !== undefined || optional) {
      const reset = this.view.textNode("button", defaultValue === undefined ? "Omit field" : "Use default");
      reset.type = "button";
      reset.addEventListener("click", () => commit(defaultValue));
      this.ui.lookupActions.append(reset);
    }
    const confirm = this.view.textNode("button", "Apply");
    confirm.type = "button";
    confirm.addEventListener("click", () => commit(selected));
    this.ui.lookupActions.append(confirm);
    const inputs = [];
    for (const item of items) {
      const label = this.document.createElement("label");
      const input = this.document.createElement("input");
      input.type = "checkbox";
      input.addEventListener("change", () => {
        selected = input.checked ? [...selected, item] : selected.filter(choice => !sameValue(choice, item));
        update();
        this.positionLookup();
      });
      label.append(input, this.view.textNode("code", JSON.stringify(item)));
      this.ui.lookupValues.append(label);
      inputs.push({input, item});
    }
    const update = () => {
      for (const {input, item} of inputs) {
        input.checked = selected.some(choice => sameValue(choice, item));
        input.disabled = !input.checked && selected.length >= max;
      }
      confirm.disabled = (selected.length > 0 && selected.length < min) || selected.length > max;
      this.ui.lookupStatus.textContent = selected.length < min
        ? `Select at least ${min} ${min === 1 ? "value" : "values"} before sending.` : "";
    };
    update();
    this.positionLookup();
    this.ui.lookupValues.querySelector("input:not(:disabled)")?.focus();
  };

  positionLookup = () => {
    if (this.ui.lookupNode.hidden || !this.lookupAnchor) return;
    if (!this.lookupAnchor.isConnected) { this.closeLookup(false); return; }
    const rect = this.lookupAnchor.getBoundingClientRect();
    const popup = this.ui.lookupNode.getBoundingClientRect();
    const viewport = this.document.defaultView;
    const width = this.document.documentElement.clientWidth || viewport.innerWidth;
    const height = this.document.documentElement.clientHeight || viewport.innerHeight;
    this.ui.lookupNode.style.left = `${Math.max(8, Math.min(rect.left, width - popup.width - 8))}px`;
    const top = rect.bottom + 6 + popup.height > height && rect.top > popup.height + 6 ? rect.top - popup.height - 6 : rect.bottom + 6;
    this.ui.lookupNode.style.top = `${Math.max(8, Math.min(top, height - popup.height - 8))}px`;
  };

  openLookup = (path, anchor) => {
    const actions = this.lookupActionsFor(path);
    if (!actions.length) return;
    let params;
    try { params = this.draft.requestItem(path); } catch { return; }
    const title = actions.some(action => action.kind === "update-files") ? "Craft Document"
      : path.at(-1) === "path" ? "File path" : this.view.fieldLabel(path.at(-1));
    if (!this.openRequestPanel(title, anchor)) return;
    for (const action of actions) {
      const button = this.view.textNode("button", action.text);
      button.type = "button";
      button.className = "lookup-action";
      button.dataset.kind = action.kind;
      button.setAttribute("aria-label", action.label);
      button.title = `Call backend: ${action.label.toLowerCase()}`;
      button.append(this.fetchIcon("download"));
      button.addEventListener("click", () => { void this.lookupValuesFor(action.kind, path); });
      this.ui.lookupActions.append(button);
    }
    this.ui.lookupStore.value = params["store_uri"] || params["store_uris"]?.[0]
      || (typeof params["craft_uri"] === "string" ? params["craft_uri"].split("#")[0] : "");
    this.ui.lookupQuery.value = "";
    this.ui.lookupQuery.hidden = true;
    this.ui.lookupStore.required = actions.some(action => action.kind === "craft");
    this.ui.lookupStore.hidden = !this.ui.lookupStore.required;
    const cached = this.lookupCache.get(JSON.stringify([this.state.selected, path]));
    if (cached && actions.some(action => action.kind === cached.kind) && cached.context === this.lookupContext(cached.kind, params)) {
      this.ui.lookupStore.value = cached.store;
      this.ui.lookupQuery.value = cached.query;
      this.showLookupResult(cached, path);
    }
    this.updateLookupActions();
    this.ui.lookupNode.hidden = false;
    this.positionLookup();
    (this.ui.lookupStore.hidden ? this.ui.lookupActions.children[0] : this.ui.lookupStore).focus();
  };
}
