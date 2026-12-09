import {publicationParams} from "../../src/csp_inspector/frontend/draft.js";
import assert from "node:assert/strict";
import {createServer} from "node:http";
import {readFile, writeFile, mkdir, rm} from "node:fs/promises";
import {gzipSync, gunzipSync} from "node:zlib";
import {chromium} from "playwright";
import {PNG} from "pngjs";
import {discovery, examples, fetched, responseExamples, result} from "./fixtures.mjs";
import {scenarios} from "./scenarios.mjs";

const update = process.argv.includes("--update");
const artifacts = process.argv.includes("--artifacts");
const root = new URL("../../src/csp_inspector/", import.meta.url);
const baselinePath = new URL("./baselines.json.gz", import.meta.url);
const output = new URL("./output/", import.meta.url);
const baselineBytes = update ? null : await readFile(baselinePath).catch(error => {
  if (error.code === "ENOENT") error.message =
    "Missing local screenshot baseline. Capture the current canonical fixtures with --update. See tests/visual/README.md.";
  throw error;
});
const baselines = update ? {} : JSON.parse(gunzipSync(baselineBytes));
const seen = new Set(), failures = [], errors = [];
if (artifacts) {
  await rm(output, {recursive: true, force: true});
  await mkdir(output, {recursive: true});
}
let failure = null, release;
const previewImage = new PNG({width: 480, height: 270});
previewImage.data.fill(230);
for (let i = 3; i < previewImage.data.length; i += 4) previewImage.data[i] = 255;
const previewBytes = PNG.sync.write(previewImage);
const server = createServer(async (request, response) => {
  try {
    if (request.url === "/api/exchange") {
      const chunks = [];
      for await (const chunk of request) chunks.push(chunk);
      const {method, params} = JSON.parse(Buffer.concat(chunks));
      response.setHeader("Content-Type", "application/x-ndjson");
      response.write(JSON.stringify({request: JSON.stringify({jsonrpc: "2.0", id: 0, method, params})}) + "\n");
      await new Promise(resolve => { release = resolve; });
      response.end(JSON.stringify({response: JSON.stringify({jsonrpc: "2.0", id: 0, result: result(method, params)})}) + "\n");
      return;
    }
    const path = request.url === "/" ? "index.html" : request.url.slice(1);
    if (!/^(frontend\/)?[\w.-]+$/.test(path)) { response.writeHead(404).end(); return; }
    const assetPath = path === "store-mark.svg" ? "logos/csp-store-mark.svg" : path;
    let data = await readFile(new URL(assetPath, root));
    if (path === "index.html") data = Buffer.from(data.toString()
      .replace("__CRAFT_DOCUMENT_FILENAME__", "CRAFT.md")
      .replace("__CRAFT_MANIFEST_FILENAME__", "craft_manifest.json")
      .replace("__CRAFT_INDEX_FILENAME__", "craft_index.json"));
    response.setHeader("Content-Type", path.endsWith(".js") ? "text/javascript" : path.endsWith(".css") ? "text/css" : path.endsWith(".svg") ? "image/svg+xml" : "text/html");
    response.end(data);
  } catch { response.writeHead(404).end(); }
});
await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
const browser = await chromium.launch({headless: true, channel: "chromium", args: ["--disable-gpu"]});
const page = await browser.newPage({viewport: {width: 1440, height: 1000}, deviceScaleFactor: 1,
  colorScheme: "dark", locale: "en-US", timezoneId: "UTC", reducedMotion: "reduce"});
page.on("pageerror", error => errors.push(String(error)));
page.on("dialog", dialog => dialog.accept());
await page.route("**/api/**", async route => {
  const path = new URL(route.request().url()).pathname;
  if (path === "/api/craft_id") {
    const body = route.request().postDataJSON();
    const identity = body["craft_id"] || "craft_30c8df95ex9xqs8cb9pxsdmx4p";
    await route.fulfill({json: {"craft_id": identity,
      ...(body.metadata ? {metadata: {text: body.metadata.text.replace(/^id: .*$/m, `id: ${identity}`)}} : {})}});
    return;
  }
  if (path === "/api/methods") {
    await route.fulfill({json: {...discovery, preview_types: {"image/png": "image"}, auto_preview_max_bytes: 10_000_000}});
    return;
  }
  if (path === "/api/file-preview") {
    if (failure === "preview-unsupported") {
      await route.fulfill({status: 400, json: {inspector_error: {message: "Preview is not supported for this file type."}}});
    } else await route.fulfill({contentType: "image/png", body: previewBytes});
    return;
  }
  const input = route.request().postDataJSON();
  if (path === "/api/identity") { await route.fulfill({json: result("auth/whoami", input)}); return; }
  if (path === "/api/prepare") {
    await route.fulfill({json: publicationParams({}, input.files, "CRAFT.md")});
    return;
  }
  if (path === "/api/update-files") { await route.fulfill({json: examples["crafts/update"]}); return; }
  if (path === "/api/request") { await route.fulfill({json: {result: result(input.method, input.params)}}); return; }
  if (failure === "lost") { await route.abort(); return; }
  const params = Array.isArray(input.params) ? input.params : [input.params];
  const envelopes = params.map((params, id) => ({jsonrpc: "2.0", id, method: input.method, params}));
  const example = Object.hasOwn(responseExamples, failure) ? responseExamples[failure] : undefined;
  if (example) {
    assert.equal(input.method, example.method);
    if (example.params) assert.deepEqual(input.params, example.params);
  }
  let replies = envelopes.map(({id, method, params}) => ({jsonrpc: "2.0", id,
    ...((id === 1 && failure === "batch-partial") || failure === "backend" ? {error: {code: 1001, message: "No such Craft", data: {resource: {kind: "craft"}}}}
      : failure === "retryable" ? {error: {code: 1009, message: "Backend unavailable", data: {retry_after: 30}}}
      : {result: failure === "malformed-display"
        ? {...fetched, craft: {...fetched.craft, revision: {...fetched.craft.revision, metadata: {...fetched.craft.revision.metadata, tags: {invalid: true}}}}}
        : example?.result ?? result(method, params)})}));
  const request = JSON.stringify(Array.isArray(input.params) ? envelopes : envelopes[0]);
  if (!Array.isArray(input.params)) replies = replies[0];
  const exchange = failure === "local" ? {inspector_error: {code: "InvalidParameter", message: "Invalid request", data: {}, retryable: false}}
    : {request, response: JSON.stringify(replies)};
  if (failure === "pending") {
    await route.continue();
    return;
  }
  await route.fulfill({json: exchange});
});

async function capture(name) {
  assert.ok(!seen.has(name), `Duplicate screenshot ${name}`);
  seen.add(name);
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(100);
  const actual = await page.screenshot({fullPage: true, animations: "disabled", caret: "hide",
    mask: [page.locator("#response-time")],
    style: ".cm-cursor,.cm-selectionBackground { visibility: hidden !important; } #response-time:not(:empty) { width: 48px; flex: none; }"});
  if (update) { baselines[name] = actual.toString("base64"); return; }
  assert.ok(baselines[name], `Missing baseline ${name}`);
  const before = Buffer.from(baselines[name], "base64");
  const a = PNG.sync.read(before), b = PNG.sync.read(actual);
  let changed = 0;
  if (a.width !== b.width || a.height !== b.height) changed = Math.max(a.width * a.height, b.width * b.height);
  else for (let i = 0; i < a.data.length; i += 4) {
    if (Math.abs(a.data[i] - b.data[i]) > 2 || Math.abs(a.data[i + 1] - b.data[i + 1]) > 2 ||
        Math.abs(a.data[i + 2] - b.data[i + 2]) > 2 || Math.abs(a.data[i + 3] - b.data[i + 3]) > 2) changed++;
  }
  if (changed || artifacts) {
    await mkdir(output, {recursive: true});
    await writeFile(new URL(`${name}-before.png`, output), before);
    await writeFile(new URL(`${name}-after.png`, output), actual);
  }
  if (changed) failures.push({name, changed});
}
try {
  await scenarios({page, capture, fault: kind => { if (kind === "release") release(); else failure = kind; },
    reset: async () => {
      failure = null;
      await page.goto(`http://127.0.0.1:${server.address().port}`);
      await page.waitForFunction(() => document.getElementById("status").textContent === "Ready");
    }});
  assert.deepEqual(errors, [], "Browser errors");
  if (update) await writeFile(baselinePath, gzipSync(JSON.stringify(baselines)));
  else assert.deepEqual([...seen].sort(), Object.keys(baselines).sort(), "Baseline scenario coverage");
  console.log(JSON.stringify({screenshots: seen.size, channelTolerance: 2, changed: failures}, null, 2));
  if (artifacts) {
    await writeFile(new URL("report.json", output), JSON.stringify({screenshots: [...seen], channelTolerance: 2, changed: failures}, null, 2) + "\n");
    const rows = [...seen].map(name => `<section><h2>${name}</h2><div><figure><figcaption>Before</figcaption><img loading="lazy" src="${name}-before.png"></figure><figure><figcaption>After</figcaption><img loading="lazy" src="${name}-after.png"></figure></div></section>`).join("\n");
    await writeFile(new URL("report.html", output), `<!doctype html><meta charset="utf-8"><title>Inspector screenshot comparison</title><style>body{font:14px system-ui;margin:24px;background:#f5f5f5}section{margin:32px 0}section>div{display:grid;grid-template-columns:1fr 1fr;gap:16px}figure{margin:0}figcaption{font-weight:600;margin-bottom:8px}img{width:100%;border:1px solid #ddd;background:white}</style><h1>Inspector screenshot comparison</h1><p>${seen.size} states compared. ${failures.length} differences. Color-channel tolerance: 2. Duration and editor caret masked.</p>${rows}`);
  }
  assert.equal(failures.length, 0, "Visual differences; inspect tests/visual/output");
} finally {
  release?.();
  await browser.close();
  await new Promise(resolve => server.close(resolve));
}
