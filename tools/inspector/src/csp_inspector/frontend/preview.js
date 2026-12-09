import {publicationParams} from "./draft.js";

export class RequestPreview {
  constructor({ui, state, view, showResponseExample}) {
    Object.assign(this, {ui, state, view, showResponseExample});
    for (const node of this.ui.displayModeNodes) node.addEventListener("change", this.showMode);
  }

  showMode = () => {
    const mode = this.ui.displayModeNodes.find(node => node.checked).value;
    this.ui.previewNode.hidden = mode === "summary";
    this.ui.previewJsonNode.hidden = mode === "raw";
    this.ui.previewRawNode.hidden = mode !== "raw";
    this.ui.responseNode.hidden = mode !== "summary";
    this.ui.jsonResponseNode.hidden = mode !== "json";
    this.ui.rawResponseNode.hidden = mode !== "raw";
    this.updateRequestPreview();
  };

  requestDraft = () => {
    return JSON.stringify([this.state.selected, this.state.fileDraft ? {...this.state.fileDraft.params, files: this.state.fileDraft.files} : this.ui.paramsNode.value]);
  };

  updateRequestPreview = () => {
    const draft = this.requestDraft();
    if (this.state.stdioUserDraft !== draft) this.ui.stdioUserNode.hidden = true;
    const capture = this.state.displayedRequest?.draft === draft ? this.state.displayedRequest : null;
    this.ui.requestStateNode.textContent = capture?.state || "Preview";
    this.ui.previewNoteNode.hidden = true;
    let batch = false;
    try {
      if (!this.state.selected) throw new Error("Select a method to preview its request.");
      if (capture?.raw) {
        this.ui.previewRawNode.textContent = capture.raw;
        this.ui.previewJsonNode.replaceChildren(this.view.jsonNode(JSON.parse(capture.raw)));
        return;
      }
      const params = this.state.fileDraft ? publicationParams(this.state.fileDraft.params, this.state.fileDraft.files, this.state.filenames.craftDocument)
        : JSON.parse(this.ui.paramsNode.value);
      if (!params || typeof params !== "object" || (Array.isArray(params) &&
          (!params.length || params.some(item => !item || Array.isArray(item) || typeof item !== "object")))) {
        throw new Error("Invalid parameters");
      }
      const call = (params, id) => ({jsonrpc: "2.0", id, method: this.state.selected, params});
      const preview = Array.isArray(params) ? params.map((item, index) => call(item, index)) : call(params, "<assigned on Send>");
      batch = Array.isArray(preview);
      const notes = [
        ...(capture?.state === "Not sent" ? ["No complete request sent."] : []),
        ...(capture?.state === "Unknown" ? ["Request capture unavailable. Sending may have occurred."] : []),
      ];
      this.ui.previewNoteNode.textContent = notes.join(" ");
      this.ui.previewNoteNode.hidden = !notes.length;
      this.ui.previewRawNode.textContent = JSON.stringify(preview, null, 2);
      this.ui.previewJsonNode.replaceChildren(this.view.jsonNode(preview));
    } catch {
      const message = this.state.selected ? "Complete valid JSON to preview the request." : "Select a method to preview its request.";
      this.ui.previewRawNode.textContent = message;
      this.ui.previewJsonNode.textContent = message;
    }
    this.showResponseExample(batch);
  };
}
