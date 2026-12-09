const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const {canonicalRepository, components, parseFrontMatter, preprocessor, publicationFiles, publicationIncludes, repositorySourceBase, repositoryUrl, sourceId, sourceRoute} = require('./documentation-sources');
const {snapshotRoot, websiteSpecification} = require('./plugins/specification/versions');
const developerToolsOverview = 'website/docs/developer-tools.md';
const root = path.resolve(__dirname, '..');

test('component publication retains canonical README content and resolves owned docs and source links', async () => {
  for (const {title, directory, readmeRoute, sidebar} of components) {
    const filePath = path.join(root, directory, 'README.md');
    const source = fs.readFileSync(filePath, 'utf8');
    const result = await parseFrontMatter({filePath, fileContent: source, defaultParseFrontMatter: async () => ({frontMatter: {}, content: source})});
    assert.equal(result.frontMatter.slug, readmeRoute);
    assert.equal(result.frontMatter.title, title);
    assert.equal(result.frontMatter.displayed_sidebar, sidebar);
    assert.equal(result.content, source);
  }
  const result = preprocessor({filePath: path.join(root, 'implementations/clients/cli/README.md'), fileContent: '[Commands](docs/commands/index.md) [SDK](../../../sdk/README.md#create-and-read-your-first-craft) [Code](src/csp/cli.py)'});
  assert.equal(result, '[Commands](/implementations/cli/commands) [SDK](/developer-tools/sdk#create-and-read-your-first-craft) [Code](' + sourceRoute(path.join(root, 'implementations/clients/cli/src/csp/cli.py')) + ')');
  const inspector = path.join(root, 'tools/inspector/README.md');
  assert.match(preprocessor({filePath: inspector, fileContent: fs.readFileSync(inspector, 'utf8')}), /<img src="\/inspector-value-picker\.webp"/);
  const github = path.join(root, 'implementations/backends/github/README.md');
  const githubContent = preprocessor({filePath: github, fileContent: fs.readFileSync(github, 'utf8')});
  assert.match(githubContent, /\]\(\/implementations\/backends\/github\/LIMITATIONS#store-discovery\)/);
  assert.match(githubContent, /\]\(https:\/\/[^)]+\/implementations\/backends\/github\/docs\/adr\/README\.md\)/);
  const limitations = path.join(root, 'implementations/backends/github/docs/LIMITATIONS.md');
  assert.match(preprocessor({filePath: limitations, fileContent: fs.readFileSync(limitations, 'utf8')}), /\]\(\/specification\/protocol#stores-create\)/);
});

test('the SDK quickstart shows source excerpts followed by both entire runnable examples', () => {
  const readme = fs.readFileSync(path.join(root, 'sdk/README.md'), 'utf8');
  const examples = path.join(root, 'sdk/src/csp_sdk/examples');
  const reader = fs.readFileSync(path.join(examples, 'read_a_craft.py'), 'utf8');
  const store = fs.readFileSync(path.join(examples, 'create_demo_store.py'), 'utf8');
  const listings = Array.from(readme.matchAll(/^```python\n([\s\S]*?)^```$/gm), match => match[1]);
  assert.equal(listings.pop(), store, 'End the walkthrough with the complete store example');
  assert.equal(listings.pop(), reader, 'Show the complete reader example before the store example');
  assert.equal(listings.length, 4);
  for (const excerpt of listings) {
    const lines = excerpt.trimEnd().split('\n');
    const copied = source => new Set(source.match(/^ *(?=\S)/gm)).values().some(indent =>
      source.includes(lines.map(line => (line ? indent + line : line)).join('\n') + '\n'));
    assert.ok(copied(reader) || copied(store), 'Copy each walkthrough excerpt from a packaged example: ' + lines[0]);
  }
});

test('OpenRPC rendering is website-owned and unrelated Markdown is unchanged', () => {
  websiteSpecification();
  const filePath = path.join(root, snapshotRoot, 'draft/spec/openrpc.md');
  const source = fs.readFileSync(filePath, 'utf8');
  assert.equal(fs.existsSync(path.join(root, 'specification/spec/openrpc.md')), false);
  const result = preprocessor({filePath, fileContent: source});
  assert.match(result, /\]\(pathname:\/\/\/specification\/draft\/openrpc\.json\)/);
  assert.match(result, /export const toc = referenceToc\(contract\)/);
  assert.match(result, /<OpenRpcReference document=\{contract\} \/>/);
  assert.equal(preprocessor({filePath: path.join(root, 'implementations/docs/overview.md'), fileContent: '# Overview'}), '# Overview');
  const internal = path.join(root, 'implementations/clients/cli/src/csp/cli.py');
  assert.equal(preprocessor({filePath: path.join(root, 'implementations/plugins/docs/get-started.md'), fileContent: '[CLI source](../../clients/cli/src/csp/cli.py)'}), '[CLI source](' + sourceRoute(internal) + ')');
});

test('specification overview links to published artifacts and repository-only contribution docs', () => {
  const filePath = path.join(root, 'specification/README.md');
  const result = preprocessor({filePath, fileContent: fs.readFileSync(filePath, 'utf8')});
  assert.match(result, /^# Specification\n/);
  assert.equal(fs.realpathSync(path.join(root, 'website/static/logos/protocol/craft-sharing-protocol-banner.svg')),
    path.join(root, 'docs/logos/protocol/craft-sharing-protocol-banner.svg'));
  for (const directory of ['logo', 'logos/protocol']) {
    const legacyBanner = '<img src="../docs/' + directory + '/csp-protocol-banner.svg" alt="" />';
    const rewritten = preprocessor({filePath, fileContent: legacyBanner});
    assert.equal(rewritten, '<img src="/logos/protocol/craft-sharing-protocol-banner.svg" alt="" />');
  }
  const cards = result.match(/<OverviewCards entries={(\[.+\])} \/>/);
  assert.ok(cards);
  assert.deepEqual(JSON.parse(cards[1]).map(({title, to}) => [title, to]), [
    ['Data model', '/specification/data-model'],
    ['Protocol', '/specification/protocol'],
    ['Client requirements', '/specification/client-requirements'],
  ]);
  assert.ok(result.includes('[Read and verify one Craft](/specification/MINIMAL#consumer)'));
  assert.ok(result.includes('[Build a client](/specification/build-a-client)'));
  assert.ok(result.includes('[Build a backend](/specification/build-a-backend)'));
  const olderOverview = [
    '# CSP Specification',
    '## Implement CSP',
    'Start with [Minimal implementation](docs/MINIMAL.md) to read and verify one Craft.',
    '1. [Data model](spec/data-model.md) defines resources.',
    '2. [Protocol](spec/protocol.md) defines operations.',
    '3. [Client requirements](spec/client-requirements.md) defines client behavior.',
    '## Use the artifacts',
  ].join('\n');
  const olderResult = preprocessor({filePath, fileContent: olderOverview});
  assert.match(olderResult, /<OverviewCards entries=/);
  assert.ok(olderResult.includes('action={{"title":"Start with a minimal implementation","to":"/specification/MINIMAL"}}'));
  assert.doesNotMatch(olderResult, /1\. \[Data model\]/);
  assert.match(olderResult, /^## Use the artifacts$/m);
  assert.ok(result.includes('](pathname:///specification/openrpc.json)'));
  assert.ok(result.includes('](/specification/json-schemas)'));
  assert.ok(result.includes('](/specification/conformance)'));
  assert.ok(result.includes('](' + sourceRoute(path.join(root, 'specification/CONTRIBUTING.md')) + ')'));
});

test('draft pages link to draft docs and downloads, and source links pin a commit', async () => {
  const {views} = websiteSpecification();
  const filePath = path.join(root, snapshotRoot, 'draft/README.md');
  const result = preprocessor({filePath, fileContent: fs.readFileSync(filePath, 'utf8')});
  assert.match(result, /^# Specification$/m);
  const cards = result.match(/<OverviewCards entries={(\[.+\])} \/>/);
  assert.ok(cards);
  assert.deepEqual(JSON.parse(cards[1]).map(({to}) => to), [
    '/specification/draft/data-model',
    '/specification/draft/protocol',
    '/specification/draft/client-requirements',
  ]);
  assert.ok(result.includes('[Read and verify one Craft](/specification/draft/MINIMAL#consumer)'));
  assert.ok(result.includes('[Build a client](/specification/draft/build-a-client)'));
  assert.ok(result.includes('[Build a backend](/specification/draft/build-a-backend)'));
  assert.ok(result.includes('](pathname:///specification/draft/openrpc.json)'));
  assert.ok(result.includes('](/specification/draft/json-schemas)'));
  assert.ok(result.includes('](/specification/draft/protocol-errors)'));
  assert.ok(result.includes('](/specification/draft/conformance)'));
  const guide = path.join(path.dirname(filePath), 'conformance/README.md');
  const content = preprocessor({filePath: guide, fileContent: fs.readFileSync(guide, 'utf8')});
  const draft = views.find(view => view.id === 'draft');
  const head = require('node:child_process').execFileSync('git', ['rev-parse', 'HEAD'], {cwd: root, encoding: 'utf8'}).trim();
  const runner = draft.revision === head ? '/developer-tools/conformance' : '/blob/' + draft.revision + '/tools/conformance/README.md';
  assert.ok(content.includes(runner + ')'));
  for (const group of ['data-model', 'protocol', 'client-requirements']) {
    assert.ok(content.includes('/tree/' + draft.revision + '/' + draft.directory + '/conformance/cases/' + group + ')'));
  }
  const protocol = path.join(path.dirname(filePath), 'spec/protocol.md');
  assert.match(preprocessor({filePath: protocol, fileContent: fs.readFileSync(protocol, 'utf8')}), /\]\(\/specification\/draft\/protocol-errors#client-actions\)/);
  const schemaFile = path.join(path.dirname(filePath), 'spec/schemas/README.md');
  const schemaIndex = preprocessor({filePath: schemaFile, fileContent: fs.readFileSync(schemaFile, 'utf8')});
  assert.match(schemaIndex, /\]\(pathname:\/\/\/specification\/draft\/schemas\/common\.schema\.json\)/);
  assert.ok(result.includes('/blob/' + views.find(view => view.id === 'draft').revision + '/specification/CONTRIBUTING.md'));
  const parsed = await parseFrontMatter({filePath, defaultParseFrontMatter: async () => ({frontMatter: {}})});
  assert.equal(parsed.frontMatter.slug, '/specification/draft');
  assert.equal(parsed.frontMatter.displayed_sidebar, 'specification-draft');
  assert.equal(parsed.frontMatter.title, 'Specification');
  assert.equal(parsed.frontMatter.hide_title, true);
});

test('agent publication follows the implementation source list', async (t) => {
  const output = fs.mkdtempSync(path.join(os.tmpdir(), 'csp-agent-docs-'));
  t.after(() => fs.rmSync(output, {recursive: true, force: true}));
  const plugin = require('./plugins/llms-txt')({}, {outputDir: output});
  await plugin.loadContent();
  const published = [
    'specification/conformance.md',
    'developer-tools/inspector/README.md',
    'developer-tools/sdk/README.md',
    'developer-tools/sdk/build-a-client.md',
    'developer-tools/sdk/create-and-verify.md',
    'developer-tools/sdk/build-a-backend.md',
    'developer-tools/sdk/reference.md',
    'developer-tools/sdk/errors.md',
    'developer-tools/sdk/LIMITATIONS.md',
    'implementations/agent-kit.md',
    'implementations/agent-kit/get-started.md',
    'implementations/agent-kit/connect-to-a-store.md',
    'implementations/agent-kit/cheatsheet.md',
    'implementations/agent-kit/LIMITATIONS.md',
    'implementations/agent-kit/crafts/share-what-you-learned.md',
    'implementations/agent-kit/crafts/what-is-a-craft.md',
    'implementations/agent-kit/crafts/capture-a-craft.md',
    'implementations/agent-kit/crafts/share-a-craft.md',
    'implementations/agent-kit/crafts/search-for-crafts.md',
    'implementations/agent-kit/crafts/revise-a-craft.md',
    'implementations/agent-kit/plugin-settings/configure-plugin-features.md',
    'implementations/agent-kit/plugin-settings/token-usage.md',
    'implementations/backends.md',
    'implementations/backends/github/LIMITATIONS.md',
    'implementations/backends/build-a-backend.md',
    'implementations/cli/commands/config.md',
    'implementations/cli/workspace/diagnose-missing-craft.md',
    'implementations/cli/workspace/set-up-your-auditor.md',
    'implementations/cli/workspace/layout.md',
  ];
  const hostedIndex = fs.readFileSync(path.join(output, 'llms.txt'), 'utf8');
  assert.match(hostedIndex, /^\[CSP Docs Index\]\|root: [^|]+\|overview: implementations\/overview\.md\|/);
  const indexed = new Set([...hostedIndex.matchAll(/([^|]+)\([^|]+\):\{([^}]+)\}/g)]
    .flatMap(([, directory, files]) => files.split(',').map(file => directory + '/' + file)));
  for (const file of published) {
    assert.ok(fs.existsSync(path.join(output, file)), file);
    assert.ok(indexed.has(file), file);
  }
  const share = fs.readFileSync(path.join(output, 'implementations/agent-kit/crafts/share-a-craft.md'), 'utf8');
  assert.ok(share.includes('[Share what you learned](/implementations/agent-kit/crafts/share-what-you-learned.md)'));
  const developerTools = fs.readFileSync(path.join(output, 'developer-tools.md'), 'utf8');
  assert.match(developerTools, /\]\(\/developer-tools\/sdk\/README\.md\)/);
  assert.ok(indexed.has('developer-tools/conformance/README.md'));
  assert.ok(developerTools.includes('](/developer-tools/conformance/README.md)'));
  assert.doesNotMatch(developerTools, /\]\(\.\./);
  const overview = fs.readFileSync(path.join(output, 'implementations/overview.md'), 'utf8');
  assert.deepEqual([...overview.matchAll(/\]\(([^)]+)\)/g)].map(([, route]) => route), [
    '/implementations/agent-kit.md',
    '/implementations/cli/overview/README.md',
    '/implementations/backends.md',
    '/implementations/architecture.md',
  ]);
  const agentKit = fs.readFileSync(path.join(output, 'implementations/agent-kit.md'), 'utf8');
  assert.match(agentKit, /^# CSP Agent Kit$/m);
  assert.match(agentKit, /^## How it works$/m);
  const craft = fs.readFileSync(path.join(output, 'implementations/agent-kit/crafts/what-is-a-craft.md'), 'utf8');
  assert.ok(craft.includes('](/figures/craft-diagram-no-report.svg)'));
  for (const removed of [
    'documentation',
    'overview.md',
    'tools/README.md',
    'sdk/use-a-store.md',
    'implementations/crafts/get-started.md',
    'implementations/workspace/connect-to-a-store.md',
    'implementations/workspace-files/auditors.yml.md',
    'implementations/cli/index.md',
    'implementations/cli/ranking.md',
    'tutorials/workspace.md',
    'how-to/search.md',
    'explanation/principles.md',
    'explanation/store-network-topology.md',
  ]) {
    assert.equal(fs.existsSync(path.join(output, removed)), false, removed);
    assert.equal(indexed.has(removed), false, removed);
  }
  const cli = fs.readFileSync(path.join(output, 'implementations/cli/overview/README.md'), 'utf8');
  assert.match(cli, /\]\(\/implementations\/agent-kit\/get-started\.md\)/);
  assert.match(cli, /\]\(\/implementations\/cli\/commands\/index\.md\)/);
  assert.match(cli, /\]\(\/developer-tools\/sdk\/README\.md\)/);
  assert.doesNotMatch(cli, /\]\(\.\./);
  for (const removed of ['hooks.md', 'json-schemas.md', 'formats']) assert.equal(fs.existsSync(path.join(output, 'implementations/reference', removed)), false);
  assert.ok(fs.existsSync(path.join(output, 'specification/json-schemas.md')));
  const getStarted = fs.readFileSync(path.join(output, 'implementations/agent-kit/get-started.md'), 'utf8');
  assert.match(getStarted, /^# Get started with CSP Agent Kit$/m);
  assert.doesNotMatch(getStarted, /<img\b/);
  const contributors = fs.readFileSync(path.join(root, 'specification/docs/contributors.md'), 'utf8');
  const contactLink = contributors.match(/\[[^\]]+\]\(https:\/\/discord\.craftsharingprotocol\.org\)/)?.[0];
  assert.ok(contactLink);
  assert.ok(fs.readFileSync(path.join(output, 'specification/contributors.md'), 'utf8').includes(contactLink));
  const model = fs.readFileSync(path.join(root, 'specification/spec/data-model.md'), 'utf8');
  const pattern = model.match(/`\^[^`\n]+\$`/)[0];
  assert.ok(fs.readFileSync(path.join(output, 'specification/data-model.md'), 'utf8').includes(pattern));
  for (const [file, name] of [['data-model.md', 'data-model.md'], ['protocol.md', 'protocol.md'], ['schemas/README.md', 'json-schemas.md']]) {
    const sourceFile = path.join(root, 'specification/spec', file);
    const source = fs.readFileSync(sourceFile, 'utf8');
    const published = fs.readFileSync(path.join(output, 'specification', name), 'utf8');
    const artifacts = [...source.matchAll(/\]\(([^)]+\.json)\)/g)];
    assert.ok(artifacts.length > 0);
    for (const [, href] of artifacts) {
      const target = path.resolve(path.dirname(sourceFile), href);
      const artifact = path.relative(path.join(root, 'specification/spec'), target);
      assert.ok(published.includes(`](/specification/${artifact})`));
      assert.ok(fs.statSync(target).isFile());
    }
  }
  const preferences = fs.readFileSync(path.join(output, 'implementations/cli/workspace/preferences.yml.md'), 'utf8');
  assert.match(preferences, /\]\(\/specification\/data-model\.md#preferences\)/);
  const source = path.join(root, 'implementations/clients/cli/docs/workspace/preferences.yml.md');
  assert.match(preprocessor({filePath: source, fileContent: fs.readFileSync(source, 'utf8')}), /\]\(\/specification\/data-model#preferences\)/);
  for (const name of ['llms', 'research', 'roadmap', 'assets']) {
    assert.equal(fs.existsSync(path.join(output, name)), false);
  }
  for (const removed of ['sdk', 'inspector', 'tools-and-sdk', 'bench', 'mcp', 'backends/github/adr']) {
    assert.equal(fs.existsSync(path.join(output, 'implementations', removed)), false);
  }
  const built = fs.mkdtempSync(path.join(os.tmpdir(), 'csp-built-docs-'));
  t.after(() => fs.rmSync(built, {recursive: true, force: true}));
  const inspector = 'developer-tools/inspector';
  fs.mkdirSync(path.join(built, 'developer-tools'));
  fs.writeFileSync(path.join(built, inspector + '.html'), '<h1>CSP Inspector</h1>');
  await plugin.postBuild({outDir: built, routesPaths: ['/preview/' + inspector], baseUrl: '/preview/'});
  assert.equal(fs.existsSync(path.join(built, 'llms-full.txt')), false);
  for (const file of [...published, 'llms.txt']) {
    assert.equal(fs.readFileSync(path.join(built, file), 'utf8'), fs.readFileSync(path.join(output, file), 'utf8'));
  }
  assert.equal(fs.readFileSync(path.join(built, inspector, 'index.html'), 'utf8'), '<h1>CSP Inspector</h1>');
  assert.equal(fs.existsSync(path.join(built, 'tools.html')), false);
});

test('source links follow the checkout origin and commit', () => {
  for (const [remote, expected] of [
    ['git@github.com:craftsharingprotocol/craftsharingprotocol.git', 'https://github.com/craftsharingprotocol/craftsharingprotocol'],
    ['ssh://git@github.com:22/craftsharingprotocol/craftsharingprotocol.git', 'https://github.com/craftsharingprotocol/craftsharingprotocol'],
    ['https://github.com:8443/craftsharingprotocol/craftsharingprotocol.git', 'https://github.com:8443/craftsharingprotocol/craftsharingprotocol'],
    ['https://github.com/craftsharingprotocol/craftsharingprotocol.git', 'https://github.com/craftsharingprotocol/craftsharingprotocol'],
    ['git@ghe.example.com:dev/csp.git', 'https://ghe.example.com/dev/csp'],
    ['https://ghe.example.com/dev/csp.git', 'https://ghe.example.com/dev/csp'],
  ]) assert.equal(repositorySourceBase(remote, 'abcdef'), expected + '/blob/abcdef');
});

test('published install commands use the checkout origin', () => {
  const repo = 'git+' + repositoryUrl() + '.git';
  for (const [file, expected] of [
    ['sdk/README.md', 'repo=' + repo + '\n'],
    ['tools/conformance/README.md', 'repo=' + repo + '\n'],
  ]) {
    const filePath = path.join(root, file);
    const source = fs.readFileSync(filePath, 'utf8');
    assert.ok(source.includes('repo=git+https://' + canonicalRepository + '.git\n'), file);
    const published = preprocessor({filePath, fileContent: source});
    assert.ok(published.includes(expected), file);
  }
});

test('workspace references publish downloadable CLI schemas separately from protocol contracts', () => {
  const config = require('./docusaurus.config');
  const staticRoots = config.staticDirectories.map(directory => path.resolve(__dirname, directory));
  const directory = path.join(root, 'implementations/clients/cli/docs/schemas/workspace');
  for (const name of fs.readdirSync(directory)) {
    const file = path.join(directory, name);
    const route = sourceRoute(file);
    assert.equal(route, '/workspace/' + name);
    assert.ok(staticRoots.some(directory => fs.existsSync(path.join(directory, route))));
    assert.equal(JSON.parse(fs.readFileSync(file, 'utf8')).$schema, 'https://json-schema.org/draft/2020-12/schema');
  }
  const filePath = path.join(root, 'implementations/clients/cli/docs/workspace/config.yml.md');
  const fileContent = '[Schema](../schemas/workspace/config.schema.json)';
  assert.match(preprocessor({filePath, fileContent}), /\]\(pathname:\/\/\/workspace\/config\.schema\.json\)/);
  assert.match(preprocessor({filePath: path.join(root, 'implementations/clients/cli/docs/workspace/servers.yml.md'), fileContent: '[Schema](../schemas/workspace/servers.schema.json)'}), /\]\(pathname:\/\/\/workspace\/servers\.schema\.json\)/);
  assert.equal(sourceRoute(path.join(root, 'specification/spec/schemas/store_metadata.schema.json')), '/specification/schemas/store_metadata.schema.json');
});

test('CLI commands use implementation routes and ordinary docs use the default metadata parser', async () => {
  for (const [name, route] of [['index', '/implementations/cli/commands'], ['craft', '/implementations/cli/commands/craft']]) {
    const result = await parseFrontMatter({filePath: path.join(root, 'implementations/clients/cli/docs/commands', name + '.md'), defaultParseFrontMatter: async () => ({frontMatter: {title: 'Command'}, content: 'Content'})});
    assert.equal(result.frontMatter.slug, route);
    assert.equal(result.frontMatter.title, 'Command');
  }
  const original = {frontMatter: {slug: '/'}, content: '# Overview'};
  const result = await parseFrontMatter({filePath: path.join(root, 'notes/unpublished.md'), defaultParseFrontMatter: async () => original});
  assert.equal(result, original);
});

test('one publisher serves all owned sources with unique routes and consistent navigation', async () => {
  const config = require('./docusaurus.config');
  assert.equal(config.onBrokenLinks, 'throw');
  assert.equal(config.onBrokenAnchors, 'throw');
  const instances = config.plugins.filter(plugin => Array.isArray(plugin) && plugin[0].includes('plugin-content-docs'));
  assert.equal(instances.length, 0);
  const publisher = config.presets.find(preset => Array.isArray(preset) && preset[1]?.docs)[1].docs;
  assert.equal(publisher.path, '..');
  assert.equal(publisher.routeBasePath, '/');
  const files = publicationFiles(websiteSpecification().views);
  assert.deepEqual(publisher.include.filter(file => !file.startsWith(snapshotRoot)), publicationIncludes);
  const routes = files.map(file => sourceRoute(file));
  assert.equal(new Set(routes).size, routes.length);
  for (const {to} of config.customFields.searchSuggestions) {
    assert.ok(routes.includes(to), 'search suggestion targets a published page: ' + to);
  }
  assert.equal(config.customFields.searchSuggestions.find(item => item.label === 'Protocol specification')?.to, '/specification/protocol');
  for (const route of routes) {
    assert.equal(fs.existsSync(path.join(__dirname, 'static', route, 'index.html')), false, 'a static redirect must not shadow ' + route);
    assert.equal(fs.existsSync(path.join(__dirname, 'static', route + '.html')), false, 'a static page must not shadow ' + route);
  }
  for (const route of ['mcp', 'bench', 'inspector', 'sdk']) assert.ok(!routes.includes('/implementations/' + route));
  assert.ok(routes.includes('/specification/draft'));
  assert.ok(routes.includes('/developer-tools'));
  assert.ok(routes.includes('/implementations/cli/workspace/config.yml'));
  assert.equal(files.some(file => /\/(research|roadmap|llms|experiments|adrs?)\//i.test(file)), false);
  const sidebars = require('./sidebars-documentation');
  const {navbar: navbarConfig} = config.themeConfig;
  assert.equal(navbarConfig.title, config.title);
  assert.equal(navbarConfig.logo.alt, '');
  const navbar = navbarConfig.items.filter(item => item.position === 'left');
  assert.equal(navbar[0].exact, true);
  assert.deepEqual(navbar.map(({label, to, sidebarId}) => [label, to ?? sidebarId]), [
    ['Home', '/'],
    ['Specification', '/specification'],
    ['Developer Tools', 'tools'],
    ['Reference Implementation', '/implementations'],
    ['Community', '/community'],
  ]);
  const landingPages = [`${snapshotRoot}/current/README.md`, developerToolsOverview, 'implementations/docs/overview.md'];
  for (const [index, file] of landingPages.entries()) {
    const filePath = path.join(root, file);
    const content = preprocessor({filePath, fileContent: fs.readFileSync(filePath, 'utf8')});
    const heading = content.match(/^# (.+)$/m)?.[1];
    assert.equal(heading, navbar[index + 1].label, file);
  }
  const overviewSource = path.join(root, 'implementations/docs/overview.md');
  const overviewPage = preprocessor({filePath: overviewSource, fileContent: fs.readFileSync(overviewSource, 'utf8')});
  const cardProps = overviewPage.match(/<OverviewCards entries={(\[.+\])} \/>/);
  assert.ok(cardProps);
  assert.deepEqual(JSON.parse(cardProps[1]).map(({title, to}) => [title, to]), [
    ['CSP Agent Kit', '/implementations/agent-kit'],
    ['CSP CLI', '/implementations/cli/overview'],
    ['Store backends', '/implementations/backends'],
  ]);
  const architectureSource = path.join(root, 'implementations/docs/architecture.md');
  const architecturePage = preprocessor({filePath: architectureSource, fileContent: fs.readFileSync(architectureSource, 'utf8')});
  assert.equal(sourceRoute(architectureSource), '/implementations/architecture');
  assert.match(architecturePage, /src="\/csp-architecture\.svg"/);
  const kitSource = path.join(root, 'implementations/plugins/docs/agent-kit.md');
  const kitPage = preprocessor({filePath: kitSource, fileContent: fs.readFileSync(kitSource, 'utf8')});
  assert.equal(sourceRoute(kitSource), '/implementations/agent-kit');
  assert.match(kitPage, /<HowItWorks \/>/);
  assert.match(kitPage, /<DemoVideo \/>/);
  assert.equal(navbar.find(item => item.sidebarId === 'tools')?.type, 'docSidebar');
  assert.deepEqual(sidebars.tools.map(item => [item.type, item.id, item.label]), [
    ['doc', sourceId(developerToolsOverview), 'Overview'],
    ['category', undefined, 'Python SDK'],
    ['doc', sourceId('tools/inspector/README.md'), 'CSP Inspector'],
    ['doc', sourceId('tools/conformance/README.md'), 'Conformance Test Runner'],
  ]);
  const sdk = sidebars.tools[1];
  assert.equal(sdk.link.id, sourceId('sdk/README.md'));
  assert.deepEqual(sdk.items.map(item => item.link?.id ?? item.id), [
    'sdk/README.md', 'sdk/docs/build-a-client.md', 'sdk/docs/create-and-verify.md',
    'sdk/docs/build-a-backend.md', 'sdk/docs/reference.md',
  ].map(sourceId));
  assert.deepEqual(sdk.items.at(-1).items.slice(1).map(item => item.id),
    ['sdk/docs/errors.md', 'sdk/docs/LIMITATIONS.md'].map(sourceId));
  const sections = sidebars.documentation.filter(item => item.type === 'category');
  assert.deepEqual(sections.map(item => item.label), ['CSP Agent Kit', 'CSP CLI', 'Store backends']);
  const [agentKit, cli, backends] = sections;
  assert.equal(agentKit.link.id, sourceId('implementations/plugins/docs/agent-kit.md'));
  assert.equal(cli.link.id, sourceId('implementations/clients/cli/README.md'));
  assert.equal(backends.link.id, sourceId('implementations/docs/backends.md'));
  for (const section of sections) {
    assert.deepEqual(section.items[0], {type: 'ref', id: section.link.id, label: 'Overview'});
  }
  assert.deepEqual(agentKit.items.slice(1, 3).map(item => item.id), [
    sourceId('implementations/plugins/docs/get-started.md'),
    sourceId('implementations/plugins/docs/cheatsheet.md'),
  ]);
  const craftWorkflows = agentKit.items.find(item => item.label === 'Craft workflows');
  assert.ok(craftWorkflows.items.some(item => item.id === sourceId('implementations/plugins/docs/crafts/share-a-craft.md')));
  assert.ok(agentKit.items.some(item => item.id === sourceId('implementations/plugins/docs/LIMITATIONS.md')));
  const [, workspace, commands] = cli.items;
  assert.equal(workspace.label, 'Workspace');
  assert.equal(commands.label, 'Commands');
  assert.equal(commands.collapsible, true);
  assert.equal(commands.collapsed, true);
  assert.equal(commands.link.id, sourceId('implementations/clients/cli/docs/commands/index.md'));
  assert.deepEqual(commands.items[0], {type: 'ref', id: commands.link.id, label: 'Overview'});
  assert.equal(workspace.link.id, sourceId('implementations/clients/cli/docs/workspace/layout.md'));
  const [layout, configuration, craftSettings, auditing, analytics, troubleshoot] = workspace.items;
  assert.deepEqual(layout, {type: 'ref', id: workspace.link.id});
  assert.deepEqual(workspace.items.slice(1, -1).map(item => item.label), ['Configuration', 'Local craft settings', 'Auditing', 'Analytics']);
  const workspaceId = file => sourceId('implementations/clients/cli/docs/workspace/' + file);
  assert.deepEqual(configuration.items.map(item => item.id),
    ['config.yml.md', 'servers.yml.md', 'stores.yml.md'].map(workspaceId));
  const auditorSetup = sourceId('implementations/clients/cli/docs/workspace/set-up-your-auditor.md');
  assert.equal(auditing.link.id, auditorSetup);
  assert.deepEqual(auditing.items.map(item => item.id),
    [auditorSetup, workspaceId('auditors.yml.md'), workspaceId('audit-records.md')]);
  assert.deepEqual(craftSettings.items.map(item => item.id),
    ['preferences.yml.md', 'declines.md'].map(workspaceId));
  const analyticsEvents = workspaceId('analytics.md');
  const automationReference = sourceId('implementations/clients/cli/docs/commands/automation.md');
  assert.equal(analytics.link.id, analyticsEvents);
  assert.deepEqual(analytics.items.map(item => item.id),
    [analyticsEvents, workspaceId('csp.craft.loaded.jsonl.md'), automationReference]);
  assert.equal(commands.items.some(item => item.id === automationReference), false);
  assert.deepEqual(troubleshoot, {type: 'doc', id: workspaceId('diagnose-missing-craft.md')});
  const footerGroups = config.themeConfig.footer.links;
  for (const [title, label, route] of [
    ['Specification', 'Conformance Tests', '/specification/conformance'],
    ['Tools', 'Conformance Test Runner', '/developer-tools/conformance'],
    ['Reference Implementation', 'CSP Agent Kit', '/implementations/agent-kit'],
  ]) {
    assert.deepEqual(footerGroups.filter(group => group.items.some(item => item.label === label && item.to === route))
      .map(group => group.title), [title]);
  }
  const footer = footerGroups.flatMap(group => group.items);
  assert.equal(footer.find(item => item.label === 'Store backends')?.to, '/implementations/backends');
  assert.equal(footer.some(item => item.label === 'llms.txt'), false);
  assert.ok(config.themeConfig.footer.copyright.includes(`<a href="${config.baseUrl}llms.txt">llms.txt</a>`));
  assert.equal(navbarConfig.items.some(item => (item.to ?? item.href) === '/llms.txt'), false);
  assert.deepEqual(backends.items.slice(1, 3).map(item => item.label), ['File backend', 'GitHub backend']);
  assert.deepEqual(backends.items.slice(3).map(item => item.id), [
    sourceId('implementations/docs/backends/build-a-backend.md'),
  ]);
  assert.equal(backends.items[1].id, sourceId('implementations/backends/file/README.md'));
  const github = backends.items[2];
  assert.equal(github.collapsible, true);
  assert.equal(github.link.id, sourceId('implementations/backends/github/README.md'));
  assert.deepEqual(github.items[0], {type: 'ref', id: github.link.id, label: 'Overview'});
  assert.deepEqual(github.items.map(item => item.id), [
    sourceId('implementations/backends/github/README.md'),
    sourceId('implementations/backends/github/docs/LIMITATIONS.md'),
  ]);
  assert.equal(sidebars.documentation.some(item => ['Components', 'Guides'].includes(item.label)), false);
  const draftSidebar = sidebars['specification-draft'];
  assert.deepEqual(draftSidebar.slice(0, 6).map(item => item.label ?? item.id.split('/').at(-1)),
    ['Overview', 'Data model', 'Protocol', 'Client requirements', 'Build and test', 'Reference']);
  const draftPath = snapshotRoot + '/draft/';
  assert.deepEqual(draftSidebar[4].items.map(item => item.id), [
    'docs/MINIMAL.md', 'docs/build-a-client.md', 'docs/build-a-backend.md', 'conformance/README.md',
  ].map(file => sourceId(draftPath + file)));
  for (const [name, items] of Object.entries(sidebars)) {
    if (!name.startsWith('specification-')) continue;
    for (const group of items.filter(item => item.type === 'category')) {
      assert.equal(group.items[0].type, 'ref');
      assert.equal(group.items[0].id, group.link.id);
    }
  }
  for (const file of files) {
    const result = await parseFrontMatter({filePath: file, defaultParseFrontMatter: async () => ({frontMatter: {}})});
    assert.equal(result.frontMatter.slug, sourceRoute(file));
    const view = path.relative(root, file).split(path.sep)[2];
    const route = sourceRoute(file);
    const sidebar = route === '/developer-tools' || route.startsWith('/developer-tools/')
      ? 'tools'
      : route.startsWith('/specification') ? 'specification-' + view : 'documentation';
    assert.equal(result.frontMatter.displayed_sidebar, sidebar);
  }
});
