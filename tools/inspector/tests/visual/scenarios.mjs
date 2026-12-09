import assert from "node:assert/strict";
import {discovery, examples, responseExamples, uri} from "./fixtures.mjs";

export async function scenarios({page, reset, capture, fault}) {
  const methodPicker = page.getByLabel("Method", {exact: true});
  const methodButton = name => page.locator(`[data-method="${name}"]`);
  const method = async name => {
    if (await methodPicker.isVisible()) await methodPicker.selectOption(name);
    else await methodButton(name).click();
  };
  const display = name => page.getByRole("radio", {name, exact: true});
  const jsonMode = () => display("JSON").check();
  const cardMode = () => display("Summary").check();
  const edit = value => page.locator("#params").evaluate((node, value) => {
    node.value = typeof value === "string" ? value : JSON.stringify(value, null, 2);
    node.dispatchEvent(new Event("input", {bubbles: true}));
  }, value);
  const send = async () => {
    await page.locator("#send").click();
    await page.locator("#send").waitFor({state: "visible"});
    await page.waitForFunction(() => !document.getElementById("send").disabled);
  };
  const sendExample = async name => {
    const example = responseExamples[name];
    await method(example.method);
    if (example.params) await edit(example.params);
    fault(name);
    await send();
  };
  const lookup = async (label, name) => {
    await page.getByRole("button", {name: label, exact: true}).first().click();
    await capture(`${name}-open`);
    await page.locator("#lookup-actions button").first().click();
    await page.waitForFunction(() => document.getElementById("lookup-status").textContent.includes("values"));
    await page.locator("#lookup-query").fill("example");
    await capture(`${name}-fetched-search`);
    await page.locator("#lookup-close").click();
    await page.getByRole("button", {name: label, exact: true}).first().click();
    await capture(`${name}-cached`);
    await page.locator("#lookup-values button").first().click();
    await capture(`${name}-selected`);
  };

  for (const name of discovery.methods) {
    await reset();
    await method(name);
    await capture(`method-${name.replaceAll("/", "_")}`);
  }
  await reset();
  assert.equal(await display("JSON").isChecked(), true);
  assert.equal(await page.locator("#response-title").textContent(), "Example response");
  await cardMode();
  await sendExample("evidence");
  await page.locator("#response summary").filter({hasText: /^Evidence/}).click();
  await page.locator(".record-references dd").first().waitFor();
  assert.equal(await page.locator(".record-references dd").count(), 2);
  assert.equal(await page.locator(".record-references a,.record-references img,.record-references button").count(), 0);
  await capture("evidence-references-desktop");
  await page.setViewportSize({width: 390, height: 844});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await capture("evidence-references-mobile");
  await page.setViewportSize({width: 1440, height: 1000});
  await reset();
  await cardMode();
  await sendExample("file-link");
  assert.equal(await page.getByRole("button", {name: "Load preview (12.0 MB)", exact: true}).count(), 1);
  assert.equal(await page.locator("#response img, #response video, #response iframe").count(), 0);
  assert.equal(await page.locator("#response .entity-file summary").filter({hasText: /^Base64$/}).count(), 0);
  await capture("file-link-response");
  await page.getByRole("button", {name: "Load preview (12.0 MB)", exact: true}).click();
  await page.waitForFunction(() => document.querySelector("#response img")?.naturalWidth === 480);
  await capture("large-file-preview");
  await sendExample("preview-image");
  await page.waitForFunction(() => document.querySelector("#response img")?.naturalWidth === 480);
  assert.equal(await page.locator("#response button").count(), 0);
  await capture("image-preview");
  await page.setViewportSize({width: 390, height: 844});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await capture("image-preview-mobile");
  await page.setViewportSize({width: 1440, height: 1000});
  await sendExample("preview-unsupported");
  await page.getByText("Preview is not supported for this file type.", {exact: true}).waitFor();
  assert.equal(await page.locator("#response img,#response video,#response audio,#response iframe").count(), 0);
  await capture("unsupported-preview");
  await reset();
  await method("crafts/search");
  await page.getByRole("button", {name: "Add request field", exact: true}).click();
  await page.locator("#lookup-query").fill("limit");
  await capture("add-field-search");
  await page.locator("#lookup-values button").filter({hasText: /^limit/}).click();
  await page.getByRole("button", {name: "Edit query.text", exact: true}).click();
  await capture("free-text-edit");
  await page.getByRole("button", {name: "Add query field", exact: true}).click();
  await capture("nested-add");
  await page.locator("#lookup-values button").filter({hasText: /^case_sensitive/}).click();
  await page.getByRole("button", {name: "Edit query.case_sensitive", exact: true}).click();
  await capture("boolean-choices");
  await page.keyboard.press("Escape");
  await method("stores/resolve");
  await method("crafts/search");
  assert.match(await page.locator("#params").inputValue(), /case_sensitive/);
  await capture("restored-method-draft");
  await page.getByLabel("Request examples").selectOption("batch");
  await capture("batch-example");
  const first = JSON.parse(await page.locator("#params").inputValue())[0];
  await page.getByRole("button", {name: "Add request 2 field", exact: true}).click();
  await page.locator("#lookup-values button").filter({hasText: /^target/}).click();
  await page.getByRole("button", {name: "Edit request 2.target", exact: true}).click();
  await page.locator("#lookup-values code").filter({hasText: /^"content"$/}).click();
  assert.deepEqual(JSON.parse(await page.locator("#params").inputValue())[0], first);
  await capture("batch-edited");
  await page.getByRole("button", {name: "Fetch Store URIs for request 2", exact: true}).click();
  await page.getByRole("button", {name: "Fetch Store URIs", exact: true}).click();
  await page.waitForFunction(() => document.getElementById("lookup-status").textContent.includes("values"));
  await capture("batch-discovery");
  await page.locator("#lookup-values button").last().click();
  const edited = JSON.parse(await page.locator("#params").inputValue());
  assert.deepEqual(edited[0], first);
  assert.deepEqual(edited[1]["store_uris"], ["csp+demo://team/library"]);
  await page.setViewportSize({width: 390, height: 844});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await capture("batch-mobile");
  await page.setViewportSize({width: 1440, height: 1000});
  await send();
  await capture("batch-results");
  fault("batch-partial");
  await send();
  await capture("batch-partial-results");
  fault(null);

  for (const [name, label, key] of [
    ["stores/resolve", "Fetch Store URIs", "store"],
    ["crafts/fetch", "Fetch Craft URIs", "craft"],
    ["crafts/assets/fetch", "Fetch asset paths", "paths"],
    ["crafts/update", "Fetch index digest", "digest"],
  ]) {
    await reset(); await method(name); await lookup(label, key);
  }
  await page.getByRole("button", {name: "Fetch default revision files", exact: true}).click();
  await page.locator("#lookup-actions button").click();
  await page.waitForFunction(() => document.getElementById("file-status").textContent.includes("No update sent"));
  await capture("loaded-current-files");

  await reset(); await method("crafts/deprecate"); await send();
  assert.equal(await page.locator("#stdio-user").textContent(), "Stdio user github.com/alice");
  await capture("stdio-write-user");

  await reset(); await method("crafts/publish");
  const originalId = await page.getByLabel("Craft ID", {exact: true}).inputValue();
  await page.locator("#file-list button").filter({hasText: "CRAFT.md"}).click();
  await page.getByLabel("Store URI", {exact: true}).fill("csp+demo://team/library");
  assert.equal(await page.getByLabel("Craft URI", {exact: true}).inputValue(), `csp+demo://team/library#${originalId}`);
  const field = await page.getByLabel("Craft ID", {exact: true}).boundingBox();
  const icon = await page.getByRole("button", {name: "Generate another Craft ID", exact: true}).boundingBox();
  assert.ok(icon.x >= field.x && icon.x + icon.width <= field.x + field.width && icon.y >= field.y);
  await page.getByRole("button", {name: "Generate another Craft ID", exact: true}).click();
  await page.waitForFunction(id => document.querySelector(".publish-identity input:last-of-type") &&
    document.querySelectorAll(".publish-identity input")[1].value !== id, originalId);
  assert.equal(await page.getByLabel("Craft URI", {exact: true}).inputValue(), "csp+demo://team/library#craft_30c8df95ex9xqs8cb9pxsdmx4p");
  assert.match(await page.locator("#file-content").inputValue(), /id: craft_30c8df95ex9xqs8cb9pxsdmx4p/);
  await capture("publish-generated-id");
  await page.getByLabel("Craft ID", {exact: true}).fill(originalId);
  await page.getByLabel("Craft ID", {exact: true}).press("Tab");
  await page.waitForFunction(id => document.getElementById("file-content").value.includes(`id: ${id}`), originalId);
  await capture("publish-custom-id");
  await page.setViewportSize({width: 390, height: 844});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await capture("publish-identity-mobile");
  await page.setViewportSize({width: 1440, height: 1000});
  await reset(); await method("crafts/publish");
  await page.locator("#file-list button").filter({hasText: "CRAFT.md"}).click();
  await capture("craft-document-editor");
  await page.getByRole("button", {name: "+ New", exact: true}).click();
  await page.getByLabel("Bundle path", {exact: true}).fill("references/settings.yml");
  await capture("yaml-editor");
  await page.locator("#yaml-editor .cm-content").fill("name: edited\nprovenance:\n  - action: created\n");
  await capture("yaml-edited");
  await page.getByRole("button", {name: "+ New", exact: true}).click();
  await page.getByLabel("Bundle path", {exact: true}).fill("references/notes.txt");
  await page.getByLabel("File content", {exact: true}).fill("Hello, café.\n");
  await capture("new-file");
  await page.getByLabel("Encoding", {exact: true}).selectOption("base64");
  await capture("base64-conversion");
  await page.getByRole("button", {name: "Remove file", exact: true}).click();
  await page.getByLabel("Upload files", {exact: true}).setInputFiles({name: "binary.bin", mimeType: "application/octet-stream", buffer: Buffer.from([0, 255, 7])});
  await page.waitForFunction(() => document.getElementById("file-path").value === "assets/binary.bin");
  await capture("uploaded-file");
  const jsonEditor = page.getByRole("checkbox", {name: "Edit request as JSON"});
  await jsonEditor.check();
  await capture("publish-json-editor");
  await method("crafts/search");
  assert.equal(await jsonEditor.isVisible(), false);
  await method("crafts/update");
  assert.equal(await jsonEditor.isChecked(), true);
  await capture("update-json-editor");
  await method("crafts/publish");
  assert.equal(await jsonEditor.isChecked(), true);
  await jsonMode();
  await capture("file-request-preview");
  await jsonEditor.uncheck();
  await cardMode();
  await send();
  await page.setViewportSize({width: 1440, height: 1600});
  assert.equal(await page.evaluate(() => document.documentElement.scrollHeight <= innerHeight), true);
  await capture("write-result");
  await page.setViewportSize({width: 1440, height: 1000});

  for (const name of ["stores/resolve", "stores/search", "crafts/search", "crafts/fetch", "crafts/assets/fetch"]) {
    await reset(); await cardMode(); await method(name); await send();
    await capture(`response-${name.replaceAll("/", "_")}`);
    const details = page.locator("#response details");
    for (let i = 0; i < await details.count(); i++) await details.nth(i).evaluate(node => { node.open = true; });
    await capture(`expanded-${name.replaceAll("/", "_")}`);
    await jsonMode();
    await capture(`developer-${name.replaceAll("/", "_")}`);
    await display("Raw").check();
    await capture(`raw-${name.replaceAll("/", "_")}`);
  }
  for (const kind of ["backend", "local", "retryable", "lost", "malformed-display"]) {
    await reset(); await method(kind === "retryable" ? "crafts/deprecate" : "crafts/fetch");
    fault(kind); await send(); await capture(`failure-${kind}`);
  }
  await reset(); await cardMode();
  await sendExample("empty");
  await page.getByRole("heading", {name: "Hits · 0", exact: true}).waitFor();
  await capture("response-empty");
  await reset();
  await sendExample("large");
  await capture("response-large");
  const hits = page.locator("#json-response summary").filter({hasText: /^"hits":/});
  await hits.click();
  const longString = page.locator("#json-response .json-long-string").first();
  const summary = longString.locator("summary");
  const excerpt = summary.locator(".json-string");
  const fullValue = longString.locator(":scope > .json-string");
  await excerpt.waitFor();
  await summary.click();
  await fullValue.waitFor();
  assert.equal(await excerpt.isVisible(), false);
  assert.equal(await fullValue.textContent(), JSON.stringify(responseExamples.large.result.hits[0].store.browser_url));
  await summary.click();
  await excerpt.waitFor();
  assert.equal(await fullValue.isVisible(), false);

  await reset(); await method("crafts/fetch");
  await edit("{ incomplete");
  await send(); await capture("invalid-json");
  await edit({"craft_uri": uri});
  await jsonMode();
  fault("pending");
  await page.locator("#send").click();
  await page.waitForFunction(() => document.getElementById("request-state").textContent === "Sent");
  await capture("streamed-request-pending");
  fault("release");
  await page.waitForFunction(() => !document.getElementById("send").disabled);
  await capture("streamed-request-complete");

  await reset(); await method("crafts/update");
  await capture("update-request");

  await page.setViewportSize({width: 390, height: 844});
  await reset(); await method("stores/create");
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await capture("mobile-store-create");
  await method("stores/resolve"); await send();
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await capture("mobile-store-resolve");
  await reset(); await method("crafts/publish");
  await page.locator("#file-list button").filter({hasText: "CRAFT.md"}).click();
  await capture("mobile-craft-document-editor");
  await method("crafts/fetch"); await send();
  await capture("mobile-craft-fetch");

  await page.setViewportSize({width: 320, height: 568});
  await reset(); await method("crafts/publish");
  assert.deepEqual(await methodPicker.locator("optgroup").evaluateAll(groups => groups.map(group => group.label)),
    ["Read only", "Write actions"]);
  await page.getByLabel("Store URI", {exact: true}).fill("csp+demo://mobile/draft");
  await method("crafts/fetch"); await method("crafts/publish");
  assert.equal(await page.getByLabel("Store URI", {exact: true}).inputValue(), "csp+demo://mobile/draft");
  const fileList = await page.locator(".file-sidebar").boundingBox();
  const fileEditor = await page.locator(".file-pane").boundingBox();
  assert.equal(fileList.width, fileEditor.width);
  assert.ok(fileList.y + fileList.height <= fileEditor.y);
  assert.equal(await page.locator("#yaml-editor .cm-scroller").evaluate(node => node.scrollWidth <= node.clientWidth), true);
  await capture("mobile-narrow-publish");
  for (const width of [320, 500, 700, 701, 768, 1024, 1100, 1101]) {
    await page.setViewportSize({width, height: 768});
    assert.equal(await page.evaluate(() => document.scrollingElement.scrollWidth <= innerWidth), true, `${width}px viewport`);
    const sendButton = await page.locator("#send").boundingBox();
    assert.ok(sendButton.x + sendButton.width <= width, `Send button at ${width}px`);
  }
  assert.equal(await methodButton("crafts/publish").getAttribute("aria-current"), "true");
  await method("stores/resolve");
  await page.setViewportSize({width: 320, height: 568});
  assert.equal(await methodPicker.inputValue(), "stores/resolve");

  await page.setViewportSize({width: 1440, height: 440});
  await reset(); await method("crafts/fetch");
  await edit(Array.from({length: 20}, () => ({craft_uri: uri})));
  await display("Raw").check();
  await send();
  const panes = [".sidebar-body", ".request-body", "#raw-response"];
  const offsets = () => page.evaluate(panes => panes.map(selector => document.querySelector(selector).scrollTop), panes);
  for (const [index, selector] of panes.entries()) {
    const before = await offsets();
    const {x, y, height} = await page.locator(selector).boundingBox();
    await page.mouse.move(x + 2, y + height / 2);
    await page.mouse.wheel(0, 240);
    await page.waitForFunction(({selector, top}) => document.querySelector(selector).scrollTop > top,
      {selector, top: before[index]});
    const after = await offsets();
    assert.deepEqual(after.map((top, pane) => pane === index ? before[pane] : top), before);
  }
  assert.equal(await page.evaluate(() => document.scrollingElement.scrollHeight), 440);
  await page.setViewportSize({width: 390, height: 440});
  await page.evaluate(() => window.scrollTo(0, document.scrollingElement.scrollHeight));
  assert.ok(await page.evaluate(() => window.scrollY > 0));
}
