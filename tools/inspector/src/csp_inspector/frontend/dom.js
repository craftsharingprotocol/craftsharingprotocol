const AUTO_OPEN_LIMIT = 100;

export class InspectorView {
  constructor({document}) {
    Object.assign(this, {document});
  }

  formatDuration = (milliseconds) => {
    return milliseconds < 1000 ? `${Math.round(milliseconds)} ms` : `${(milliseconds / 1000).toFixed(1)} s`;
  };

  formatSize = (bytes) => {
    if (bytes < 1000) return `${bytes} B`;
    if (bytes < 1000000) return `${(bytes / 1000).toFixed(1)} kB`;
    return `${(bytes / 1000000).toFixed(1)} MB`;
  };

  textNode = (tag, text) => {
    const node = this.document.createElement(tag);
    node.textContent = text;
    return node;
  };

  jsonNode = (value, key = null, expanded = true, depth = Infinity) => {
    const label = key === null ? "" : `${JSON.stringify(key)}: `;
    if (value !== null && typeof value === "object") {
      const details = this.document.createElement("details");
      const summary = this.document.createElement("summary");
      const count = Array.isArray(value) ? value.length : Object.keys(value).length;
      const name = this.document.createElement("span");
      name.className = "json-key";
      name.textContent = label;
      const shape = this.document.createElement("span");
      shape.className = "json-count";
      shape.textContent = `${Array.isArray(value) ? "[" : "{"} ${count} ${count === 1 ? "entry" : "entries"} ${Array.isArray(value) ? "]" : "}"}`;
      summary.append(name, shape);
      details.append(summary);
      let rendered = false;
      const populate = () => {
        if (!details.open || rendered) return;
        rendered = true;
        const children = this.document.createElement("div");
        children.className = "json-children";
        const entries = Array.isArray(value) ? value.map((item, index) => [index, item]) : Object.entries(value);
        for (const [name, item] of entries) children.append(this.jsonNode(item, name, true, depth - 1));
        details.append(children);
      };
      details.addEventListener("toggle", populate);
      details.open = expanded && depth > 0 && count <= AUTO_OPEN_LIMIT;
      if (details.open) populate();
      return details;
    }
    if (typeof value === "string" && value.length > 180) {
      const details = this.document.createElement("details");
      details.className = "json-long-string";
      const summary = this.document.createElement("summary");
      const name = this.document.createElement("span");
      name.className = "json-key";
      name.textContent = label;
      const excerpt = `${JSON.stringify(value.slice(0, 90))}… (${value.length} characters)`;
      const preview = this.textNode("span", excerpt);
      preview.className = "json-string";
      summary.append(name, preview);
      details.append(summary);
      details.addEventListener("toggle", () => {
        if (!details.open || summary.nextElementSibling) return;
        const content = this.textNode("div", JSON.stringify(value));
        content.className = "json-leaf json-string";
        details.append(content);
      });
      return details;
    }
    const row = this.document.createElement("div");
    row.className = "json-leaf";
    const name = this.document.createElement("span");
    name.className = "json-key";
    name.textContent = label;
    const content = this.document.createElement("span");
    content.className = `json-${value === null ? "null" : typeof value}`;
    content.textContent = JSON.stringify(value);
    row.append(name, content);
    return row;
  };

  fieldLabel = (name) => {
    if (/^(sha256:|craft_[a-z0-9]{26}$)|:\/\//.test(name)) return name;
    const label = name.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[-_.]/g, " ")
      .replace(/\bopenrpc\b/gi, "OpenRPC").replace(/\bjsonrpc\b/gi, "JSON-RPC")
      .replace(/\b(csp|sdk|uri|url|id|rpc|usd)(s?)\b/gi, (_, acronym, plural) => acronym.toUpperCase() + plural.toLowerCase());
    return label.replace(/(^|\s)\S/g, word => word.toUpperCase());
  };

  valueNode = (value) => {
    if (value !== null && typeof value === "object") {
      const entries = Object.entries(value);
      const group = this.document.createElement("details");
      group.className = "detail-group";
      const noun = Array.isArray(value) ? "item" : "field";
      group.append(this.textNode("summary", `${entries.length} ${noun}${entries.length === 1 ? "" : "s"}`));
      let rendered = false;
      const populate = () => {
        if (!group.open || rendered) return;
        rendered = true;
        const fields = this.document.createElement("dl");
        fields.className = "detail-grid";
        for (const [name, item] of entries) {
          const field = this.document.createElement("dd");
          field.className = "detail-value";
          field.append(this.valueNode(item));
          fields.append(this.textNode("dt", Array.isArray(value) ? `Item ${Number(name) + 1}` : this.fieldLabel(name)), field);
        }
        group.append(fields);
      };
      group.addEventListener("toggle", populate);
      group.open = entries.length <= AUTO_OPEN_LIMIT;
      populate();
      return group;
    }
    const content = this.textNode("span", value === null ? "Not provided" : typeof value === "boolean" ? (value ? "Yes" : "No") : String(value));
    content.className = `detail-scalar detail-${value === null ? "empty" : typeof value}`;
    if (typeof value !== "string" || value.length <= 180) return content;
    const group = this.document.createElement("details");
    group.className = "detail-group detail-long";
    group.append(this.textNode("summary", `${value.slice(0, 90)}… (${value.length} characters)`), content);
    return group;
  };
}
