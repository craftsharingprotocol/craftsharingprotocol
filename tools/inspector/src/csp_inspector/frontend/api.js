export class InspectorApi {
  constructor({fetch, token}) {
    Object.assign(this, {fetch, token});
  }

  methods = (refresh = false) => this.fetch(refresh ? "/api/methods?refresh=1" : "/api/methods");

  post = (path, body, {stream = false} = {}) => this.fetch(path, {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-CSP-Inspector-Token": this.token,
      ...(stream ? {Accept: "application/x-ndjson"} : {})},
    body: JSON.stringify(body),
  });

  readExchange = async (response, onRequest) => {
    if (!response.headers.get("Content-Type")?.startsWith("application/x-ndjson")) {
      const exchange = await response.json();
      if (typeof exchange.request === "string") onRequest(exchange.request);
      return exchange;
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    const exchange = {};
    let pending = "";
    try {
      while (true) {
        const {value, done} = await reader.read();
        pending += done ? decoder.decode() : decoder.decode(value, {stream: true});
        let newline;
        while ((newline = pending.indexOf("\n")) !== -1) {
          const event = JSON.parse(pending.slice(0, newline));
          pending = pending.slice(newline + 1);
          Object.assign(exchange, event);
          if (typeof event.request === "string") onRequest(event.request);
        }
        if (done) break;
      }
      if (pending.trim() || (!Object.hasOwn(exchange, "response") && !exchange.inspector_error)) {
        throw new Error("Incomplete inspector exchange");
      }
      return exchange;
    } finally {
      reader.releaseLock();
    }
  };
}
