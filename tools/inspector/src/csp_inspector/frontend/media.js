export class MediaPreviews {
  constructor({document, view, api, state}) {
    Object.assign(this, {document, view, api, state});
    this.mediaUrls = new Set();
    this.mediaGeneration = 0;
  }

  clear = () => {
    this.mediaGeneration++;
    for (const url of this.mediaUrls) this.document.defaultView.URL.revokeObjectURL(url);
    this.mediaUrls.clear();
  };

  preview = (file) => {
    const body = this.document.createElement("div");
    body.className = "file-preview";
    const status = this.view.textNode("p", "Loading preview…");
    status.setAttribute("aria-live", "polite");
    body.append(status);
    if (typeof file["craft_uri"] !== "string") {
      status.textContent = "Preview requires a pinned Craft URI.";
      return body;
    }
    let button;
    const offerPreview = (size) => {
      if (!button) {
        button = this.view.textNode("button", "");
        button.type = "button";
        button.addEventListener("click", () => load(true));
        body.append(button);
      }
      button.textContent = Number.isSafeInteger(size) && size >= 0
        ? `Load preview (${this.view.formatSize(size)})` : "Load preview (size unknown)";
      button.disabled = false;
      button.hidden = false;
      status.hidden = true;
    };
    const load = async (confirm = false) => {
      const generation = this.mediaGeneration;
      if (button) button.disabled = true;
      status.hidden = false;
      status.textContent = "Loading preview…";
      let url;
      try {
        const response = await this.api.post("/api/file-preview", {"craft_uri": file["craft_uri"], path: file.path,
          ...(confirm ? {confirm: true} : {})});
        if (response.status === 413 && !confirm) {
          const {size} = await response.json();
          if (!Number.isSafeInteger(size) || size <= this.state.autoPreviewMaxBytes) throw new Error("Preview size unavailable.");
          offerPreview(size);
          return;
        }
        if (!response.ok) throw new Error((await response.json()).inspector_error?.message || "Preview unavailable.");
        const mime = response.headers.get("Content-Type")?.split(";")[0];
        const kind = Object.hasOwn(this.state.previewTypes, mime) ? this.state.previewTypes[mime] : null;
        if (!["image", "video", "audio", "pdf"].includes(kind)) throw new Error("Preview is not supported for this file type.");
        const blob = await response.blob();
        if (!body.isConnected || generation !== this.mediaGeneration) return;
        url = this.document.defaultView.URL.createObjectURL(blob);
        this.mediaUrls.add(url);
        const media = this.document.createElement(kind === "image" ? "img" : kind === "pdf" ? "iframe" : kind);
        if (kind === "image") media.alt = file.path;
        else if (kind === "pdf") {
          media.title = `PDF preview: ${file.path}`;
          media.referrerPolicy = "no-referrer";
        } else {
          media.controls = true;
          media.preload = "metadata";
          if (kind === "video") media.playsInline = true;
        }
        media.addEventListener("error", () => {
          media.remove();
          this.document.defaultView.URL.revokeObjectURL(url);
          this.mediaUrls.delete(url);
          status.textContent = "This file could not be previewed by your browser.";
          status.hidden = false;
          if (button) { button.hidden = false; button.disabled = false; }
        }, {once: true});
        media.src = url;
        status.hidden = true;
        if (button) button.hidden = true;
        body.append(media);
      } catch (error) {
        if (url) {
          this.document.defaultView.URL.revokeObjectURL(url);
          this.mediaUrls.delete(url);
        }
        status.textContent = error.message;
        if (button) button.disabled = false;
      }
    };
    if (Number.isSafeInteger(file.size) && file.size >= 0 && file.size <= this.state.autoPreviewMaxBytes) {
      const generation = this.mediaGeneration;
      queueMicrotask(() => {
        if (body.isConnected && generation === this.mediaGeneration) void load();
      });
    } else offerPreview(file.size);
    return body;
  };
}
