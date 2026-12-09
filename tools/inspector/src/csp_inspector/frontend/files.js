import {publicationParams} from "./draft.js";

export class FileEditor {
  identityGeneration = 0;
  #preferJson = false;

  constructor({document, state, ui, preview, view, lookups, editor, api, draft}) {
    Object.assign(this, {document, state, ui, preview, view, lookups, editor, api, draft});
    this.ui.jsonEditorNode.addEventListener("change", this.changeEditor);
    this.ui.filePath.addEventListener("input", this.saveFile);
    this.ui.fileContent.addEventListener("input", this.saveFile);
    this.ui.fileEncoding.addEventListener("change", () => {
      const file = this.state.fileDraft.files[this.state.fileIndex];
      const previous = "base64" in file ? "base64" : "text";
      try {
        const converted = previous === "base64"
          ? new TextDecoder("utf-8", {fatal: true, ignoreBOM: true}).decode(Uint8Array.from(atob(file.base64), char => char.charCodeAt(0)))
          : this.bytesBase64(new TextEncoder().encode(file.text));
        this.draft.setFile(file.path, this.ui.fileEncoding.value, converted);
        this.ui.fileContent.value = converted;
        this.syncFileEditor();
        this.preview.updateRequestPreview();
        this.ui.fileStatus.textContent = "";
      } catch (error) {
        this.ui.fileEncoding.value = previous;
        this.ui.fileStatus.textContent = `Cannot convert encoding: ${error.message}`;
      }
    });
    this.document.getElementById("add-file").addEventListener("click", () => {
      this.draft.addFile();
      this.showFiles();
    });
    this.document.getElementById("remove-file").addEventListener("click", () => {
      this.draft.removeFile();
      this.showFiles();
    });
    this.document.getElementById("upload-files").addEventListener("change", async (event) => {
      if (this.state.uploading) {
        this.ui.fileStatus.textContent = "Wait for the current upload to finish.";
        event.target.value = "";
        return;
      }
      const draft = this.state.fileDraft;
      const method = this.state.selected;
      const uploads = Array.from(event.target.files);
      this.state.uploading = true;
      try {
        if (this.state.maxFileBytes && uploads.reduce((size, file) => size + file.size, 0) > this.state.maxFileBytes) throw new Error("Uploads exceed the Craft bundle size limit.");
        const additions = [];
        for (const file of uploads) {
          const path = [this.state.filenames.craftDocument, this.state.filenames.craftManifest].includes(file.name) ? file.name : `assets/${file.name}`;
          if (path === this.state.filenames.craftManifest) throw new Error(`The manifest is generated. Upload ${this.state.filenames.craftDocument} and assets instead.`);
          additions.push({path, base64: this.bytesBase64(new Uint8Array(await file.arrayBuffer()))});
        }
        if (this.draft.applyUploads(method, draft, additions)) {
          this.showFiles();
          this.ui.fileStatus.textContent = "";
        }
      } catch (error) {
        if (this.state.fileDraft === draft) this.ui.fileStatus.textContent = error.message;
        else if (this.state.drafts.get(method)?.fileDraft === draft) this.state.drafts.get(method).fileStatus = error.message;
      } finally {
        this.state.uploading = false;
        event.target.value = "";
      }
    });
  }

  hasFileEditor = () => ["crafts/publish", "crafts/update"].includes(this.state.selected);

  showEditor = (saved) => {
    const available = this.hasFileEditor();
    this.ui.jsonEditorNode.closest("label").hidden = !available;
    this.closeFiles();
    if (!available) return;
    if (this.#preferJson) {
      if (saved?.fileDraft) this.writeJson(saved.fileDraft);
    } else {
      this.openFiles(saved?.fileDraft ? saved : null);
    }
    this.ui.jsonEditorNode.checked = !this.state.fileDraft;
  };

  changeEditor = async () => {
    const checkbox = this.ui.jsonEditorNode;
    const fileDraft = this.state.fileDraft;
    if (checkbox.checked && fileDraft) {
      while (this.identityPending) {
        await this.identityPending;
        if (!checkbox.checked || this.state.fileDraft !== fileDraft) return;
      }
      if (this.state.uploading || this.state.preparing) {
        checkbox.checked = false;
        this.ui.fileStatus.textContent = "Wait for file preparation or uploads to finish.";
        return;
      }
      try { this.writeJson(fileDraft); }
      catch (error) {
        checkbox.checked = false;
        this.ui.fileStatus.textContent = error.message;
        return;
      }
      this.closeFiles();
    } else if (!checkbox.checked && !fileDraft) {
      this.openFiles();
      if (!this.state.fileDraft) {
        checkbox.checked = true;
        return;
      }
      if (this.ui.statusNode.textContent.startsWith("Cannot edit files:")) this.ui.statusNode.textContent = "Ready";
    }
    this.#preferJson = checkbox.checked;
    this.lookups.closeLookup(false);
    this.editor.showSearchOptions();
    this.preview.updateRequestPreview();
  };

  writeJson = ({params, files}) => {
    this.ui.paramsNode.value = JSON.stringify(publicationParams(params, files, this.state.filenames.craftDocument), null, 2);
  };

  closeFiles = () => {
    this.draft.closeFiles();
    this.ui.fileEditor.hidden = true;
    this.ui.paramsNode.readOnly = false;
    this.ui.paramsNode.hidden = false;
  };

  showFiles = () => {
    this.ui.fileList.replaceChildren();
    for (const [index, file] of this.state.fileDraft.files.entries()) {
      const option = this.view.textNode("button", file.path);
      option.type = "button";
      option.setAttribute("aria-pressed", String(index === this.state.fileIndex));
      option.addEventListener("click", () => { this.state.fileIndex = index; this.showFiles(); });
      this.ui.fileList.append(option);
    }
    const file = this.state.fileDraft.files[this.state.fileIndex];
    this.ui.filePath.value = file?.path || "";
    this.ui.fileEncoding.value = file && "base64" in file ? "base64" : "text";
    this.ui.fileContent.value = file?.[this.ui.fileEncoding.value] ?? "";
    this.syncFileEditor();
    for (const node of [this.ui.filePath, this.ui.fileEncoding, this.ui.fileContent, this.document.getElementById("remove-file")]) node.disabled = !file;
    this.preview.updateRequestPreview();
  };

  saveFile = () => {
    const file = this.state.fileDraft?.files[this.state.fileIndex];
    if (!file) return;
    this.draft.setFile(this.ui.filePath.value, this.ui.fileEncoding.value, this.ui.fileContent.value);
    this.ui.fileList.children[this.state.fileIndex].textContent = file.path;
    this.syncFileEditor();
    this.preview.updateRequestPreview();
  };

  syncFileEditor = () => {
    if (typeof window !== "undefined" && window.yamlEditor) {
      window.yamlEditor.show(this.ui.filePath.value, this.ui.fileEncoding.value, this.ui.fileContent.value);
    }
  };

  publishIdentity = (uriInput) => {
    const group = this.document.createElement("div");
    group.className = "publish-identity";
    const inputs = ["Store URI", "Craft ID"].map(name => {
      const label = this.view.textNode("label", name);
      const input = this.document.createElement("input");
      input.spellcheck = false;
      label.append(input);
      group.append(label);
      return input;
    });
    const [store, id] = inputs;
    const sync = () => { [store.value, id.value] = [uriInput.value.split("#")[0], uriInput.value.split("#")[1] || ""]; };
    sync();
    uriInput.addEventListener("input", sync);
    for (const input of inputs) input.addEventListener("input", () => {
      uriInput.value = `${store.value}#${id.value}`;
      this.draft.setRequestValue(["craft_uri"], uriInput.value, {notify: false});
      this.preview.updateRequestPreview();
    });
    const generate = this.document.createElement("button");
    generate.type = "button";
    generate.className = "lookup-icon request-icon";
    generate.setAttribute("aria-label", "Generate another Craft ID");
    generate.title = "Generate another Craft ID";
    const icon = this.document.createElementNS("http://www.w3.org/2000/svg", "svg");
    for (const [key, value] of Object.entries({viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "1.75", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true"})) icon.setAttribute(key, value);
    const path = this.document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "M20 7v5h-5M4 17v-5h5M6.1 6.1A8 8 0 0 1 20 12M4 12a8 8 0 0 0 13.9 5.9");
    icon.append(path);
    generate.append(icon);
    const update = async (random) => {
      const generation = ++this.identityGeneration;
      const draft = this.state.fileDraft;
      const uri = draft.params["craft_uri"];
      const metadata = draft.files.find(file => file.path === this.state.filenames.craftDocument);
      const snapshot = JSON.stringify(metadata);
      const current = () => generation === this.identityGeneration && this.state.fileDraft === draft && draft.params["craft_uri"] === uri &&
        draft.files.find(file => file.path === this.state.filenames.craftDocument) === metadata && JSON.stringify(metadata) === snapshot;
      generate.disabled = random;
      try {
        const response = await this.api.post("/api/craft_id", {
          ...(!random ? {"craft_id": id.value} : {}),
          ...(metadata ? {metadata: Object.fromEntries(Object.entries(metadata).filter(([key]) => key !== "path"))} : {}),
        });
        const body = await response.json();
        if (!response.ok) throw new Error(body.inspector_error?.message || "Cannot generate a Craft ID.");
        if (!current()) return;
        if (metadata) {
          delete metadata.text;
          delete metadata.base64;
          Object.assign(metadata, body.metadata);
        }
        uriInput.value = `${store.value}#${body["craft_id"]}`;
        this.draft.setRequestValue(["craft_uri"], uriInput.value, {notify: false});
        sync();
        if (metadata && draft.files[this.state.fileIndex] === metadata) this.showFiles();
        else this.preview.updateRequestPreview();
        this.ui.fileStatus.textContent = "";
      } catch (error) {
        if (current()) this.ui.fileStatus.textContent = error.message;
      } finally { if (generation === this.identityGeneration) generate.disabled = false; }
    };
    const synchronize = (random = false) => {
      const pending = update(random);
      this.identityPending = pending;
      return pending.finally(() => { if (this.identityPending === pending) this.identityPending = null; });
    };
    generate.addEventListener("click", () => synchronize(true));
    for (const input of [id, uriInput]) input.addEventListener("change", () => synchronize());
    const controls = this.document.createElement("div");
    controls.className = "identity-actions";
    controls.append(group.lastChild, generate);
    group.append(controls);
    return group;
  };

  openFiles = (saved = null) => {
    try {
      this.draft.openFiles(saved);
      const params = this.state.fileDraft.params;
      const fields = this.document.getElementById("request-fields");
      fields.replaceChildren();
      for (const [key, value] of Object.entries(params)) {
        const label = this.view.textNode("label", this.view.fieldLabel(key));
        const field = this.document.createElement("div");
        field.className = "request-field";
        const input = this.document.createElement("input");
        input.value = value;
        input.spellcheck = false;
        input.addEventListener("input", () => { this.draft.setRequestValue([key], input.value, {notify: false}); this.preview.updateRequestPreview(); });
        if (this.state.selected === "crafts/publish" && key === "craft_uri") fields.append(this.publishIdentity(input));
        label.append(input);
        field.append(label);
        const lookup = this.lookups.lookupControl([key]);
        if (lookup) field.append(lookup);
        fields.append(field);
      }
      const loader = this.document.getElementById("load-files-control");
      loader.replaceChildren();
      const load = this.lookups.lookupControl(["revision", "document"]);
      if (load) loader.append(load);
      this.ui.fileStatus.textContent = "";
      this.ui.fileEditor.hidden = false;
      this.ui.paramsNode.readOnly = true;
      this.ui.paramsNode.hidden = true;
      this.showFiles();
    } catch (error) {
      this.ui.statusNode.textContent = `Cannot edit files: ${error.message}`;
    }
  };

  bytesBase64 = (bytes) => {
    let binary = "";
    for (let offset = 0; offset < bytes.length; offset += 8192) binary += String.fromCharCode(...bytes.subarray(offset, offset + 8192));
    return btoa(binary);
  };

  prepareFiles = async (jsonParams) => {
    const {fileDraft: draft, selected: method, exampleGeneration} = this.state;
    const current = () => this.state.fileDraft === draft && this.state.selected === method &&
      this.state.exampleGeneration === exampleGeneration;
    const status = draft ? this.ui.fileStatus : this.ui.statusNode;
    const snapshot = () => draft ? JSON.stringify(draft) : this.ui.paramsNode.value;
    while (draft && this.identityPending) {
      await this.identityPending;
      if (!current()) return null;
    }
    if (this.state.preparing) return null;
    if (this.state.uploading) {
      status.textContent = "Upload in progress…";
      return null;
    }
    const params = draft?.params ?? jsonParams;
    const submitted = snapshot();
    this.state.preparing = true;
    try {
      const response = await this.api.post("/api/prepare", {files: draft?.files ?? this.draft.publicationFiles(params),
        ...(method === "crafts/publish" ? {"craft_id": params["craft_uri"]?.split("#")[1] || ""} : {})});
      const prepared = await response.json();
      if (!current()) return null;
      if (this.state.uploading || snapshot() !== submitted) throw new Error("Files changed. Send again to use the latest edits.");
      if (!response.ok) throw new Error(prepared.inspector_error?.message || "File preparation failed");
      const {revision, ...fields} = params;
      const result = {...fields, ...prepared};
      if (draft) this.ui.paramsNode.value = JSON.stringify(result, null, 2);
      if (draft && method === "crafts/publish") {
        draft.files = this.draft.publicationFiles(result);
        if (draft.files[this.state.fileIndex]?.path === this.state.filenames.craftDocument) this.showFiles();
      }
      status.textContent = "";
      return result;
    } catch (error) {
      if (current()) status.textContent = error.message;
      return null;
    } finally {
      this.state.preparing = false;
    }
  };
}
