const searchHelp = {
  "query.text": "Plain search text. Quotes, regex and search operators are literal characters.",
  "query.match": "Keywords match any term. Phrase matches the complete text with exact spacing.",
  "query.case_sensitive": "Match capitalization exactly.",
  "store_uris": "Restrict the search to specific stores.",
  target: "Search metadata by default. Choose content or all to read revision files.",
  "filters.author": "Match an exact author identity.",
  "filters.kind": "Match an exact craft kind.",
  "filters.tag": "Match an exact tag.",
  limit: "Maximum number of returned crafts.",
};

const enumValues = schema => schema.enum ?? (Object.hasOwn(schema, "const") ? [schema.const] : []);

export class RequestEditor {
  constructor({state, ui, preview, lookups, draft}) {
    Object.assign(this, {state, ui, preview, lookups, draft});
    this.ui.paramsNode.addEventListener("input", () => { this.lookups.closeLookup(false); this.showSearchOptions(); this.preview.updateRequestPreview(); });
  }

  resolveSchema = (schema) => {
    for (let depth = 0; schema && depth < 8; depth++) {
      if (schema.$ref?.startsWith("#/components/schemas/")) {
        schema = this.state.schemas[schema.$ref.slice("#/components/schemas/".length)];
      } else if (schema.anyOf) {
        schema = schema.anyOf.find(option => option.type !== "null");
      } else {
        return schema;
      }
    }
    return {};
  };

  searchCompletions = (params) => {
    const options = [];
    const visit = (properties, object, path = [], required = []) => {
      if (path.length > 4) return;
      for (const [key, raw] of Object.entries(properties || {})) {
        if (["__proto__", "prototype", "constructor"].includes(key)) continue;
        const schema = this.resolveSchema(raw);
        const current = Object.hasOwn(object, key) ? object[key] : undefined;
        const nextPath = [...path, key];
        if (schema.type === "object") {
          if (current === undefined) options.push({path: nextPath, value: {}, help: raw.description || schema.description || ""});
          if (current === undefined || (current && typeof current === "object" && !Array.isArray(current))) {
            const missing = (schema.required || []).filter(name => !Object.hasOwn(current || {}, name));
            const properties = missing.length
              ? Object.fromEntries(missing.map(name => [name, schema.properties[name]])) : schema.properties;
            visit(properties, current || {}, nextPath, schema.required);
          }
          continue;
        }
        const choices = enumValues(schema);
        const items = !choices.length && schema.type === "array" ? enumValues(this.resolveSchema(schema.items || {})) : [];
        if (items.length) {
          options.push({path: nextPath, help: raw.description || schema.description || "", arrayChoices: {
            items, min: schema.minItems ?? 0, max: schema.maxItems ?? Infinity, unique: schema.uniqueItems === true,
            defaultValue: raw.default ?? schema.default, optional: !required.includes(key),
          }});
          continue;
        }
        let values = choices.length ? choices : schema.type === "boolean" ? [true, false] : [];
        const defaultValue = raw.default ?? schema.default;
        if (current === undefined && defaultValue !== undefined && defaultValue !== null &&
            (!choices.length || choices.includes(defaultValue))) {
          values = [defaultValue, ...values.filter(value => value !== defaultValue)];
        }
        if (!values.length && current === undefined) {
          const example = this.state.examples[this.state.selected]?.[key];
          if (Object.hasOwn(schema, "default") && schema.default !== null) values = [schema.default];
          else if (schema.type === "array" && this.resolveSchema(schema.items || {}).type === "string") {
            values = [Array.isArray(example) ? example : [`<${key}>`]];
          } else if (schema.type === "integer" || schema.type === "number") values = [schema.minimum ?? 1];
          else if (schema.type === "string") values = [`<${key}>`];
        }
        for (const value of values) {
          const name = nextPath.join(".");
          const bounds = schema.minimum !== undefined && schema.maximum !== undefined
            ? ` Range: ${schema.minimum} to ${schema.maximum}.` : "";
          const help = name === "query.case_sensitive" && value === false ? "Ignore capitalization."
            : (this.state.selected === "crafts/search" ? searchHelp[name] : "") || raw.description || schema.description || "";
          options.push({ path: nextPath, value, label: `${name}: ${JSON.stringify(value)}`,
            help: `${help}${bounds}` });
        }
      }
    };
    const parameters = this.state.parameters[this.state.selected] || [];
    visit(Object.fromEntries(parameters.map(param => [param.name, param.schema || {}])), params, [],
      parameters.filter(param => param.required).map(param => param.name));
    return options;
  };

  searchOptions = (path, adding, text = this.ui.paramsNode.value) => {
    const params = this.draft.requestItem(path, text);
    const prefix = Number.isInteger(path[0]) ? [path[0]] : [];
    path = path.slice(prefix.length);
    const options = this.searchCompletions(params).filter(option => adding
      ? option.path.length === path.length + 1 && path.every((key, index) => option.path[index] === key)
        && option.path.reduce((value, key) => value?.[key], params) === undefined
      : JSON.stringify(option.path) === JSON.stringify(path));
    const scoped = option => ({...option, path: [...prefix, ...option.path]});
    if (!adding) return options.map(scoped);
    const fields = new Map();
    for (const option of options) {
      const key = JSON.stringify(option.path);
      if (!fields.has(key)) fields.set(key, option);
    }
    return [...fields.values()].map(scoped);
  };

  applySearchOption = (option) => {
    this.draft.setRequestValue(option.path, option.value);
  };

  showSearchOptions = () => {
    if (typeof window !== "undefined" && window.searchEditor) {
      window.searchEditor.show(!this.state.fileDraft, this.ui.paramsNode.value, this.searchOptions, this.applySearchOption, this.state.selected,
        {control: this.lookups.lookupControl, available: path => this.lookups.lookupActionsFor(path).length > 0, choose: this.lookups.openFieldChoices, close: this.lookups.closeLookup});
    }
  };
}
