#!/usr/bin/env node
/**
 * Render the CSP architecture image as SVG and PNG.
 *
 * Writes docs/assets/csp-architecture.svg and a 2160x2700 PNG
 * (4:5, sized for social posts) next to it.
 *
 * Usage: make architecture-image
 * Requires rsvg-convert (librsvg).
 */

import { readFileSync, writeFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const logos = join(here, '..', '..', 'docs', 'logos');
const output = join(here, '..', '..', 'docs', 'assets', 'csp-architecture');

const W = 1080;
const H = 1350;
const X1 = 72;
const XR = 1008;
const C = {
  ink: '#111827',
  body: '#374151',
  muted: '#6b7280',
  soft: '#9ca3af',
  hair: '#e5e7eb',
  dash: '#b4b4be',
};
const NEUTRAL = { fill: '#f4f4f6', title: C.body, dash: C.dash, inner: '#f4f4f6' };
const TINT = {
  store: NEUTRAL,
  protocol: { fill: '#e0e7ff', title: C.body, dash: '#a5b4fc', inner: '#eef2ff' },
  kit: NEUTRAL,
};
const FONT = "'Helvetica Neue', Helvetica, Arial, sans-serif";
const out = [];
const add = (s) => out.push(s);

// Quicksand Bold outlines taken from the banner, so the wordmark renders without the font installed.
function wordmark(x, baseline, capHeight) {
  const banner = readFileSync(join(logos, 'protocol/craft-sharing-protocol-banner.svg'), 'utf8');
  const glyphs = Object.fromEntries([...banner.matchAll(/<path id="glyph-(\w)" d="([^"]+)"/g)].map((m) => [m[1], m[2]]));
  const uses = [...banner.matchAll(/<use href="#glyph-(\w)" x="([-\d.]+)"/g)];
  const scale = capHeight / 71.5;
  const paths = uses.map(([, g, gx]) => `<path transform="translate(${gx} 0)" d="${glyphs[g]}"/>`).join('');
  return `<g transform="translate(${x + 4 * scale} ${baseline}) scale(${scale})" fill="${C.ink}">${paths}</g>`;
}

const logo = (file, x, y, w, h) => {
  const data = readFileSync(join(logos, file)).toString('base64');
  add(`<image x="${x}" y="${y}" width="${w}" height="${h}" href="data:image/svg+xml;base64,${data}"/>`);
};
const text = (x, y, str, { size = 28, weight = 400, fill = C.ink, anchor = 'start' } = {}) =>
  add(`<text x="${x}" y="${y}" font-family="${FONT}" font-size="${size}" font-weight="${weight}" fill="${fill}" text-anchor="${anchor}">${str}</text>`);
const rect = (x, y, w, h, { fill = 'none', stroke = 'none', width = 0, rx = 0, dashed = false } = {}) =>
  add(`<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${rx}" fill="${fill}" stroke="${stroke}" stroke-width="${width}"${dashed ? ' stroke-dasharray="8 6"' : ''}/>`);
const line = (x1, y1, x2, y2) => add(`<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${C.hair}" stroke-width="2"/>`);
const upArrow = (x, y1, y2) =>
  add(`<path d="M${x} ${y1} V${y2} M${x - 8} ${y1 + 8} L${x} ${y1} L${x + 8} ${y1 + 8}" fill="none" stroke="${C.soft}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>`);
const mark = (x, y, kind, r = 10) => {
  if (kind === 'det') add(`<circle cx="${x}" cy="${y}" r="${r}" fill="${C.ink}"/>`);
  else add(`<circle cx="${x}" cy="${y}" r="${r - 1.25}" fill="#fff" stroke="${C.ink}" stroke-width="2.5"/>`);
  if (kind === 'hyb') add(`<path d="M${x} ${y - r} A${r} ${r} 0 0 0 ${x} ${y + r} Z" fill="${C.ink}"/>`);
};
const hexPath = readFileSync(join(logos, 'concepts/csp-craft-mark.svg'), 'utf8').match(/<path d="([^"]+)"/)[1];
const hex = (x, y, size) =>
  add(`<path transform="translate(${x - size / 2} ${y - size / 2}) scale(${size / 100})" d="${hexPath}" fill="${C.ink}"/>`);

const P = 14;
const HD = 50;
const GAP = 10;
const ROW = 66;
const FLOW = 44;
const inner = XR - X1 - 2 * P;
const byoW = ((inner - 2 * GAP) / 3) * 0.8;
const refW = (inner - 2 * GAP - byoW) / 2;
const cx = (i) => X1 + P + i * (refW + GAP);
const span = (n) => (n === 3 ? inner : n * refW + (n - 1) * GAP);
const AX = (X1 + XR) / 2;

const panel = (y, h, title, tint, kind) => {
  rect(X1, y, XR - X1, h, { fill: tint.fill, rx: 24 });
  text(X1 + P + 6, y + 35, title, { size: 23, weight: 700, fill: tint.title });
  if (kind) mark(XR - P - 18, y + 27, kind);
};
const box = (x, y, w, h) => rect(x, y, w, h, { fill: '#fff', rx: 14 });
const byo = (x, y, w, h, title, tint, size = 24) => {
  rect(x + 1, y + 1, w - 2, h - 2, { stroke: tint.dash, width: 2, rx: 14, dashed: true });
  text(x + 22, y + h / 2 + size * 0.36, `or ${title}`, { size, weight: 500, fill: C.muted });
};
const named = (x, y, w, h, title) => {
  box(x, y, w, h);
  text(x + 22, y + h / 2 + 10, title, { size: 28, weight: 700 });
};
const flow = (y) => upArrow(AX, y + 10, y + 34);

add(`<rect width="${W}" height="${H}" fill="#fff"/>`);
logo('protocol/craft-sharing-protocol-banner.svg', X1 - 75, 50, 600, 118.5);
hex(X1 + 14, 201, 28);
text(X1 + 40, 210, 'A craft is reusable knowledge your agents capture and share.', { size: 26, fill: C.body });
let y = 252;

panel(y, HD + ROW + P, 'Craft store backends', TINT.store, 'det');
named(cx(0), y + HD, refW, ROW, 'File');
named(cx(1), y + HD, refW, ROW, 'GitHub');
byo(cx(2), y + HD, byoW, ROW, 'your backend', TINT.store);
y += HD + ROW + P;

flow(y);
y += FLOW;

const protoH = 86;
panel(y, HD + protoH + GAP + ROW + P, 'Protocol and SDK', TINT.protocol, 'det');
const pY = y + HD;
rect(cx(0) + 1.5, pY + 1.5, span(3) - 3, protoH - 3, { fill: '#fff', stroke: C.ink, width: 3, rx: 14 });
logo('protocol/craft-sharing-protocol.svg', cx(0) + 22, pY + 19, 48, 48);
add(wordmark(cx(0) + 86, pY + 56, 27));
text(cx(0) + span(3) - 22, pY + 54, 'JSON-RPC 2.0', { size: 23, weight: 600, anchor: 'end' });
const sy = pY + protoH + GAP;
named(cx(0), sy, span(2), ROW, 'Python SDK');
byo(cx(2), sy, byoW, ROW, 'any language', TINT.protocol);
y = sy + ROW + P;

flow(y);
y += FLOW;

const ISO = 172;
panel(y, HD + ROW + GAP + ISO + GAP + ROW + P, 'CSP Agent Kit', TINT.kit);
const cy = y + HD;
named(cx(0), cy, span(2), ROW, 'CSP CLI');
mark(cx(0) + span(2) - 30, cy + ROW / 2, 'det');

const iy = cy + ROW + GAP;
box(cx(0), iy, span(2), ISO);
text(cx(0) + 22, iy + 34, 'Safety checks', { size: 23, weight: 700, fill: C.body });
text(cx(0) + span(2) - 22, iy + 33, 'in isolated agents', { size: 23, fill: C.muted, anchor: 'end' });
const childW = (span(2) - 2 * 14 - GAP) / 2;
const chY = iy + 48;
const chH = 62;
for (const [i, [title, sub]] of [['Cleaning', 'private details'], ['Auditing', 'prompt injection']].entries()) {
  const x = cx(0) + 14 + i * (childW + GAP);
  rect(x, chY, childW, chH, { fill: TINT.kit.inner, rx: 10 });
  text(x + 18, chY + 27, title, { size: 23, weight: 700 });
  mark(x + childW - 26, chY + 20, 'hyb');
  text(x + 18, chY + 52, sub, { size: 23, fill: C.muted });
}
const ownY = chY + chH + 8;
rect(cx(0) + 15, ownY + 1, span(2) - 30, 38, { stroke: TINT.kit.dash, width: 2, rx: 10, dashed: true });
text(cx(0) + 32, ownY + 28, 'or your own checks', { size: 23, weight: 500, fill: C.muted });

const py = iy + ISO + GAP;
named(cx(0), py, span(2), ROW, 'Plugin');
mark(cx(0) + span(2) - 30, py + ROW / 2, 'llm');
text(cx(0) + 140, py + ROW / 2 + 9, 'skills and hooks', { size: 23, fill: C.muted });
byo(cx(2), cy, byoW, py + ROW - cy, 'your agent kit', TINT.kit);
y = py + ROW + P;

flow(y);
y += FLOW;

const agentH = 66;
rect(X1 + 1, y + 1, XR - X1 - 2, agentH - 2, { stroke: C.dash, width: 2, rx: 20, dashed: true });
text(X1 + P + 22, y + agentH / 2 + 10, 'Bring your own agent', { size: 28, weight: 500, fill: C.muted });
mark(XR - P - 18, y + agentH / 2, 'llm');
y += agentH;

const divY = y + 44;
line(X1, divY, XR, divY);
const ly = divY + 46;
let lx = X1 + 10;
// Label widths measured in Helvetica Neue at 23px, so the legend gaps stay even.
for (const [kind, label, w] of [['det', 'Deterministic', 134], ['llm', 'Uses an LLM', 135], ['hyb', 'Hybrid', 66]]) {
  mark(lx, ly - 8, kind);
  text(lx + 22, ly, label, { size: 23, fill: C.muted });
  lx += 22 + w + 56;
}

writeFileSync(`${output}.svg`, `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">\n${out.join('\n')}\n</svg>\n`);
execFileSync('rsvg-convert', ['-w', String(W * 2), '-o', `${output}.png`, `${output}.svg`]);
