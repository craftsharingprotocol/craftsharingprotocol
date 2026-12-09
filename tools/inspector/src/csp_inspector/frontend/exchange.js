export class RequestExchange {
  constructor({document, ui, state, files, preview, view, api, response, media, methods, draft}) {
    Object.assign(this, {document, ui, state, files, preview, view, api, response, media, methods, draft});
    this.ui.sendNode.addEventListener("click", async () => {
      let params;
      try {
        params = this.draft.requestParams();
        if (Array.isArray(params) && this.state.writeMethods.has(this.state.selected)) throw new Error("Batch inspection is read only");
      } catch (error) {
        this.ui.statusNode.textContent = `Invalid parameters: ${error.message}`;
        return;
      }
      if (this.state.fileDraft || (this.files.hasFileEditor() && Object.hasOwn(params, "revision"))) {
        params = await this.files.prepareFiles(params);
        if (!params) return;
      }
      const method = this.state.selected;
      const draft = this.preview.requestDraft();
      const mutation = this.state.writeMethods.has(method);
      const recovery = this.state.replayableMethods.has(method)
        ? "Retry with the identical request and the same account."
        : "Review the current state and obtain a fresh decision before sending another request.";
      const uncertain = `The change may or may not have been applied. ${recovery}`;
      if (mutation) {
        const target = ["craft_uri", "store_uri"].find(field => typeof params[field] === "string");
        if (target && this.state.readableMethods.has("auth/whoami")) {
          this.state.exchanging = true;
          this.ui.sendNode.disabled = true;
          this.ui.stdioUserNode.hidden = true;
          try {
            const response = await this.api.post("/api/identity", {[target]: params[target]});
            const {user_uri: userUri} = await response.json();
            if (!response.ok || !userUri) throw new Error("Stdio user unavailable");
            if (this.state.uploading || this.state.preparing || this.preview.requestDraft() !== draft) {
              throw new Error("Request changed. Review it and send again.");
            }
            this.state.stdioUserDraft = draft;
            this.ui.stdioUserNode.textContent = "Stdio user " + userUri;
            this.ui.stdioUserNode.hidden = false;
          } catch (error) {
            this.ui.statusNode.textContent = error.message;
            return;
          } finally {
            this.state.exchanging = false;
            this.ui.sendNode.disabled = false;
          }
        }
        const actor = this.ui.stdioUserNode.hidden ? "Stdio user unavailable" : this.ui.stdioUserNode.textContent;
        if (!window.confirm("Send " + method + "?\n" + actor + "\nThis may change a real store.")) {
          this.ui.statusNode.textContent = "Write canceled";
          return;
        }
      }
      this.state.exchanging = true;
      this.media.clear();
      const capture = {draft, state: "Sending", raw: null};
      this.state.displayedRequest = capture;
      this.ui.responseTitleNode.textContent = "Response";
      this.preview.showMode();
      this.ui.sendNode.disabled = true;
      this.ui.statusNode.textContent = "";
      const started = performance.now();
      this.ui.responseNode.textContent = "Waiting for backend…";
      this.ui.jsonResponseNode.textContent = this.ui.responseNode.textContent;
      this.ui.rawResponseNode.textContent = this.ui.responseNode.textContent;
      const showLoading = () => {
        this.ui.responseTimeNode.textContent = this.view.formatDuration(performance.now() - started);
      };
      this.ui.responseSizeNode.textContent = "";
      showLoading();
      const ticker = setInterval(showLoading, 100);
      let elapsed;
      let sentRequest = false;
      try {
        const response = await this.api.post("/api/exchange", { method, params, ...(mutation ? { confirm: true } : {}) }, {stream: true});
        const exchange = await this.api.readExchange(response, raw => {
          capture.raw = raw;
          capture.state = "Sent";
          this.preview.updateRequestPreview();
          sentRequest = true;
        });
        if (!sentRequest) {
          capture.state = "Not sent";
          this.preview.updateRequestPreview();
        }
        const raw = exchange.response;
        const body = typeof raw === "string" ? JSON.parse(raw) : exchange;
        elapsed = performance.now() - started;
        const local = body.inspector_error;
        this.ui.responseSizeNode.textContent = !local && typeof raw === "string" ? this.view.formatSize(new TextEncoder().encode(raw).length) : "";
        this.ui.rawResponseNode.textContent = local ? "No backend response received." : raw;
        if (local) this.ui.jsonResponseNode.textContent = "No backend response received.";
        else this.ui.jsonResponseNode.replaceChildren(this.view.jsonNode(body));
        try {
          if (Array.isArray(body)) {
            const viewer = this.document.createElement("div");
            for (const entry of body) {
              const card = this.document.createElement("section");
              const input = params[entry.id];
              card.append(this.view.textNode("h3", `Request ${entry.id + 1}${input?.["craft_uri"] ? `: ${input["craft_uri"]}` : ""}`));
              if (entry.error) {
                card.className = "response-error";
                const {name, data, guidance} = this.response.classify(entry.error);
                card.append(this.view.textNode("p", `${name} (${entry.error.code}): ${entry.error.message}`));
                this.response.facts(card, this.response.errorFacts(data));
                card.append(this.view.textNode("p", this.response.guidance(guidance, data?.reason, input, data?.resource?.kind)));
                card.append(this.response.fold(this.view.fieldLabel("error"), body => body.append(this.view.valueNode(entry.error))));
              } else {
                card.append(this.response.renderResult(entry.result, input));
              }
              viewer.append(card);
            }
            this.ui.responseNode.replaceChildren(viewer);
            const failures = body.filter(entry => entry.error).length;
            this.ui.statusNode.textContent = failures ? "Partial results" : "";
          } else if (body.error || local) {
            const error = body.error || local;
            const {name: code, data, guidance} = local ? {name: error.code, data: error.data, guidance: error.code} : this.response.classify(error);
            const retryable = mutation && (local ? error.retryable === true : code === "Unavailable" || error.code === -32603);
            const rejected = mutation && !retryable;
            const card = this.response.cardShell("Result", this.view.fieldLabel(local ? "inspector_error" : "error"));
            card.className += " response-error";
            this.response.facts(card, {Code: local ? error.code : this.response.codeFact(code, error.code), Message: error.message,
              ...this.response.errorFacts(data)});
            card.append(this.view.textNode("p", retryable ? uncertain : this.response.guidance(guidance, data?.reason, params, data?.resource?.kind)));
            if (error.data !== undefined) card.append(this.response.fold(this.view.fieldLabel("data"), body => body.append(this.view.valueNode(error.data))));
            this.ui.responseNode.replaceChildren(card);
            this.ui.statusNode.textContent = retryable ? uncertain : rejected ? "Request rejected" : "Request failed";
          } else {
            this.ui.responseNode.replaceChildren(this.response.renderResult(body.result, params));
            if (mutation) void this.methods.refreshExamples();
            if (["skipped", "errors"].some(field => Array.isArray(body.result?.[field]) && body.result[field].length)) {
              this.ui.statusNode.textContent = "Partial results";
            }
          }
        } catch (error) {
          const failure = this.view.textNode("p", `Inspector response display failed: ${error.message}. Showing backend JSON.`);
          failure.className = "response-error";
          this.ui.responseNode.replaceChildren(failure, this.view.jsonNode(body));
          this.ui.statusNode.textContent = "Showing backend JSON";
        }
      } catch (error) {
        elapsed = performance.now() - started;
        if (!sentRequest) {
          capture.state = "Unknown";
          this.preview.updateRequestPreview();
        }
        const card = this.response.cardShell("Result", "Inspector Error");
        card.className += " response-error";
        this.response.facts(card, {Message: "No response received.", Detail: error.message});
        if (mutation) card.append(this.view.textNode("p", `The response was lost. ${uncertain}`));
        this.ui.responseNode.replaceChildren(card);
        this.ui.jsonResponseNode.textContent = "No backend response received.";
        this.ui.rawResponseNode.textContent = "No backend response received.";
        this.ui.statusNode.textContent = mutation ? uncertain : error.message;
      } finally {
        this.preview.showMode();
        clearInterval(ticker);
        this.ui.responseTimeNode.textContent = this.view.formatDuration(elapsed);
        this.state.exchanging = false;
        this.ui.sendNode.disabled = false;
      }
    });
  }

}
