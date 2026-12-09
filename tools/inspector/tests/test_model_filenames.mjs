import assert from "node:assert/strict";
import {test} from "node:test";
import {createTestInspector} from "./support/application.mjs";

test("server-provided filenames drive file drafts, previews and error guidance per Inspector", () => {
  const calls = [];
  const custom = {craftDocument: "entry.md", craftManifest: "integrity.json", craftIndex: "publication.json"};
  const first = createTestInspector((...args) => calls.push(args), {filenames: custom});
  const second = createTestInspector((...args) => calls.push(args));
  try {
    const {inspector} = first;
    assert.deepEqual(inspector.state.filenames, custom);
    assert.equal(second.inspector.state.filenames.craftDocument, "CRAFT.md");
    inspector.state.examples["crafts/update"] = {
      revision: {
        document: "---\nname: example\n---\n# Example\n",
        assets: {"references/example.txt": {text: "example"}},
      },
    };
    inspector.methods.select("crafts/update");
    assert.deepEqual(inspector.state.fileDraft.files.map(file => file.path), [custom.craftDocument, "references/example.txt"]);
    assert.equal(inspector.state.fileDraft.files[inspector.state.fileIndex].path, custom.craftDocument);
    const preview = JSON.parse(inspector.ui.previewRawNode.textContent);
    assert.ok(!Object.hasOwn(preview.params.revision.assets, custom.craftManifest));
    assert.match(inspector.response.guidance("InvalidStoredData", undefined, {}, "craft_metadata"), /entry\.md/);
    assert.match(inspector.response.guidance("InvalidStoredData", undefined, {}, "craft_manifest"), /integrity\.json/);
    assert.match(inspector.response.guidance("InvalidParameter", "not_in_revision", {}, "craft_index"), /publication\.json/);
    assert.deepEqual(calls, []);
  } finally {
    first.dom.window.close();
    second.dom.window.close();
  }
});
