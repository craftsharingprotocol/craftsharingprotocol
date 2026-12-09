import {responses} from "./response-examples.js";

const parameterGuidance = {
  craft_uri_revision_required: "craft_uri requires a revision. Append @ and craft.revision returned by crafts/fetch.",
  revision_not_allowed: "Use a craft_uri without @sha256:... for this operation.",
  source_revision_required: "Pin source using @sha256: followed by 64 lowercase hexadecimal characters.",
  source_identity_mismatch: "Source must have the same Craft ID as craft_uri.",
  source_store_mismatch: "Source must refer to a different store from craft_uri.",
  invalid_craft_uri: "Use <store_uri>#craft_<id>, with optional @sha256:<64 lowercase hex characters>.",
  invalid_store_uri: "Enter a StoreUri served by the registered backend.",
  backend_scope_mismatch: "Use a URI handled by this backend, or select the backend registered for that URI.",
  invalid_digest: "Use sha256: followed by exactly 64 lowercase hexadecimal characters.",
  invalid_user_uri: "Use a UserUri containing a host and account, such as github.com/alice.",
  invalid_path: "Use a normalized relative path without backslashes, dot segments, or control characters.",
  invalid_file_paths: "Paths must be unique ignoring case, with no file/directory overlaps.",
  content_encoding_required: "Include exactly one of text or base64 for each file. Empty strings are allowed.",
  invalid_base64: "Use canonical Base64 for the exact file bytes, including padding when required.",
  invalid_text_encoding: "Use valid UTF-8 text, or supply the file bytes as base64.",
  invalid_query: "Use nonblank single-line keywords or a phrase without carriage returns, newlines, or NUL characters.",
  query_casefold_too_long: "Shorten the case-folded query or use case_sensitive: true.",
  duplicate_store_uris: "List each StoreUri only once.",
  null_not_allowed: "Omit an optional parameter instead of sending null. Required parameters need a value.",
  required: "This parameter is required.",
  unknown_parameter: "Remove fields not listed by rpc.discover for this method.",
  expected_string: "Use a JSON string.",
  expected_integer: "Use a JSON integer.",
  expected_boolean: "Use true or false.",
  expected_array: "Use a JSON array.",
  expected_object: "Use a JSON object with named fields.",
  invalid_choice: "Use one of the allowed values listed by rpc.discover.",
  out_of_range: "Use a value within the bounds listed by rpc.discover.",
  invalid_value: "Check this parameter against the method schema returned by rpc.discover.",
  named_parameters_required: "Use a JSON object of named parameters. Use a JSON-RPC batch for independent calls.",
};

const notFoundGuidance = {
  store: "Store not found or not accessible. Check the URI and account.",
  craft: "Craft ID not found in this store. Check the Craft ID and store URI.",
  revision: "Craft revision not found. Check the full revision digest.",
  file: "Craft file not found in this revision. Check the requested path.",
};

function requestedStoreName(input) {
  if (typeof input?.craft_uri !== "string") return null;
  const [store, fragment] = input.craft_uri.split("#", 2);
  if (!fragment || !store.startsWith("csp+") || !store.includes("://")) return null;
  try {
    const {pathname} = new URL(store);
    const name = pathname.split("/").at(-1);
    return name.length <= 40 ? name : null;
  } catch {
    return null;
  }
}

export class ResponseView {
  #exampleKey;

  constructor({document, ui, view, media, state}) {
    Object.assign(this, {document, ui, view, media, state});
  }

  showExample = (batch) => {
    const method = this.state.selected;
    if (!method || this.state.displayedRequest) return;
    const result = method === "rpc.discover" ? this.state.discoveryDocument :
      Object.hasOwn(responses, method) ? responses[method] : undefined;
    batch = batch && !this.state.writeMethods.has(method);
    const key = JSON.stringify([method, batch]);
    if (key === this.#exampleKey) return;
    this.#exampleKey = key;
    if (result === undefined) {
      this.ui.responseTitleNode.textContent = "Response";
      for (const node of [this.ui.responseNode, this.ui.jsonResponseNode, this.ui.rawResponseNode]) {
        node.textContent = "No response example is available for this method.";
      }
      return;
    }
    const reply = id => ({jsonrpc: "2.0", id, result});
    const example = batch ? [reply(0), reply(1)] : reply(0);
    this.ui.responseTitleNode.textContent = batch ? "Example batch response" : "Example response";
    this.ui.rawResponseNode.textContent = JSON.stringify(example, null, 2);
    const depth = method === "rpc.discover" ? 2 : 3;
    this.ui.jsonResponseNode.replaceChildren(this.view.jsonNode(example, null, true, depth + Number(batch)));
    if (batch) {
      this.ui.responseNode.replaceChildren(...example.map(({id}) => {
        const item = this.document.createElement("section");
        item.append(this.view.textNode("h3", `Request ${id + 1}`), this.renderResult(result));
        return item;
      }));
    } else this.ui.responseNode.replaceChildren(this.renderResult(result));
  };

  guidance = (code, reason, input, resourceKind) => {
    const storedFileGuidance = {
      craft_manifest: `The published Craft integrity manifest ${this.state.filenames.craftManifest} is missing or invalid. Inspect the store's revision data.`,
      craft_metadata: `The published Craft metadata ${this.state.filenames.craftDocument} is missing or invalid. Inspect the store's revision data.`,
      file: "A published Craft payload file is missing or invalid. Inspect the store's revision data.",
    };
    if (code === "InvalidParameter" && typeof reason === "string" && Object.hasOwn(parameterGuidance, reason)) {
      return parameterGuidance[reason];
    }
    let correction;
    if (code === "NotFound" && typeof resourceKind === "string" && Object.hasOwn(notFoundGuidance, resourceKind)) {
      correction = notFoundGuidance[resourceKind];
    } else if (code === "InvalidStoredData" && typeof resourceKind === "string" && Object.hasOwn(storedFileGuidance, resourceKind)) {
      correction = storedFileGuidance[resourceKind];
    } else if (code === "InvalidParameter" && reason === "not_in_revision" && resourceKind === "craft_index") {
      correction = `${this.state.filenames.craftIndex} is the Craft publication index. Use crafts/fetch and read index.`;
    }
    if (correction) {
      const craft = typeof input?.["craft_uri"] === "string" ? input["craft_uri"] : "";
      const separator = craft.indexOf("#");
      const fragment = separator >= 0 ? craft.slice(separator + 1) : "";
      const pin = fragment.indexOf("@");
      const store = typeof input?.["store_uri"] === "string" ? input["store_uri"]
        : separator >= 0 ? craft.slice(0, separator) : "";
      const resources = {
        store: ["Store", store],
        craft: ["Craft ID", pin >= 0 ? fragment.slice(0, pin) : fragment],
        revision: ["Revision", pin >= 0 ? fragment.slice(pin + 1) : ""],
        file: ["Requested path", typeof input?.path === "string" ? input.path : ""],
        craft_manifest: ["Requested path", typeof input?.path === "string" ? input.path : ""],
        craft_metadata: ["Requested path", typeof input?.path === "string" ? input.path : ""],
        craft_index: ["Requested path", typeof input?.path === "string" ? input.path : ""],
      };
      const [label, value] = resources[resourceKind];
      return correction + (value ? `\n${label}: ${value}` : "");
    }
    return (Object.hasOwn(this.state.errorActionText, code) && this.state.errorActionText[code]) ||
      "Inspect the response and local diagnostics before proceeding.";
  };

  errorFacts = (data) => {
    const {resource, backend} = data || {};
    const metadata = backend?.metadata !== null && typeof backend?.metadata === "object"
      ? Object.entries(backend.metadata).filter(([, value]) => ["string", "number", "boolean"].includes(typeof value))
        .map(([name, value]) => `${name}=${value}`).join(", ") : "";
    return {
      Resource: typeof resource?.kind === "string"
        ? [resource.kind, resource.path].filter(value => typeof value === "string").join(" ") : undefined,
      Parameter: typeof data?.parameter === "string" ? data.parameter : undefined,
      "Retry After": Number.isInteger(data?.retry_after) ? `${data.retry_after} seconds` : undefined,
      Backend: typeof backend?.namespace === "string" && typeof backend.reason === "string"
        ? `${backend.namespace}: ${backend.reason}${metadata ? ` (${metadata})` : ""}` : undefined,
      "Diagnostic ID": typeof data?.diagnostic_id === "string" ? data.diagnostic_id : undefined,
    };
  };

  // One reading of a backend error: its display name, the data a client may trust, and the guidance to show.
  // A search failure whose code a search cannot carry, or a store-less one other than Unavailable, reads as Unavailable.
  classify = (error, {search = false, store} = {}) => {
    const number = Number.isInteger(error?.code) ? error.code : undefined;
    const named = number !== undefined && Object.hasOwn(this.state.errorNames, number);
    const name = number === -32602 ? "InvalidParameter" : named ? this.state.errorNames[number] : "RPC error";
    if (search && !(this.state.searchFailures.includes(name) && (store !== undefined || name === "Unavailable"))) {
      const trusted = number !== undefined && error.data !== null && typeof error.data === "object";
      const {reason, ...data} = trusted ? error.data : {};
      return {name, data, guidance: "Unavailable"};
    }
    if (number === -32603) return {name, data: {diagnostic_id: error?.data?.diagnostic_id}, guidance: "-32603"};
    if (name !== "RPC error") return {name, data: error.data, guidance: name};
    return {name, data: undefined, guidance: number === undefined ? name : String(number)};
  };

  codeFact = (name, code) => Number.isInteger(code) ? `${name} (${code})` : undefined;

  searchFailure = (failure) => {
    const record = this.document.createElement("article");
    record.className = "detail-record";
    const error = failure?.error;
    const store = typeof failure?.store === "string" ? failure.store : undefined;
    const {name, data, guidance} = this.classify(error, {search: true, store});
    this.facts(record, {Code: this.codeFact(name, error?.code),
      Message: typeof error?.message === "string" ? error.message : undefined, Store: store, ...this.errorFacts(data)});
    record.append(this.view.textNode("p", this.guidance(guidance, data?.reason, {"store_uri": store}, data?.resource?.kind)));
    return record;
  };

  entityIcon = (type) => {
    const icon = this.document.createElement("span");
    icon.className = "entity-icon";
    icon.setAttribute("aria-hidden", "true");
    if (type === "Store") {
      icon.classList.add("store-mark");
      return icon;
    }
    const svg = this.document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "currentColor");
    svg.setAttribute("focusable", "false");
    const paths = {
      Craft: ["M7.9 3h8.2c.7 0 1.4.4 1.7 1l4.1 7c.4.6.4 1.4 0 2l-4.1 7c-.3.6-1 1-1.7 1H7.9c-.7 0-1.4-.4-1.7-1L2.1 13c-.4-.6-.4-1.4 0-2l4.1-7c.3-.6 1-1 1.7-1Z"],
      File: ["M6 2h7v5a2 2 0 0 0 2 2h5v11a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2Zm2 11v1.5h8V13H8Zm0 4v1.5h6V17H8Z", "M15 2.5V7h4.5L15 2.5Z"],
      Result: ["m12 2 10 10-10 10L2 12 12 2Zm0 4L6 12l6 6 6-6-6-6Z"],
    };
    for (const d of paths[type]) {
      const path = this.document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", d);
      path.setAttribute("fill-rule", "evenodd");
      svg.append(path);
    }
    icon.append(svg);
    return icon;
  };

  fold = (title, populate, entity = null) => {
    const details = this.document.createElement("details");
    details.className = title === "Errors" ? "card-fold response-error" : "card-fold";
    const summary = this.view.textNode("summary", title);
    summary.dataset.icon = {Applicability: "◎", Exclusion: "◎", Provenance: "◷", Evidence: "◈", Files: "▧",
      Guidelines: "▤", Curator: "♙", Matches: "⌕", Skipped: "!", Errors: "!", Data: "⌘", Error: "!",
      Deprecated: "!", Revoked: "!"}[title.split(" ")[0]] || "▧";
    if (entity) {
      summary.className = "entity-summary";
      summary.append(this.entityIcon(entity));
    }
    details.append(summary);
    details.addEventListener("toggle", () => {
      if (!details.open || details.children.length > 1) return;
      const body = this.document.createElement("div");
      body.className = "fold-body";
      populate(body);
      details.append(body);
    });
    return details;
  };

  cardShell = (type, title, description, number, browserUrl) => {
    const card = this.document.createElement("section");
    card.className = `entity-card entity-${type.toLowerCase()}`;
    const head = this.document.createElement("header");
    head.className = "card-heading";
    const icon = this.entityIcon(type);
    const name = this.document.createElement("div");
    name.append(this.view.textNode("h3", title));
    if (typeof browserUrl === "string" && /^https:\/\/[^/?#@]+(?:[/?#]|$)/.test(browserUrl) &&
        !/[^\x21-\x7e]|\\|%(?![0-9a-f]{2})/i.test(browserUrl) && URL.canParse(browserUrl)) {
      const link = this.view.textNode("a", type === "Craft" ? "Open Craft" : "Open store");
      link.href = browserUrl;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      name.append(link);
    }
    head.append(icon, name);
    if (number !== undefined) {
      const ordinal = this.view.textNode("span", String(number + 1).padStart(2, "0"));
      ordinal.className = "card-number";
      ordinal.setAttribute("aria-label", `Result ${number + 1}`);
      head.append(ordinal);
    }
    card.append(head);
    if (description) card.append(this.view.textNode("p", description));
    return card;
  };

  badges = (card, values, tone = "") => {
    const row = this.document.createElement("div");
    row.className = "card-badges";
    for (const value of values.filter(value => typeof value === "string" && value)) {
      const badge = this.view.textNode("span", value);
      badge.className = `card-badge ${tone}`;
      row.append(badge);
    }
    if (row.children.length) card.append(row);
  };

  facts = (card, values) => {
    const list = this.document.createElement("dl");
    list.className = "card-facts";
    for (const [label, value] of Object.entries(values)) {
      if (value === undefined || value === null || value === "") continue;
      list.append(this.view.textNode("dt", label), this.view.textNode("dd", Array.isArray(value) ? value.join(", ") : String(value)));
    }
    if (list.children.length) card.append(list);
  };

  recordNode = (record, number, actorLabel) => {
    const card = this.document.createElement("article");
    card.className = "detail-record";
    const head = this.document.createElement("header");
    head.className = "record-heading";
    head.append(this.view.textNode("span", String(number + 1).padStart(2, "0")),
      this.view.textNode("strong", this.view.fieldLabel(record.action || record.kind || "Record")));
    card.append(head);
    if (record.summary) card.append(this.view.textNode("p", record.summary));
    this.badges(card, [record.result, record.allowed_audience?.scope], record.result === "failure" ? "warning" : "");
    this.facts(card, {[actorLabel]: record.by, At: record.at});
    if (record.references?.length) {
      const references = this.document.createElement("div");
      references.className = "record-references";
      references.append(this.view.textNode("h4", "References"));
      for (const reference of record.references) this.facts(references, {[reference.type]: reference.value});
      card.append(references);
    }
    if (record.environment) {
      const environment = this.document.createElement("div");
      environment.className = "record-environment";
      environment.append(this.view.textNode("h4", "Environment"));
      this.facts(environment, Object.fromEntries(Object.entries(record.environment).map(([name, value]) => [this.view.fieldLabel(name), value])));
      card.append(environment);
    }
    const other = Object.fromEntries(Object.entries(record).filter(([key]) =>
      !["action", "kind", "summary", "result", "allowed_audience", "by", "at", "references", "environment"].includes(key)));
    if (Object.keys(other).length) card.append(this.view.valueNode(other));
    return card;
  };

  renderResult = (result, input) => {
    const viewer = this.document.createElement("div");
    viewer.className = "card-collection";
    const search = Array.isArray(result?.hits);
    const listing = Array.isArray(result?.crafts);
    const items = search ? result.hits : listing ? result.crafts : [result];
    const storeName = requestedStoreName(input);
    const publisherLabel = storeName ? `Published to ${storeName} by` : "Published in this store by";
    if (search) {
      const summary = this.document.createElement("header");
      summary.className = "collection-heading";
      summary.append(this.view.textNode("h3", `${this.view.fieldLabel("hits")} · ${items.length}`));
      if (result.skipped?.some(item => item.reason === "result_limit")) summary.append(this.view.textNode("p", "Result limit reached. Narrow your search to explore more."));
      if (result.skipped?.length || result.errors?.length) {
        this.badges(summary, ["Incomplete search"], "warning");
      }
      viewer.append(summary);
    }
    for (const [number, item] of items.entries()) {
      const storeResult = item?.store;
      const store = storeResult?.metadata;
      const storeUri = store?.uri || storeResult?.uri;
      const acknowledgement = !store && storeResult?.metadata_digest ? storeResult : null;
      const craft = item?.craft || (listing ? item : null);
      const revision = craft?.revision;
      const index = craft?.index;
      const tombstone = craft?.tombstone;
      const metadata = revision?.metadata;
      const asset = item?.asset;
      const path = typeof input?.path === "string" ? input.path : undefined;
      const type = store || storeUri || acknowledgement ? "Store" : craft ? "Craft" : asset ? "File" : "Result";
      const title = metadata?.name || store?.name || storeUri || index?.id || tombstone?.id ||
        (asset ? path || "File" : item?.name || "Result");
      const card = this.cardShell(type, title, store?.description || metadata?.description,
        search ? number : undefined, storeResult?.browser_url || craft?.browser_url);
      this.facts(card, {Audience: store ? storeResult.audience?.scope ?? "unavailable" : acknowledgement?.audience?.scope,
        Kinds: metadata?.kinds});
      this.badges(card, [...(store?.tags || metadata?.tags || [])].map(tag => `#${tag}`), "tag");
      if (store) {
        this.facts(card, {URI: store.uri, Curator: store.curator?.name || store.curator?.uri});
        if (store.guidelines) card.append(this.fold(this.view.fieldLabel("guidelines"), body => body.append(this.view.textNode("p", store.guidelines))));
        if (store.curator) card.append(this.fold(this.view.fieldLabel("curator"), body => this.facts(body,
          {Name: store.curator.name, URI: store.curator.uri, Email: store.curator.email, URL: store.curator.url})));
      }
      if (craft) {
        const published = index?.revisions?.[revision?.digest || index?.default_revision_digest];
        const provenance = metadata?.provenance;
        const contributors = Array.isArray(provenance)
          ? [...new Set(provenance.map(record => record?.by).filter(by => typeof by === "string" && by))]
          : revision?.authors;
        this.facts(card, {"Contributor credits": contributors?.length ? contributors : undefined,
          "Credited for this revision": Array.isArray(provenance) ? provenance.at(-1)?.by : undefined,
          [publisherLabel]: published?.by, "Upstream revision": published?.source,
          "Updated At": craft.updated_at ?? index?.updated_at ?? tombstone?.updated_at, URI: craft.uri});
        if (tombstone) this.badges(card, ["Deleted"], "warning");
        const revocation = published?.revoked;
        const deprecated = index?.deprecated;
        if (deprecated || craft.deprecated === true) {
          this.badges(card, ["Deprecated"], "warning");
        }
        if (deprecated) {
          card.append(this.fold(this.view.fieldLabel("deprecated"), body => body.append(this.view.valueNode(deprecated))));
        }
        if (craft?.default_revision_revoked === true || revocation) {
          this.badges(card, [this.view.fieldLabel("revoked")], "warning");
        }
        if (revocation) {
          card.append(this.fold(this.view.fieldLabel("revoked"), body => body.append(this.view.valueNode(revocation))));
        }
        for (const key of ["applicability_contexts", "exclusion_contexts", "provenance", "evidence"]) {
          if (!metadata?.[key]?.length) continue;
          card.append(this.fold(`${this.view.fieldLabel(key)} · ${metadata[key].length}`, body => {
            if (!metadata[key].every(value => typeof value === "string")) {
              const actorLabel = key === "provenance" ? "Claimed actor" : "By";
              metadata[key].forEach((record, number) => body.append(this.recordNode(record, number, actorLabel)));
            }
            else {
              const list = this.document.createElement("ul");
              for (const value of metadata[key]) list.append(this.view.textNode("li", value));
              body.append(list);
            }
          }));
        }
      }
      const matches = item?.matches || (item?.match ? [item.match] : []);
      if (matches.length || item?.["matches_truncated"]) {
        card.append(this.fold(`${this.view.fieldLabel("matches")} · ${matches.length}${item["matches_truncated"] ? ` · ${this.view.fieldLabel("matches_truncated")}` : ""}`, body => {
          for (const match of matches) {
            const excerpt = this.document.createElement("article");
            excerpt.className = "detail-record";
            this.facts(excerpt, {Path: match.path, Field: match.field, Lines: match.lines});
            excerpt.append(this.view.textNode("pre", match.text ?? ""));
            body.append(excerpt);
          }
        }));
      }
      const content = revision?.content;
      const manifest = revision?.manifest;
      const records = manifest?.craft_document
        ? {...manifest.assets, [this.state.filenames.craftDocument]: manifest.craft_document}
        : undefined;
      const candidates = records && typeof records === "object" && !Array.isArray(records)
        ? Object.entries(records).sort(([a], [b]) => a.localeCompare(b)).map(([path, record]) => ({
          path, size: record?.size,
          ...(path === this.state.filenames.craftDocument && typeof content?.text === "string" ? {text: content.text} : {}),
        })) : null;
      const files = Array.isArray(candidates) && candidates.every(file =>
        file && typeof file.path === "string" &&
        Number.isInteger(file.size) && file.size >= 0 &&
        (!("text" in file) || typeof file.text === "string")) ? candidates : null;
      const {craft: _craft, asset: _asset, ...resultFields} = item || {};
      const fields = craft && !search
        ? {...(listing ? {} : resultFields), ...craft, ...(files ? {revision: {...revision, content: {}}} : {})}
        : acknowledgement || (asset ? resultFields : item);
      if (files) {
        const total = files.reduce((size, file) => size + file.size, 0);
        const inventory = this.fold(`Files · ${files.length} · ${this.view.formatSize(total)}`, body => {
          for (const file of files) {
            body.append(this.fold(file.path, preview => {
              this.facts(preview, {Size: this.view.formatSize(file.size)});
              if (typeof file.text === "string") preview.append(this.view.textNode("pre", file.text));
              else preview.append(this.view.textNode("p", "Preview not included. Use crafts/assets/fetch with this path and the pinned revision to retrieve it."));
            }, "File"));
          }
        }, "File");
        inventory.className += " entity-file";
        card.append(inventory);
      }
      if (asset) {
        this.facts(card, {Size: Number.isSafeInteger(asset.size) && asset.size >= 0 ? this.view.formatSize(asset.size) : undefined});
        if (typeof asset.text === "string") {
          card.append(this.fold("Text", body => body.append(this.view.textNode("pre", asset.text)), "File"));
        } else if (path) card.append(this.media.preview({"craft_uri": input?.["craft_uri"], path, size: asset.size}));
      }
      for (const [key, value] of Object.entries(fields || {})) {
        if (key === "audience" || key === "match" ||
            (key === "matches" && (item.matches?.length || item["matches_truncated"]))) continue;
        card.append(this.fold(this.view.fieldLabel(key), body => body.append(this.view.valueNode(value))));
      }
      viewer.append(card);
    }
    if (items.length === 0) viewer.append(this.view.textNode("p", "No results returned. Try another query or store."));
    const collectionKey = search ? "hits" : listing ? "crafts" : null;
    const other = collectionKey
      ? Object.fromEntries(Object.entries(result).filter(([key]) => key !== collectionKey)) : {};
    for (const [key, value] of Object.entries(other)) {
      viewer.append(this.fold(this.view.fieldLabel(key), body => {
        if (key === "errors" && Array.isArray(value)) body.append(...value.map(this.searchFailure));
        body.append(this.view.valueNode(value));
      }));
    }
    return viewer;
  };
}
