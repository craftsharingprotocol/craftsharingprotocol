// @ts-check
/**
 * Docusaurus plugin: generate llms.txt and serve pre-processed Markdown.
 *
 * loadContent (dev + build):
 *   Reads published sources, strips frontmatter and MDX-specific syntax from
 *   each .md file, and writes cleaned copies to website/.generated-md/ at
 *   their published paths.
 *   Also writes llms.txt to .generated-md/ for dev and production.
 *
 * postBuild (build only):
 *   Copies the generated files from .generated-md/ to outDir.
 */

const fs = require('fs');
const path = require('path');

const {architectureOverview, backends, cli, conformance, documentationRoutes, guides, implementationDocs, implementationsRoute, inspector, pluginDocs, publicationFiles, rewriteSourceLinks, sdk, sourceRoute} = require('../documentation-sources');
const {siteUrl} = require('../site_links.json');
const {snapshotRoot, specDirectory} = require('./specification/versions');

const SITE_BASE = process.env.CSP_LLMS_SITE_BASE || process.env.CSP_SITE_URL || siteUrl;
const DOCS_DIR = path.resolve(__dirname, '../../docs');
const IMPLEMENTATION_DOCS_DIR = path.resolve(__dirname, '../..', implementationDocs);
const OVERVIEW = path.join(IMPLEMENTATION_DOCS_DIR, 'overview.md');
const GENERATED_DIR = path.resolve(__dirname, '../.generated-md');
const LOCAL_DOCS_INDEX = path.resolve(__dirname, '../../.agents/docs-index.txt');
// Specification sources live outside the shared guides directory.
const SPEC_DIR = path.resolve(__dirname, '../..', specDirectory);

function implementationSection({title, directory, route, files}) {
  const root = path.resolve(__dirname, '../..', directory);
  const indexDir = route.slice(1);
  return {title, root, indexDir, files: files.map(file => path.resolve(__dirname, '../..', file))};
}

function componentSection(component) {
  return implementationSection({...component, files: [component.readme, ...component.docs]});
}

const SECTIONS = [
  ...guides.map(guide => implementationSection({
    ...guide,
    route: guide.directory === pluginDocs ? implementationsRoute : guide.route,
  })),
  componentSection(inspector),
  componentSection(conformance),
  componentSection(sdk),
  { title: 'Specification', dirs: ['README.md', 'spec', 'spec/schemas/README.md', 'conformance/README.md', 'docs'], root: SPEC_DIR, indexDir: 'specification' },
  componentSection(cli),
  implementationSection({title: 'Architecture', directory: implementationDocs, route: implementationsRoute, files: [architectureOverview]}),
  implementationSection({title: 'Backend overview', directory: implementationDocs, route: implementationsRoute, files: [backends.overview]}),
  ...backends.components.map(componentSection),
];

// ── cleaning ──────────────────────────────────────────────────────────────────

function stripFrontmatter(content) {
  if (!content.startsWith('---')) return content;
  const end = content.indexOf('---', 3);
  return end === -1 ? content : content.slice(end + 3).replace(/^\n/, '');
}

/**
 * Strip page markup from plain Markdown.
 *   - decorative images at the start of a line or heading
 *   - import/export statements
 *   - self-closing JSX component tags (<ComponentName ... />)
 *   - opening/closing JSX component tags on their own line (<Component>, </Component>)
 * Blank lines left behind by removed lines are collapsed to a single blank.
 */
function stripMdx(content) {
  const lines = content.split('\n');
  const cleaned = [];
  let inCode = false;

  for (const sourceLine of lines) {
    const line = inCode ? sourceLine : sourceLine.replace(/^(\s*(?:#{1,6} )?)<img\s[^>]*\balt=""[^>]*\/>\s*/, '$1');
    const trimmed = line.trim();
    if (line !== sourceLine && !trimmed) continue;

    if (trimmed.startsWith('```') || trimmed.startsWith('~~~')) {
      inCode = !inCode;
      cleaned.push(line);
      continue;
    }

    if (!inCode) {
      if (/^(import|export)\s/.test(trimmed)) continue;
      // Self-closing or block-level JSX component tags (PascalCase)
      const isJsx = /^<[A-Z][A-Za-z0-9]*(\s[^>]*)?\/>$/.test(trimmed)
        || /^<\/?[A-Z][A-Za-z0-9]*(\s[^>]*)?>$/.test(trimmed);
      if (isJsx) {
        // Also drop the heading immediately above (with only blanks between)
        while (cleaned.length && cleaned[cleaned.length - 1].trim() === '') cleaned.pop();
        if (cleaned.length && /^#{1,6} /.test(cleaned[cleaned.length - 1])) cleaned.pop();
        continue;
      }
    }

    cleaned.push(line);
  }

  // Collapse runs of 3+ blank lines down to 2
  return cleaned.join('\n').replace(/\n{3,}/g, '\n\n');
}

function cleanDoc(content) {
  return stripMdx(stripFrontmatter(content));
}

// ── helpers ───────────────────────────────────────────────────────────────────

function collectSection(dirs, root = DOCS_DIR, specViews) {
  if (specViews && root === SPEC_DIR) root = path.resolve(__dirname, '../..', snapshotRoot, 'current');
  const published = new Set(publicationFiles(specViews));
  const files = [];
  for (const dir of dirs) {
    const abs = path.join(root, dir);
    if (!fs.existsSync(abs)) continue;
    if (fs.statSync(abs).isFile()) {
      if (published.has(abs)) files.push(abs);
      continue;
    }
    fs.readdirSync(abs)
      .filter(f => f.endsWith('.md'))
      .sort()
      .map(f => path.join(abs, f))
      .filter(f => published.has(f))
      .forEach(f => files.push(f));
  }
  return files;
}

// ── generators ────────────────────────────────────────────────────────────────

function writeCleanedMdFiles(outputDir, specViews) {
  fs.rmSync(outputDir, {recursive: true, force: true});
  fs.mkdirSync(outputDir, {recursive: true});
  for (const src of publicationFiles(specViews)) {
    const route = sourceRoute(src, true);
    const content = cleanDoc(rewriteSourceLinks(fs.readFileSync(src, 'utf8'), src, true));
    const dest = path.join(outputDir, route);
    fs.mkdirSync(path.dirname(dest), {recursive: true});
    fs.writeFileSync(dest, content, 'utf8');
  }
}

function buildLlmsTxt(base, specViews) {
  const root = base === 'local'
    ? path.relative(path.dirname(LOCAL_DOCS_INDEX), DOCS_DIR).replace(/\\/g, '/') + '/'
    : `${SITE_BASE.replace(/\/$/, '')}/`;

  const segments = [`[CSP Docs Index]`, `root: ${root}`];

  if (fs.existsSync(OVERVIEW)) {
    const overview = base === 'local'
      ? path.relative(DOCS_DIR, OVERVIEW).split(path.sep).join('/')
      : sourceRoute(OVERVIEW, true).slice(1);
    segments.push(`overview: ${overview}`);
  }

  for (const { title, dirs, root: sectionRoot, indexDir, files: implementationFiles } of SECTIONS) {
    const files = implementationFiles ?? collectSection(dirs, sectionRoot, specViews);
    if (!files.length) continue;
    const sectionDir = sectionRoot ?? path.dirname(files[0]);
    const names = files.map(file => {
      if (base === 'local') return path.relative(sectionDir, file).split(path.sep).join('/');
      if (implementationFiles || sectionRoot === SPEC_DIR) {
        return path.posix.relative('/' + indexDir, sourceRoute(file, true));
      }
      return path.basename(file);
    });
    const localDir = path.relative(DOCS_DIR, sectionDir).replace(/\\/g, '/');
    const dir = base === 'local' ? localDir : indexDir || localDir;
    segments.push(`${dir}(${title}):{${names.join(',')}}`);
  }

  return segments.join('|') + '\n';
}

function copyDirectoryContents(source, destination) {
  for (const entry of fs.readdirSync(source, { withFileTypes: true })) {
    const src = path.join(source, entry.name);
    const dest = path.join(destination, entry.name);
    if (entry.isDirectory()) {
      fs.mkdirSync(dest, { recursive: true });
      copyDirectoryContents(src, dest);
    } else {
      fs.copyFileSync(src, dest);
    }
  }
}

// ── plugin export ─────────────────────────────────────────────────────────────

/** @returns {import('@docusaurus/types').Plugin} */
function llmsTxtPlugin(_context, {outputDir = GENERATED_DIR, specificationViews} = {}) {
  return {
    name: 'llms-txt',

    async loadContent() {
      writeCleanedMdFiles(outputDir, specificationViews);
      fs.writeFileSync(path.join(outputDir, 'llms.txt'), buildLlmsTxt('hosted', specificationViews), 'utf8');
    },

    async postBuild({ outDir, routesPaths, baseUrl }) {
      copyDirectoryContents(outputDir, outDir);
      for (const route of routesPaths) {
        const page = route.slice(baseUrl.length - 1);
        if (!documentationRoutes.some(prefix => page === prefix || page.startsWith(prefix + '/'))) continue;
        if (!fs.existsSync(path.join(outputDir, page))) continue;

        // Static hosts can resolve a Markdown download directory before the flat HTML page.
        const dest = path.join(outDir, page);
        fs.copyFileSync(dest + '.html', path.join(dest, 'index.html'));
      }
      console.log('[llms-txt] Copied generated Markdown and llms.txt to outDir.');
    },
  };
}

module.exports = llmsTxtPlugin;

// ── standalone CLI ────────────────────────────────────────────────────────────

if (require.main === module) {
  fs.writeFileSync(LOCAL_DOCS_INDEX, buildLlmsTxt('local'), 'utf8');
}
