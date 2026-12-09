export function publicationParams(params, files, documentPath) {
  const {revision, ...other} = params;
  const paths = new Set();
  const payloads = [];
  let document;
  for (const {path, ...entry} of files) {
    if (paths.has(path)) throw new Error("Each file path must be unique.");
    paths.add(path);
    if (path === documentPath) {
      document = entry.text ?? new TextDecoder("utf-8", {fatal: true, ignoreBOM: true})
        .decode(Uint8Array.from(atob(entry.base64), char => char.charCodeAt(0)));
    } else payloads.push([path, entry]);
  }
  return {...other, revision: {...(document !== undefined ? {document} : {}),
    ...(payloads.length ? {assets: Object.fromEntries(payloads)} : {})}};
}

export class RequestDraft {
  constructor({state, ui, onChange}) {
    Object.assign(this, {state, ui, onChange});
  }

  requestParams = (text) => {
    return text === undefined && this.state.fileDraft ? this.state.fileDraft.params : this.sendParams(text);
  };

  requestItem = (path, text) => {
    const params = this.requestParams(text);
    if (!Array.isArray(params)) return params;
    if (!Number.isInteger(path[0]) || !params[path[0]]) throw new Error("Choose a request in the batch.");
    return params[path[0]];
  };

  setRequestValue = (path, value, {notify = true} = {}) => {
    if (path.some(key => ["__proto__", "prototype", "constructor"].includes(key))) return;
    const params = this.requestParams();
    let object = params;
    for (const key of path.slice(0, -1)) object = object[key] ??= {};
    if (value === undefined) delete object[path.at(-1)];
    else object[path.at(-1)] = value;
    if (!this.state.fileDraft) this.ui.paramsNode.value = JSON.stringify(params, null, 2);
    if (notify) this.onChange();
  };

  sendParams = (text = this.ui.paramsNode.value) => {
    const params = JSON.parse(text);
    if (!params || typeof params !== "object" || (Array.isArray(params) &&
        (!params.length || params.some(item => !item || Array.isArray(item) || typeof item !== "object")))) {
      throw new Error("Expected a parameter object or a nonempty array of parameter objects");
    }
    return params;
  };

  publicationFiles = (params) => {
    const revision = params?.revision;
    if (typeof revision?.document !== "string" ||
        (Object.hasOwn(revision, "assets") && (!revision.assets || typeof revision.assets !== "object" || Array.isArray(revision.assets)))) {
      throw new Error("Expected a Craft document and optional assets in a parameter object.");
    }
    const files = [{path: this.state.filenames.craftDocument, text: revision.document},
      ...Object.entries(revision.assets ?? {}).map(([path, asset]) => ({...asset, path}))];
    const keys = ["path", "text", "base64", "media_type", "executable"];
    if (files.some(file => !file || typeof file.path !== "string" ||
        Object.keys(file).some(key => !keys.includes(key)) ||
        Object.hasOwn(file, "text") === Object.hasOwn(file, "base64") ||
        typeof (file.text ?? file.base64) !== "string" ||
        (Object.hasOwn(file, "media_type") && typeof file.media_type !== "string") ||
        (Object.hasOwn(file, "executable") && typeof file.executable !== "boolean"))) {
      throw new Error("Expected a path, one text or base64 string, and valid file metadata.");
    }
    if (files.some(file => file.path === this.state.filenames.craftManifest)) throw new Error("Publication generates the manifest.");
    return files;
  };

  openFiles = (saved = null) => {
    if (saved) {
      this.state.fileDraft = saved.fileDraft;
      this.state.fileIndex = saved.fileIndex;
      return;
    }
    const params = JSON.parse(this.ui.paramsNode.value);
    const files = this.publicationFiles(params);
    const {revision, ...fields} = params;
    this.state.fileDraft = {params: fields, files};
    this.state.fileIndex = Math.max(0, this.state.fileDraft.files.findIndex(file => file.path === this.state.filenames.craftDocument));
  };

  closeFiles = () => {
    this.state.fileDraft = null;
  };

  replaceFiles = ({revision}) => {
    const params = this.requestParams();
    const fileView = Boolean(this.state.fileDraft);
    this.ui.paramsNode.value = JSON.stringify({...params, revision}, null, 2);
    if (fileView) this.openFiles();
    this.onChange();
  };

  setFile = (path, encoding, content) => {
    const file = this.state.fileDraft?.files[this.state.fileIndex];
    if (!file) return;
    file.path = path;
    delete file[encoding === "text" ? "base64" : "text"];
    file[encoding] = content;
  };

  addFile = () => {
    this.state.fileIndex = this.state.fileDraft.files.length;
    this.state.fileDraft.files.push({path: "references/new-file.md", text: ""});
  };

  removeFile = () => {
    this.state.fileDraft.files.splice(this.state.fileIndex, 1);
    this.state.fileIndex = Math.max(0, this.state.fileIndex - 1);
  };

  applyUploads = (method, original, additions) => {
    const saved = this.state.drafts.get(method);
    if (this.state.fileDraft !== original && saved?.fileDraft !== original) return false;
    for (const file of additions) {
      const existing = original.files.findIndex(entry => entry.path === file.path);
      if (existing >= 0) original.files[existing] = file;
      else original.files.push(file);
    }
    const index = Math.max(0, original.files.length - 1);
    if (this.state.fileDraft === original) {
      this.state.fileIndex = index;
      return true;
    }
    saved.fileIndex = index;
    saved.fileStatus = "";
    return false;
  };

  save = () => {
    this.state.drafts.set(this.state.selected, {params: this.ui.paramsNode.value, fileDraft: this.state.fileDraft,
      fileIndex: this.state.fileIndex, fileStatus: this.ui.fileStatus.textContent});
  };

  select = (method, reset, params) => {
    if (this.state.selected && method !== this.state.selected) this.save();
    if (reset) this.state.drafts.delete(method);
    this.closeFiles();
    this.state.selected = method;
    const saved = this.state.drafts.get(method);
    this.ui.paramsNode.value = saved ? saved.params : JSON.stringify(params ?? this.state.examples[method] ?? {}, null, 2);
    return saved;
  };
}
