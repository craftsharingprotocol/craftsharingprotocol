import {build} from "esbuild";
import {readFile, writeFile} from "node:fs/promises";
import {dirname, join, resolve} from "node:path";
import {fileURLToPath} from "node:url";

const root = dirname(fileURLToPath(import.meta.url));
export async function buildEditor(write = true) {
  const result = await build({
    absWorkingDir: root,
    entryPoints: ["src/csp_inspector/yaml-editor.js"],
    outfile: "src/csp_inspector/yaml-editor.bundle.js",
    bundle: true, minify: true, format: "iife", legalComments: "none", metafile: true, write: false,
    banner: {js: "/*! CodeMirror editor. License notices: yaml-editor.LICENSE.txt */"},
  });
  const packages = new Map();
  for (const input of Object.keys(result.metafile.inputs).filter(path => path.startsWith("node_modules/"))) {
    const parts = input.split("/");
    const directory = join(root, ...parts.slice(0, parts[1].startsWith("@") ? 3 : 2));
    if (packages.has(directory)) continue;
    const metadata = JSON.parse(await readFile(join(directory, "package.json"), "utf8"));
    packages.set(directory, `${metadata.name} ${metadata.version}\n${await readFile(join(directory, "LICENSE"), "utf8")}`);
  }
  const licenses = [...packages.values()].sort().join("\n\n");
  if (write) {
    await writeFile(result.outputFiles[0].path, result.outputFiles[0].contents);
    await writeFile(join(root, "src/csp_inspector/yaml-editor.LICENSE.txt"), licenses);
  }
  return {bundle: result.outputFiles[0].text, licenses};
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) await buildEditor();
