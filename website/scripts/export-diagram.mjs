#!/usr/bin/env node
/**
 * Export all D3 diagram data modules as static SVG files.
 *
 * Auto-discovers every *-data.mjs file under src/components/ and renders each
 * one server-side via jsdom. Each module must export { W, H, VB } plus exactly
 * one function whose name starts with "draw".
 *
 * Output SVGs are written to docs/assets/ using the module's base name
 * (e.g. csp-cheatsheet-data.mjs → docs/assets/csp-cheatsheet.svg).
 *
 * Usage:
 *   node website/scripts/export-diagram.mjs [output-dir]
 *     default output-dir: docs/assets/
 *
 * Requires NODE_PATH=website/node_modules (for d3 + jsdom).
 */

import { createRequire } from 'module';
import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, '..', '..');
const COMPONENTS_DIR = path.resolve(__dirname, '..', 'src', 'components');

const outputDir = process.argv[2]
  ? path.resolve(process.argv[2])
  : path.join(ROOT, 'docs', 'assets');

const websiteRequire = createRequire(path.resolve(__dirname, '..', 'package.json'));
const { JSDOM } = websiteRequire('jsdom');
const d3 = websiteRequire('d3');
const sharp = websiteRequire('sharp');
const { canonicalRepository } = websiteRequire('./documentation-sources.js');

// Target pixel width for the PNG companions. Rasterizing far above this wastes
// megabytes and looks soft once the viewer scales it back down.
const PNG_WIDTH = 2500;

const { version: cspVersion } = JSON.parse(
  fs.readFileSync(path.join(ROOT, 'implementations/plugins/csp/.claude-plugin/plugin.json'), 'utf8'),
);

// CSP mark, inlined rather than referenced: a strict-CSP viewer and GitHub's
// SVG sanitiser both drop external references, and the PNG step would have to
// resolve the path too. Diagrams that do not show a logo ignore it.
let logo = null;
try {
  const raw = fs.readFileSync(path.join(ROOT, 'docs', 'logos', 'implementation', 'csp-implementation-icon.svg'), 'utf8');
  const inner = raw
    .replace(/^[\s\S]*?<svg[^>]*>/, '')
    .replace(/<filter\b[\s\S]*?<\/filter>/gi, '')
    .replace(/\sfilter=(['"])[^'"]*\1/gi, '')
    .replace(/^[ \t]+$/gm, '')
    .replace(/<\/svg>\s*$/, '')
    .trim();
  logo = {
    viewBox: (raw.match(/viewBox="([^"]+)"/) || [])[1] || '0 0 100 100',
    inner,
  };
} catch {
  console.warn('docs/logos/implementation/csp-implementation-icon.svg unreadable; diagrams will render without a logo');
}

function assertPortableSvg(svgContent, outputPath) {
  const svgElements = svgContent.match(/<svg\b/gi) || [];
  if (svgElements.length !== 1) {
    throw new Error(`${outputPath}: exported SVG must have exactly one <svg> element`);
  }
  const unsupported = svgContent.match(/<(script|foreignObject|filter)\b/i);
  if (unsupported) {
    throw new Error(`${outputPath}: exported SVG contains nonportable <${unsupported[1]}> markup`);
  }
}

function toAriaLabel(basename) {
  return basename
    .split('-')
    .map(w => w.charAt(0).toUpperCase() + w.slice(1))
    .join(' ') + ' Diagram';
}

async function exportDiagram(dataFile) {
  const mod = await import(dataFile);
  const { W, H, VB } = mod;

  const drawFn = Object.entries(mod).find(([k, v]) => k.startsWith('draw') && typeof v === 'function');
  if (!drawFn) {
    console.warn(`Skipping ${path.basename(dataFile)}: no draw* export found`);
    return;
  }
  const [, draw] = drawFn;

  const basename = path.basename(dataFile).replace(/-data\.mjs$/, '');
  const outputPath = path.join(outputDir, `${basename}.svg`);
  const ariaLabel = toAriaLabel(basename);

  const dom = new JSDOM('<!DOCTYPE html><html><body></body></html>');
  const body = d3.select(dom.window.document.body);

  const svg = body.append('svg')
    .attr('xmlns', 'http://www.w3.org/2000/svg')
    .attr('viewBox', VB)
    .attr('width', W)
    .attr('height', H)
    .attr('aria-label', ariaLabel);

  draw(svg, d3, { interactive: false, version: cspVersion, logo, repository: canonicalRepository });

  const svgContent = body.html();
  assertPortableSvg(svgContent, outputPath);
  fs.mkdirSync(outputDir, { recursive: true });
  fs.writeFileSync(outputPath, svgContent);
  console.log(`Exported: ${outputPath}`);

  const pngPath = path.join(outputDir, 'png', `${basename}.png`);
  fs.mkdirSync(path.dirname(pngPath), { recursive: true });
  // librsvg resolves density against 72 dpi, not 96.
  const density = Math.round(72 * (PNG_WIDTH / W));
  await sharp(Buffer.from(svgContent), { density }).png().toFile(pngPath);
  console.log(`Exported: ${pngPath}`);
}

async function main() {
  const dataFiles = fs.readdirSync(COMPONENTS_DIR)
    .filter(f => f.endsWith('-data.mjs'))
    .map(f => path.join(COMPONENTS_DIR, f));

  if (dataFiles.length === 0) {
    console.error(`No *-data.mjs files found in ${COMPONENTS_DIR}`);
    process.exit(1);
  }

  await Promise.all(dataFiles.map(exportDiagram));
}

main().catch(err => { console.error(err); process.exit(1); });
