/**
 * CSP Cheatsheet shared data, layout, and drawing logic.
 *
 * Single source of truth consumed by:
 *   1. CspCheatsheet.jsx           (semantic HTML documentation)
 *   2. scripts/export-diagram.mjs  (jsdom/Node, static SVG + PNG)
 *
 * Regenerate the published asset after editing anything here:
 *   NODE_PATH=website/node_modules node website/scripts/export-diagram.mjs
 * implementations/plugins/docs/cheatsheet.md embeds the HTML component. The exported image
 * remains available for contexts that need a standalone asset.
 *
 * Content covers the four things a new user needs: the install sequence, the
 * three-command daily loop, the secondary skills, and the context CSP puts in
 * every session.
 *
 * Laid out portrait. Install notes sit under their command rather than in a
 * second column, which is what previously forced the canvas wide and left the
 * right edge of every card empty.
 */

// ─── Install steps ──────────────────────────────────────────────────────────
// kind: 'shell' renders a `$` prefix, 'agent' renders a `›` prefix.
const INSTALL = [
  {
    chips: [{ kind: 'shell', text: 'gh auth login --hostname github.com' }],
    note: [[{ t: 'One-time GitHub login, needed for GitHub stores.' }]],
  },
  {
    chips: [
      { kind: 'shell', text: 'claude' },
      { sep: 'then' },
      { kind: 'agent', text: 'Install the csp plugin from ', withRepository: true, plain: true },
    ],
    note: [[{ t: 'Installs the skills, the agents, and the session hooks.' }]],
  },
  {
    chips: [
      { kind: 'agent', text: '/reload-plugins' },
      { sep: 'then' },
      { kind: 'agent', text: '/csp:setup' },
    ],
    note: [
      [{ t: 'Reloads the plugin, then installs the CLI if it is missing, creates your' }],
      [{ t: 'workspace (' }, { t: '~/.csp/', mono: true }, { t: ') and draft identity, and can configure permissions.' }],
    ],
  },
  {
    chips: [{ kind: 'agent', text: '/csp:connect https://github.com/craftsharingprotocol/csp-demo-store as source+destination' }],
    note: [
      [{ t: 'Registers the GitHub backend, then adds the store as an untrusted source' }],
      [{ t: 'and a publishing destination. Add as many stores as you like.' }],
    ],
  },
  {
    chips: [{ kind: 'agent', text: '/csp:connect create local store alias local' }],
    note: [
      [{ t: 'Optional. Creates a store on this machine for crafts you want to keep local,' }],
      [{ t: 'like a memory system, or to try out locally before sharing with a team.' }],
      [{ t: 'Registers the file backend and adds it as a source and destination.' }],
    ],
  },
];

const INSTALL_STEP_PAD = 14, INSTALL_NOTE_LH = 15, INSTALL_CHIP_H = 24;
const INSTALL_CARD_H = INSTALL.reduce(function(h, step) {
  return h + INSTALL_CHIP_H + step.note.length * INSTALL_NOTE_LH + INSTALL_STEP_PAD;
}, 0) - INSTALL_STEP_PAD + 24;
const INSTALL_GROWTH = INSTALL_CARD_H - 222;

// ─── Definitions ───────────────────────────────────────────────────────────────────────────
// One left-aligned line per concept (term: gloss), in the order a new user
// meets them: workspace, store, craft.
const DEFINITIONS = [
  [
    { t: 'craft', b: true },
    { t: ': a reusable guide from something you learned. It says when it applies and how to check it.' },
  ],
  [
    { t: 'store', b: true },
    { t: ': where published crafts live (GitHub or local). A source to read crafts from, a destination to publish to, or both.' },
  ],
  [
    { t: 'workspace', b: true }, { t: ': your local ' }, { t: '~/.csp/', mono: true },
    { t: ' folder. Holds your drafts, settings, and connections to stores.' },
  ],
];
const DEFS_LH = 17;
const DEFS_GROWTH = (DEFINITIONS.length - 1) * DEFS_LH + 6;

// ─── Canvas ──────────────────────────────────────────────────────────────────
// Every fixed y from "install" on down (section headers, card tops) carries
// SECTION_SHIFT relative to the pre-tagline layout, so the rest of the
// sheet's rhythm moves as one unit. The definitions line above it is
// positioned independently (see its own literal y below) since it collapsed
// from 3 stacked sentences to 1, decoupling its height from this shift.
const CONTEXT_CARD_H = 74;
const CLI_CARD_H = 44;
const CLI_GROWTH = 18 + CLI_CARD_H + 26;
const W = 700, H = 840 + CLI_GROWTH + INSTALL_GROWTH + DEFS_GROWTH;
const SECTION_SHIFT = -2 + DEFS_GROWTH;
const VB = `0 0 ${W} ${H}`;
const FF = "'Inter', system-ui, sans-serif";
const MF = "'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace";

// ─── Color palette (shared with the other CSP diagrams) ─────────────────────
const PAL = {
  bg:        '#f8fafc',
  card:      '#ffffff',
  cardBdr:   '#e2e8f0',
  title:     '#0f172a',
  subtitle:  '#64748b',
  body:      '#374151',
  rule:      '#f1f5f9',
  hookText:  '#4338ca',
  hookStroke:'#818cf8',
  green:     '#16a34a',   // ends up in my workspace
  cyan:      '#0ea5e9',   // goes out to the team
  violet:    '#9333ea',   // comes in from a peer's store
  slate:     '#475569',
  amber:     '#d97706',   // section 1 rail: the one warm hue, reads as "start here"
  neutral:   '#94a3b8',   // section 4 rail: passive, so it stays desaturated
  // terminal chip
  chipBg:    '#0f172a',
  chipText:  '#e2e8f0',
  chipCmd:   '#86efac',
  chipFlag:  '#7dd3fc',
  chipShell: '#a5b4c8',
  chipInAgent: '#a5b4fc',
};

// ─── Layout ─────────────────────────────────────────────────────────────────
const M = 24;                    // page margin
const CW = W - M * 2;            // content width
const COL_GAP = 22;
const COL_W = (CW - COL_GAP * 2) / 3;
const CHIP_FS = 11.5;            // command chip font size
const CHW = CHIP_FS * 0.6;       // monospace advance
const CHIP_PAD = 11;
const CHIP_H = 24;
const CARD_R = 14;

// ─── Tagline ─────────────────────────────────────────────────────────────────
const TAGLINE = 'Build shared context for AI agents.';


// ─── The daily loop ─────────────────────────────────────────────────────────
const LOOP = [
  {
    name: 'Discover', color: PAL.violet, icon: 'search', cmd: '/csp:discover',
    lines: ['Find a craft from you or a', 'teammate for a problem you\'re', 'stuck on. Try it in session.'],
  },
  {
    name: 'Capture', color: PAL.green, icon: 'plus', cmd: '/csp:capture',
    lines: ['What you just resolved,', 'saved as a draft in', 'your workspace.'],
  },
  {
    name: 'Share', color: PAL.cyan, icon: 'share', cmd: '/csp:share',
    lines: ['Your reviewed draft lands', 'in a store you choose, ready', 'to discover and reuse.'],
  },
];

// ─── CLI commands ───────────────────────────────────────────────────────────
const CLI_COMMANDS = [
  { label: 'Get CLI help:', cmd: 'csp --help' },
  { label: 'View a craft:', cmd: 'csp craft show <CraftUri>' },
];

// ─── Secondary skills ───────────────────────────────────────────────────────
const EXTRAS = [
  {
    cmd: '/csp:capture', color: PAL.green,
    lines: ['With no argument, mines saved sessions into', 'multiple draft crafts in one pass.', 'You review before sharing.'],
  },
  {
    cmd: '/csp:issue', color: PAL.slate,
    lines: ['File a bug or feature', 'request on the CSP tracker.'],
  },
];

// ─── What CSP puts in context ───────────────────────────────────────────────
// Ordered to mirror the loop in section 2 -- find first, then capture -- with
// the library you end up with last, which the note below it then qualifies.
const CONTEXT = [
  {
    label: 'Discover reminder', dot: PAL.violet,
    lines: [
      [{ t: 'Check known stores before' }],
      [{ t: 'guessing, and after an error.' }],
    ],
  },
  {
    label: 'Craft hint', dot: PAL.green,
    lines: [
      [{ t: 'An in-session message when' }],
      [{ t: 'something is worth ' }, { t: '/csp:capture', mono: true }, { t: '.' }],
    ],
  },
  {
    label: 'Craft content', dot: PAL.slate,
    lines: [
      [{ t: 'Added only when you use' }],
      [{ t: 'a craft, never up front.' }],
    ],
  },
];

// ─── Loop icon primitives ─────────────────────────────────────────────────────
const LOOP_ICONS = {
  search: [
    { type: 'circle', attrs: { cx: -1, cy: -1, r: 5.4, fill: 'none', stroke: 'currentColor', strokeWidth: 2.2 } },
    { type: 'line', attrs: { x1: 3, y1: 3, x2: 7, y2: 7, stroke: 'currentColor', strokeWidth: 2.4, strokeLinecap: 'round' } },
  ],
  plus: [
    { type: 'circle', attrs: { r: 7.4, fill: 'none', stroke: 'currentColor', strokeWidth: 2 } },
    { type: 'line', attrs: { x1: -3.6, y1: 0, x2: 3.6, y2: 0, stroke: 'currentColor', strokeWidth: 2, strokeLinecap: 'round' } },
    { type: 'line', attrs: { x1: 0, y1: -3.6, x2: 0, y2: 3.6, stroke: 'currentColor', strokeWidth: 2, strokeLinecap: 'round' } },
  ],
  share: [
    { type: 'circle', attrs: { cx: -5.5, cy: 0, r: 3, fill: 'currentColor' } },
    { type: 'circle', attrs: { cx: 5.5, cy: -5, r: 3, fill: 'currentColor' } },
    { type: 'circle', attrs: { cx: 5.5, cy: 5, r: 3, fill: 'currentColor' } },
    { type: 'line', attrs: { x1: -3.6, y1: -1, x2: 3.6, y2: -4, stroke: 'currentColor', strokeWidth: 2 } },
    { type: 'line', attrs: { x1: -3.6, y1: 1, x2: 3.6, y2: 4, stroke: 'currentColor', strokeWidth: 2 } },
  ],
};

// ─── Canonical scene ───────────────────────────────────────────────────────────────
function versionLabel(version) {
  if (!version) return null;
  const parts = String(version).split('.');
  return 'v' + (parts.length >= 2 ? parts[0] + '.' + parts[1] + '.x' : version);
}

function installSteps(repository) {
  if (!repository) throw new Error('The cheatsheet needs the repository to install the plugin from');
  return INSTALL.map(step => ({
    ...step,
    chips: step.chips.map(chip => chip.withRepository ? { ...chip, text: chip.text + repository } : chip),
  }));
}

function buildCheatsheetScene(opts) {
  const options = opts || {};
  return {
    canvas: {
      width: W,
      height: H,
      viewBox: VB,
      margin: M,
      contentWidth: CW,
      columnGap: COL_GAP,
      columnWidth: COL_W,
    },
    typography: { body: FF, mono: MF },
    palette: PAL,
    metrics: {
      cardRadius: CARD_R,
      accentWidth: 5,
      chipHeight: CHIP_H,
      chipPadding: CHIP_PAD,
      chipFontSize: CHIP_FS,
      iconSize: 18,
    },
    title: {
      text: 'CSP Agent Kit Cheatsheet',
      y: 26,
      tagline: TAGLINE,
      definitions: DEFINITIONS,
      logo: { x: M, y: 9, size: 54 },
      version: versionLabel(options.version),
    },
    icons: LOOP_ICONS,
    sections: {
      install: {
        number: 1,
        label: 'INSTALL',
        headerY: 114 + SECTION_SHIFT,
        legend: { shell: 'your shell', agent: 'your AI agent' },
        card: { x: M, y: 132 + SECTION_SHIFT, width: CW, height: INSTALL_CARD_H, accent: PAL.amber },
        items: installSteps(options.repository),
      },
      loop: {
        number: 2,
        label: 'THE LOOP',
        headerY: 380 + SECTION_SHIFT + INSTALL_GROWTH,
        card: { y: 398 + SECTION_SHIFT + INSTALL_GROWTH, height: 140 },
        items: LOOP,
      },
      extras: {
        number: 3,
        label: 'PLUGIN COMMANDS',
        headerY: 564 + SECTION_SHIFT + INSTALL_GROWTH,
        card: { y: 582 + SECTION_SHIFT + INSTALL_GROWTH, height: 106 },
        items: EXTRAS,
      },
      cli: {
        number: 4,
        label: 'CLI COMMANDS',
        headerY: 714 + SECTION_SHIFT + INSTALL_GROWTH,
        card: { x: M, y: 732 + SECTION_SHIFT + INSTALL_GROWTH, width: CW, height: CLI_CARD_H, accent: PAL.slate },
        items: CLI_COMMANDS,
      },
      context: {
        number: 5,
        label: 'WHAT CSP ADDS TO YOUR AGENT\'S CONTEXT',
        headerY: 714 + SECTION_SHIFT + INSTALL_GROWTH + CLI_GROWTH,
        card: { x: M, y: 732 + SECTION_SHIFT + INSTALL_GROWTH + CLI_GROWTH, width: CW, height: CONTEXT_CARD_H, accent: PAL.neutral },
        items: CONTEXT,
      },
    },
    footer: {
      credit: 'ServiceNow AI Research 2026',
    },
  };
}

// ─── Text helpers ───────────────────────────────────────────────────────────
/**
 * Keep spacing intact for text split across tspans. Renderers trim leading and
 * trailing whitespace per tspan, so a space that carries meaning at a segment
 * boundary is lost without this. Set as a literal attribute rather than through
 * d3's `attr('xml:space', ...)`, whose namespaced attribute the jsdom HTML
 * serializer in the static export drops.
 */
function preserveSpace(el) {
  el.each(function() { this.setAttribute('xml:space', 'preserve'); });
  return el;
}

/**
 * Render one line built from {t, mono, b} segments as a single <text> with
 * tspans. Advance is left to the renderer, so no width math is needed.
 * `mono` sets the code face; `b` emphasises a term being defined.
 */
function richLine(g, x, y, segments, opts) {
  const o = opts || {};
  const el = preserveSpace(g.append('text'))
    .attr('x', x).attr('y', y)
    .attr('dominant-baseline', 'central')
    .attr('font-size', o.size || 11)
    .attr('font-weight', o.weight || '400')
    .attr('font-family', FF)
    .attr('fill', o.fill || PAL.body);
  if (o.anchor) el.attr('text-anchor', o.anchor);
  segments.forEach(function(s) {
    const tsp = el.append('tspan').text(s.t);
    if (s.mono) {
      tsp.attr('font-family', MF)
        .attr('font-size', (o.size || 11) - 0.5)
        .attr('fill', o.monoFill || PAL.title);
    }
    if (s.b) {
      tsp.attr('font-weight', '700').attr('fill', o.boldFill || PAL.title);
    }
    if (s.fill) tsp.attr('fill', s.fill);
  });
  return el;
}

function plainLines(g, x, y, lines, opts) {
  const o = opts || {};
  const lh = o.lineHeight || 17;
  lines.forEach(function(line, i) {
    g.append('text')
      .attr('x', x).attr('y', y + i * lh)
      .attr('dominant-baseline', 'central')
      .attr('font-size', o.size || 12.5)
      .attr('font-weight', o.weight || '400')
      .attr('font-family', FF)
      .attr('fill', o.fill || PAL.body)
      .text(line);
  });
}

// ─── Terminal chip ──────────────────────────────────────────────────────────
function chipWidth(chip) {
  return CHIP_PAD * 2 + (chip.text.length + 2) * CHW;
}

/** Dark command chip. Returns its width so callers can lay out in a row. */
function drawChip(g, x, cy, chip) {
  const w = chipWidth(chip);
  g.append('rect')
    .attr('x', x).attr('y', cy - CHIP_H / 2)
    .attr('width', w).attr('height', CHIP_H)
    .attr('rx', 6)
    .attr('fill', PAL.chipBg);

  const el = preserveSpace(g.append('text'))
    .attr('x', x + CHIP_PAD).attr('y', cy + 0.5)
    .attr('dominant-baseline', 'central')
    .attr('font-size', CHIP_FS).attr('font-family', MF)
    .attr('fill', PAL.chipText);

  el.append('tspan')
    .attr('fill', chip.kind === 'agent' ? PAL.chipInAgent : PAL.chipShell)
    .text(chip.kind === 'agent' ? '› ' : '$ ');

  chip.text.split(' ').forEach(function(tok, i) {
    const fill = chip.plain ? PAL.chipText
      : i === 0 ? PAL.chipCmd
      : tok.startsWith('-') ? PAL.chipFlag
      : PAL.chipText;
    el.append('tspan').attr('fill', fill).text(i === 0 ? tok : ' ' + tok);
  });

  return w;
}

// ─── Card + section header ──────────────────────────────────────────────────
function drawCard(svg, x, y, w, h, accent) {
  const g = svg.append('g');
  g.append('rect')
    .attr('x', x).attr('y', y).attr('width', w).attr('height', h)
    .attr('rx', CARD_R).attr('fill', PAL.card)
    .attr('stroke', PAL.cardBdr).attr('stroke-width', 1.5);
  if (accent) {
    // Clip the accent to the card silhouette so its ends follow the corner
    // radius. Given its own rx it reads as a detached bar, because a 2.5px
    // radius cannot trace a 14px corner. Id is derived from the position so
    // the output stays byte-identical between runs.
    const clipId = `card-clip-${Math.round(x)}-${Math.round(y)}`;
    g.append('clipPath').attr('id', clipId)
      .append('rect')
      .attr('x', x).attr('y', y).attr('width', w).attr('height', h)
      .attr('rx', CARD_R);
    g.append('rect')
      .attr('x', x).attr('y', y).attr('width', 5).attr('height', h)
      .attr('fill', accent).attr('clip-path', `url(#${clipId})`);
  }
  return g;
}

function drawSectionHeader(svg, y, num, label, hint) {
  const g = svg.append('g');
  g.append('circle').attr('cx', M + 11).attr('cy', y).attr('r', 11)
    .attr('fill', PAL.title);
  g.append('text')
    .attr('x', M + 11).attr('y', y)
    .attr('text-anchor', 'middle').attr('dominant-baseline', 'central')
    .attr('font-size', 11).attr('font-weight', '700')
    .attr('font-family', FF).attr('fill', '#fff').text(num);
  g.append('text')
    .attr('x', M + 30).attr('y', y)
    .attr('dominant-baseline', 'central')
    .attr('font-size', 12).attr('font-weight', '800').attr('letter-spacing', '0.09em')
    .attr('font-family', FF).attr('fill', PAL.title).text(label);
  if (hint) {
    g.append('text')
      .attr('x', W - M).attr('y', y)
      .attr('text-anchor', 'end').attr('dominant-baseline', 'central')
      .attr('font-size', 10.5).attr('font-weight', '500')
      .attr('font-family', FF).attr('fill', PAL.subtitle).text(hint);
  }
  return g;
}

// ─── Loop card icons ────────────────────────────────────────────────────────
function drawLoopIcon(g, cx, cy, kind, color) {
  const ig = g.append('g').attr('transform', `translate(${cx},${cy})`);
  const svgAttrs = { strokeWidth: 'stroke-width', strokeLinecap: 'stroke-linecap' };
  LOOP_ICONS[kind].forEach(function(shape) {
    const element = ig.append(shape.type);
    Object.entries(shape.attrs).forEach(function(entry) {
      const key = svgAttrs[entry[0]] || entry[0];
      const value = entry[1] === 'currentColor' ? color : entry[1];
      element.attr(key, value);
    });
  });
}

// ─── Core draw function ─────────────────────────────────────────────────────
function drawCheatsheet(svg, d3, opts) {
  opts = opts || {};
  const scene = buildCheatsheetScene(opts);
  const sections = scene.sections;
  svg.attr('aria-label', scene.title.text);

  const defs = svg.append('defs');
  const pat = defs.append('pattern')
    .attr('id', 'dots').attr('width', 24).attr('height', 24)
    .attr('patternUnits', 'userSpaceOnUse');
  pat.append('circle').attr('cx', 12).attr('cy', 12).attr('r', 0.8)
    .attr('fill', '#cbd5e1').attr('opacity', 0.4);

  svg.append('rect').attr('width', W).attr('height', H).attr('fill', PAL.bg);
  svg.append('rect').attr('width', W).attr('height', H).attr('fill', 'url(#dots)');

  // ── Title ──
  svg.append('text')
    .attr('x', W / 2).attr('y', scene.title.y)
    .attr('text-anchor', 'middle').attr('dominant-baseline', 'middle')
    .attr('font-size', 20).attr('font-weight', '800').attr('letter-spacing', '-0.02em')
    .attr('font-family', FF).attr('fill', PAL.title)
    .text(scene.title.text);

  if (opts.logo && opts.logo.inner) {
    const logo = scene.title.logo;
    const viewBox = opts.logo.viewBox.split(/[\s,]+/).map(Number);
    const minX = viewBox[0], minY = viewBox[1], width = viewBox[2], height = viewBox[3];
    svg.append('g')
      .attr('transform', `translate(${logo.x},${logo.y}) scale(${logo.size / width},${logo.size / height}) translate(${-minX},${-minY})`)
      .html(opts.logo.inner);
  }

  if (scene.title.version) {
    // Minor series, not the exact patch: the sheet holds for every 0.13.x, so
    // pinning a patch would date it the moment one ships.
    const label = scene.title.version;
    const bw = 16 + label.length * 6;
    svg.append('rect')
      .attr('x', W - M - bw).attr('y', 15).attr('width', bw).attr('height', 21)
      .attr('rx', 6).attr('fill', PAL.rule)
      .attr('stroke', PAL.cardBdr).attr('stroke-width', 1);
    svg.append('text')
      .attr('x', W - M - bw / 2).attr('y', 26)
      .attr('text-anchor', 'middle').attr('dominant-baseline', 'central')
      .attr('font-size', 10).attr('font-family', MF).attr('fill', PAL.slate)
      .text(label);
  }

  if (scene.title.tagline) {
    svg.append('text')
      .attr('x', W / 2).attr('y', 46)
      .attr('text-anchor', 'middle').attr('dominant-baseline', 'central')
      .attr('font-size', 12.5).attr('font-weight', '600')
      .attr('font-family', FF).attr('fill', PAL.hookText)
      .text(scene.title.tagline);
  }

  scene.title.definitions.forEach(function(line, i) {
    richLine(svg, M, 76 + i * DEFS_LH, line,
      { size: 10.5, fill: PAL.subtitle, boldFill: PAL.title, monoFill: PAL.title });
  });

  // ── Section 1: install ──
  const install = sections.install;
  const s1y = install.headerY;
  drawSectionHeader(svg, s1y, install.number, install.label);

  const legend = preserveSpace(svg.append('text'))
    .attr('x', M + 112).attr('y', s1y)
    .attr('dominant-baseline', 'central')
    .attr('font-size', 10).attr('font-family', MF).attr('fill', PAL.subtitle);
  legend.append('tspan').attr('fill', PAL.slate).text('$');
  legend.append('tspan').attr('font-family', FF).text(' ' + install.legend.shell + '     ');
  legend.append('tspan').attr('fill', PAL.hookStroke).text('›');
  legend.append('tspan').attr('font-family', FF).text(' ' + install.legend.agent);

  // Each step is a block: command row, then its note directly beneath. Height
  // varies with the note, so it is summed before the card is drawn.
  const STEP_PAD = INSTALL_STEP_PAD, NOTE_LH = INSTALL_NOTE_LH;
  function stepHeight(step) { return CHIP_H + step.note.length * NOTE_LH + STEP_PAD; }

  const c1y = install.card.y;
  const c1h = install.card.height;
  const g1 = drawCard(svg, install.card.x, c1y, install.card.width, c1h, install.card.accent);

  const chipX = M + 36;
  let rowTop = c1y + 14;

  install.items.forEach(function(step, i) {
    const chipCy = rowTop + CHIP_H / 2;

    g1.append('circle').attr('cx', M + 18).attr('cy', chipCy).attr('r', 8)
      .attr('fill', PAL.rule).attr('stroke', PAL.cardBdr).attr('stroke-width', 1);
    g1.append('text')
      .attr('x', M + 18).attr('y', chipCy)
      .attr('text-anchor', 'middle').attr('dominant-baseline', 'central')
      .attr('font-size', 9.5).attr('font-weight', '700')
      .attr('font-family', FF).attr('fill', PAL.slate).text(i + 1);

    let x = chipX;
    step.chips.forEach(function(chip) {
      if (chip.sep) {
        g1.append('text')
          .attr('x', x + 8).attr('y', chipCy)
          .attr('dominant-baseline', 'central')
          .attr('font-size', 10).attr('font-weight', '600')
          .attr('font-family', FF).attr('fill', PAL.subtitle).text(chip.sep);
        x += 8 + chip.sep.length * 5.4 + 9;
        return;
      }
      x += drawChip(g1, x, chipCy, chip) + 7;
    });

    step.note.forEach(function(line, li) {
      richLine(g1, chipX, rowTop + CHIP_H + 11 + li * NOTE_LH, line,
        { size: 10.5, monoFill: PAL.slate });
    });

    rowTop += stepHeight(step);
  });

  // ── Section 2: the loop ──
  const loop = sections.loop;
  const s2y = loop.headerY;
  drawSectionHeader(svg, s2y, loop.number, loop.label);

  const c2y = loop.card.y;
  const c2h = loop.card.height;

  loop.items.forEach(function(item, i) {
    const x = M + i * (COL_W + COL_GAP);
    const g = drawCard(svg, x, c2y, COL_W, c2h, item.color);

    drawLoopIcon(g, x + 26, c2y + 26, item.icon, item.color);
    g.append('text')
      .attr('x', x + 40).attr('y', c2y + 26)
      .attr('dominant-baseline', 'central')
      .attr('font-size', 14.5).attr('font-weight', '800').attr('letter-spacing', '-0.01em')
      .attr('font-family', FF).attr('fill', item.color).text(item.name);

    plainLines(g, x + 18, c2y + 54, item.lines, { size: 11.5, fill: PAL.title, lineHeight: 18 });

    drawChip(g, x + 18, c2y + c2h - 22, { kind: 'agent', text: item.cmd });
  });

  // ── Section 3: secondary skills ──
  const extras = sections.extras;
  const s3y = extras.headerY;
  drawSectionHeader(svg, s3y, extras.number, extras.label);

  const c3y = extras.card.y;
  const c3h = extras.card.height;

  const extraWidth = (CW - (extras.items.length - 1) * COL_GAP) / extras.items.length;
  extras.items.forEach(function(item, i) {
    const x = M + i * (extraWidth + COL_GAP);
    const g = drawCard(svg, x, c3y, extraWidth, c3h, item.color);
    drawChip(g, x + 18, c3y + 26, { kind: 'agent', text: item.cmd });
    plainLines(g, x + 18, c3y + 56, item.lines, { size: 10.5, fill: PAL.body, lineHeight: 16 });
  });

  // ── Section 4: CLI commands ──
  const cli = sections.cli;
  drawSectionHeader(svg, cli.headerY, cli.number, cli.label);
  const cliCard = cli.card;
  const gCli = drawCard(svg, cliCard.x, cliCard.y, cliCard.width, cliCard.height, cliCard.accent);
  let cliX = cliCard.x + 18;
  const cliY = cliCard.y + cliCard.height / 2;
  cli.items.forEach(function(item) {
    gCli.append('text')
      .attr('x', cliX).attr('y', cliY)
      .attr('dominant-baseline', 'central')
      .attr('font-size', 10).attr('font-family', FF).attr('fill', PAL.subtitle)
      .text(item.label);
    const chipX = cliX + item.label.length * 5.4 + 8;
    const chipW = drawChip(gCli, chipX, cliY, { kind: 'shell', text: item.cmd });
    cliX = chipX + chipW + 28;
  });

  // ── Section 5: injected context ──
  const context = sections.context;
  const s4y = context.headerY;
  drawSectionHeader(svg, s4y, context.number, context.label);

  const c4y = context.card.y;
  const c4h = context.card.height;
  const g4 = drawCard(svg, context.card.x, c4y, context.card.width, c4h, context.card.accent);

  const ctxColW = (CW - 36 - 40) / 3;
  context.items.forEach(function(item, i) {
    const x = M + 18 + i * (ctxColW + 20);
    const y = c4y + 24;

    g4.append('circle').attr('cx', x + 4).attr('cy', y).attr('r', 3.6).attr('fill', item.dot);
    g4.append('text')
      .attr('x', x + 15).attr('y', y)
      .attr('dominant-baseline', 'central')
      .attr('font-size', 11.5).attr('font-weight', '700')
      .attr('font-family', FF).attr('fill', PAL.title).text(item.label);

    item.lines.forEach(function(line, li) {
      richLine(g4, x + 15, y + 17 + li * 13.5, line, { size: 10, monoFill: PAL.hookText });
    });
  });

  // ── Footer ──
  const FOOTER_Y = H - 18;
  // Docs link held back until the published site is accurate. To restore it,
  // swap the cliLabel text below for 'Docs: craftsharingprotocol.org/     CLI: '.
  svg.append('text')
    .attr('x', W - M).attr('y', FOOTER_Y)
    .attr('text-anchor', 'end').attr('dominant-baseline', 'central')
    .attr('font-size', 9).attr('letter-spacing', '0.03em')
    .attr('font-family', FF).attr('fill', PAL.neutral)
    .text(scene.footer.credit);
}

// ─── Exports ────────────────────────────────────────────────────────────────
export { W, H, VB, FF, MF, PAL, buildCheatsheetScene, drawCheatsheet };
