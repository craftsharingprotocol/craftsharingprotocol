const fs = require('fs');
const path = require('path');
const yaml = require('js-yaml');
const {execFileSync} = require('child_process');
const {snapshotPath, snapshotRoot, specDirectory, specFileRoute, specRoute, websiteSpecification, workingSpecPages} =
  require('./plugins/specification/versions');

const specSourcePrefix = specDirectory + '/';
const staticAssetsPrefix = 'docs/assets/';
const cliSchemaDirectory = 'implementations/clients/cli/docs/schemas';
const repositoryRoot = path.resolve(__dirname, '..');
const documentationSections = {
  documentation: {to: '/implementations', label: 'Reference Implementation'},
  specification: {to: '/specification', label: 'Specification'},
  tools: {to: '/developer-tools', label: 'Developer Tools'},
};
const implementationsRoute = documentationSections.documentation.to;
const toolsRoute = documentationSections.tools.to;
const developerToolsOverview = 'website/docs/developer-tools.md';
const implementationDocs = 'implementations/docs';
const architectureOverview = implementationDocs + '/architecture.md';
const pluginDocs = 'implementations/plugins/docs';
const agentKitOverview = pluginDocs + '/agent-kit.md';
const agentKitRoute = implementationsRoute + '/agent-kit';
const cliRoute = implementationsRoute + '/cli';
const backendsRoute = implementationsRoute + '/backends';

function markdownFiles(directory) {
  return fs.readdirSync(path.join(repositoryRoot, directory), {withFileTypes: true})
    .flatMap(entry => {
      const file = directory + '/' + entry.name;
      if (entry.isDirectory() && !/^adrs?$/i.test(entry.name)) return markdownFiles(file);
      return entry.isFile() && file.endsWith('.md') ? [file] : [];
    }).sort();
}

function section(title, directory, route) {
  return {title, directory, route, files: markdownFiles(directory)};
}

const commands = section('CLI Commands', 'implementations/clients/cli/docs/commands', cliRoute + '/commands');
const workspace = section('CLI workspace', 'implementations/clients/cli/docs/workspace', cliRoute + '/workspace');
const agentKit = section('CSP Agent Kit', pluginDocs, agentKitRoute);
const backendGuides = section('Building a backend', implementationDocs + '/backends', backendsRoute);
const guides = [agentKit, commands, workspace, backendGuides];

function component(directory, title, route, {label = title, readmeRoute = route, sidebar = 'documentation', readmeOnly = false, sections = []} = {}) {
  const docsDirectory = directory + '/docs';
  const docs = readmeOnly || !fs.existsSync(path.join(repositoryRoot, docsDirectory))
    ? []
    : markdownFiles(docsDirectory).filter(file => !sections.some(section => file.startsWith(section.directory + '/')));
  return {directory, title, label, route, readme: directory + '/README.md', readmeRoute, sidebar, docs};
}

const inspector = component('tools/inspector', 'CSP Inspector', toolsRoute + '/inspector', {sidebar: 'tools', readmeOnly: true});
const conformance = component('tools/conformance', 'Conformance Test Runner', toolsRoute + '/conformance', {sidebar: 'tools', readmeOnly: true});
const sdk = component('sdk', 'Python SDK', toolsRoute + '/sdk', {sidebar: 'tools'});
const documentationRoutes = [implementationsRoute, toolsRoute];
const cli = component('implementations/clients/cli', 'CSP CLI', cliRoute, {
  readmeRoute: cliRoute + '/overview',
  sections: [commands, workspace],
});
const backends = {title: 'Store backends', overview: implementationDocs + '/backends.md', route: backendsRoute, components: [
  component('implementations/backends/file', 'CSP File Backend', backendsRoute + '/file', {label: 'File backend'}),
  component('implementations/backends/github', 'CSP GitHub Backend', backendsRoute + '/github', {label: 'GitHub backend'}),
]};
const components = [inspector, conformance, sdk, cli, ...backends.components];

const documentationPages = new Map();
function registerPage(file, route, {markdownRoute = route + '.md', title, sidebar = 'documentation'} = {}) {
  documentationPages.set(file, {route, markdownRoute, title, sidebar});
}

registerPage(implementationDocs + '/overview.md', implementationsRoute, {markdownRoute: implementationsRoute + '/overview.md'});
registerPage(architectureOverview, implementationsRoute + '/architecture');
registerPage(implementationDocs + '/CHANGELOG.md', implementationsRoute + '/CHANGELOG');
for (const {directory, files, route} of guides) {
  for (const file of files) {
    const name = path.posix.relative(directory, file).slice(0, -3);
    const pageRoute = route + '/' + name;
    if (file === agentKitOverview) registerPage(file, route);
    else registerPage(file, name === 'index' ? route : pageRoute, {markdownRoute: pageRoute + '.md'});
  }
}
for (const {directory, title, route, readme, readmeRoute, sidebar, docs} of components) {
  registerPage(readme, readmeRoute, {markdownRoute: readmeRoute + '/README.md', title, sidebar});
  for (const file of docs) registerPage(file, route + '/' + file.slice((directory + '/docs/').length, -3), {sidebar});
}
registerPage(backends.overview, backends.route);
registerPage(developerToolsOverview, documentationSections.tools.to, {sidebar: 'tools'});
const publicationIncludes = [...documentationPages.keys()];

function repositoryAddress(remote) {
  const scp = !remote.includes('://') && remote.match(/^(?:[^@/]+@)?([^:/]+):(.+)$/);
  const url = new URL(scp ? 'ssh://' + scp[1] + '/' + scp[2] : remote);
  const repository = url.pathname.replace(/\.git$/, '').replace(/\/$/, '');
  if (!url.hostname || !repository) throw new Error('Repository links require an origin');
  return (url.protocol === 'ssh:' ? url.hostname : url.host) + repository;
}

function repositoryWebBase(remote) {
  return 'https://' + repositoryAddress(remote);
}

function repositorySourceBase(remote, revision) {
  if (!revision) throw new Error('Repository source links require an origin and commit');
  return repositoryWebBase(remote) + '/blob/' + encodeURIComponent(revision);
}

const git = args => execFileSync('git', args, {cwd: repositoryRoot, encoding: 'utf8'}).trim();
let origin;
let head;
const checkoutOrigin = () => (origin ||= git(['remote', 'get-url', 'origin']));
const repositoryUrl = () => repositoryWebBase(checkoutOrigin());
const checkoutRepository = () => repositoryAddress(checkoutOrigin());
function repositorySource(revision = (head ||= git(['rev-parse', 'HEAD']))) {
  return repositorySourceBase(checkoutOrigin(), revision);
}

// Committed install commands name the canonical repository. The site installs from the checkout it was built from.
const canonicalRepository = 'github.com/craftsharingprotocol/craftsharingprotocol';
const canonicalInstallSource = new RegExp('git\\+https://' + canonicalRepository.replace(/[.]/g, '\\.') + '\\.git', 'g');

function rewriteInstallSources(content) {
  return content.replace(canonicalInstallSource, () => 'git+' + repositoryUrl() + '.git');
}

function sourceRoute(file, markdown = false) {
  const relative = path.relative(repositoryRoot, file).split(path.sep).join('/');
  const snapshot = snapshotPath(relative);
  if (snapshot) {
    const {view, file: specFile} = snapshot;
    const release = websiteSpecification().views.find(item => item.id === view);
    const route = specFile.endsWith('.md') && !release.pages.includes(specFile)
      ? null : specFileRoute(specFile, specRoute(view), markdown);
    if (route) return route;
    return repositorySource(release.revision) + '/' + release.directory + '/' + specFile;
  }
  const page = documentationPages.get(relative);
  if (page) return markdown ? page.markdownRoute : page.route;
  if (relative.startsWith(staticAssetsPrefix)) return '/' + relative.slice(staticAssetsPrefix.length);
  if (relative.startsWith(cliSchemaDirectory + '/')) return relative.slice(cliSchemaDirectory.length);
  if (relative.startsWith(specSourcePrefix)) {
    const route = specFileRoute(relative.slice(specSourcePrefix.length), '/specification', markdown);
    if (route) return route;
  }
  return repositorySource() + '/' + relative;
}

function specificationPages(views) {
  return views.flatMap(view => view.pages.map(file => `${snapshotRoot}/${view.id}/${file}`));
}

function publicationFiles(views) {
  const spec = views ? specificationPages(views)
    : workingSpecPages(path.join(repositoryRoot, specDirectory)).map(file => specSourcePrefix + file);
  return [...publicationIncludes, ...spec].map(file => path.join(repositoryRoot, file));
}

function sourceId(relative) {
  const source = fs.readFileSync(path.join(repositoryRoot, relative), 'utf8');
  const header = source.match(/^---\r?\n([\s\S]*?)\r?\n---/);
  const metadata = header ? yaml.load(header[1]) : {};
  return path.posix.join(path.posix.dirname(relative), metadata?.id || path.posix.basename(relative, '.md'));
}

function sidebarCategory(label, [landing, ...items]) {
  // The category link owns pagination. The ref shows the same page in the tree.
  return {
    type: 'category', label, collapsible: true, collapsed: true,
    link: {type: 'doc', id: landing.id},
    items: [{...landing, type: 'ref'}, ...items],
  };
}

function rewriteSourceLinks(fileContent, filePath, markdown = false) {
  const snapshot = snapshotPath(path.relative(repositoryRoot, filePath).split(path.sep).join('/'));
  const content = fileContent
    .replace(/src="(?:\.\.\/)+docs\/(?:logo|logos\/protocol)\/csp-protocol-banner\.svg"/g,
      'src="/logos/protocol/craft-sharing-protocol-banner.svg"')
    .replace(/src="(?:\.\.\/)+docs\/logos\//g, 'src="/logos/')
    .replace(/src="(?:\.\.\/)+docs\/assets\//g, 'src="/');
  return rewriteInstallSources(content).replace(/\]\((?![a-z]+:|\/|#|\?:)([^)#]+)(#[^)]*)?\)/g, (_match, href, anchor = '') => {
    const target = path.resolve(path.dirname(filePath), href);
    const targetSnapshot = snapshot && snapshotPath(path.relative(repositoryRoot, target).split(path.sep).join('/'));
    let route;
    if (snapshot && targetSnapshot?.view !== snapshot.view) {
      const release = websiteSpecification().views.find(view => view.id === snapshot.view);
      const source = path.posix.join(release.directory, path.posix.dirname(snapshot.file), href);
      const page = release.revision === (head ||= git(['rev-parse', 'HEAD'])) && documentationPages.get(source);
      route = page ? (markdown ? page.markdownRoute : page.route) : repositorySource(release.revision) + '/' + source;
    } else {
      route = sourceRoute(target, markdown);
    }
    if (href.endsWith('/') && route.startsWith('https://')) return '](' + route.replace('/blob/', '/tree/') + anchor + ')';
    const download = route.startsWith('/workspace/') || (route.startsWith('/specification/') && route.endsWith('.json'));
    return '](' + (!markdown && download ? 'pathname://' : '') + route + anchor + ')';
  });
}

function cardEntries(list) {
  return list.trim().split(/\r?\n/).map(line => {
    const match = line.match(/^- \[([^\]]+)\]\(([^)]+)\) (.+)$/);
    if (!match) throw new Error('Each overview card needs a Markdown link and a short description.');
    const [, title, to, description] = match;
    return {title, to, description};
  });
}

function overviewCards(entries, action) {
  const actionProp = action ? ' action={' + JSON.stringify(action) + '}' : '';
  return '<OverviewCards entries={' + JSON.stringify(entries) + '}' + actionProp + ' />';
}

function specificationNavigation(content, filePath) {
  if (!/^# /m.test(content)) return content;
  const to = file => sourceRoute(path.resolve(path.dirname(filePath), file));
  const minimal = to('docs/MINIMAL.md');
  const action = minimal.startsWith('/specification/') ? {title: 'Start with a minimal implementation', to: minimal} : undefined;
  const marked = /<!-- specification-navigation:start -->([\s\S]*?)<!-- specification-navigation:end -->/;

  if (marked.test(content)) {
    return content.replace(marked, (_block, source) => {
      const [list, actionText] = source.trim().split(/\r?\n\r?\n/);
      return overviewCards(cardEntries(list), actionText ? action : undefined);
    });
  }

  const entries = [
    ['Data model', 'spec/data-model.md', 'Defines what CSP stores and how to verify it.'],
    ['Protocol', 'spec/protocol.md', 'Defines how tools exchange Crafts through RPC.'],
    ['Client requirements', 'spec/client-requirements.md', 'Defines how clients discover, adopt, and use Crafts.'],
  ].map(([title, file, description]) => ({title, to: to(file), description}))
    .filter(entry => entry.to.startsWith('/specification/'));
  if (!entries.length) return content;

  // Released snapshots can predate the navigation markers.
  const legacyList = /^1\. \[Data model\].*(?:\r?\n(?:[ \t]+.+|2\. \[Protocol\].*|3\. \[Client requirements\].*))*/m;
  const navigation = overviewCards(entries, action);
  const updated = content.replace(legacyList, '')
    .replace(/^Start with \[Minimal implementation\]\([^)]+\) to read and verify one Craft\.\r?\n/m, '');
  const heading = /^## Implement CSP[ \t]*$/m;
  if (heading.test(updated)) return updated.replace(heading, title => title + '\n\n' + navigation);
  if (/^## /m.test(updated)) return updated.replace(/^## /m, title => navigation + '\n\n' + title);
  return updated + '\n\n' + navigation;
}

const pageWidgets = {
  [implementationDocs + '/overview.md']: [
    ['implementation-cards', (_block, list) => overviewCards(cardEntries(list)), 'OverviewCards'],
  ],
  [agentKitOverview]: [
    ['how-it-works', '<HowItWorks />', 'HowItWorks'],
    ['demo-button', (_block, list) => {
      const [, label, to] = list.match(/\[(Get Started)\]\(([^)]+)\)/);
      return '<div style={{display: \'flex\', flexWrap: \'wrap\', gap: \'0.75rem\', margin: \'0 0 2rem\'}}><ActionButton to=' + JSON.stringify(to) + '>' + label + '</ActionButton><a className="button button--primary button--lg" href="#watch-the-demo">Watch the 3-minute demo</a></div>';
    }, 'ActionButton'],
    ['safety', '<Safety />', 'Safety'],
    ['demo-video', '<DemoVideo />', 'DemoVideo'],
  ],
  [developerToolsOverview]: [
    ['build-rows', '<BuildRows />', 'BuildRows'],
  ],
};

function preprocessor({filePath, fileContent}) {
  const relative = path.relative(repositoryRoot, filePath).split(path.sep).join('/');
  const snapshot = snapshotPath(relative);
  const isSpecificationOverview = snapshot?.file === 'README.md' || relative === specSourcePrefix + 'README.md';
  if (snapshot || isSpecificationOverview || documentationPages.has(relative)) {
    fileContent = rewriteSourceLinks(fileContent, filePath);
  }
  if (isSpecificationOverview) {
    const overview = fileContent.replace(/^# .+$/m, '# ' + documentationSections.specification.label);
    const navigation = specificationNavigation(overview, filePath);
    return navigation === overview ? overview : navigation + "\nimport OverviewCards from '@site/src/components/OverviewCards';\n";
  }
  const widgets = pageWidgets[relative];
  if (widgets) {
    const imports = [];
    for (const [name, replacement, component] of widgets) {
      const marked = new RegExp(`<!-- ${name}:start -->([\\s\\S]*?)<!-- ${name}:end -->`);
      if (!marked.test(fileContent)) continue;
      fileContent = fileContent.replace(marked, replacement);
      if (component) imports.push(`import ${component} from '@site/src/components/${component}';`);
    }
    return imports.length ? fileContent + '\n' + imports.join('\n') + '\n' : fileContent;
  }
  if (snapshot?.file === 'spec/openrpc.md') {
    return fileContent + `\nimport contract from './openrpc.json';\nimport OpenRpcReference from '@site/src/components/OpenRpcReference';\nimport {referenceToc} from '@site/src/components/OpenRpcReference/model.mjs';\n\nexport const toc = referenceToc(contract);\n\n<OpenRpcReference document={contract} />\n`;
  }
  return fileContent;
}

async function parseFrontMatter(params) {
  const result = await params.defaultParseFrontMatter(params);
  const route = sourceRoute(params.filePath);
  const relative = path.relative(repositoryRoot, params.filePath).split(path.sep).join('/');
  const page = documentationPages.get(relative);
  if (!page && !route.startsWith('/specification')) return result;
  const title = page?.title;
  const snapshot = snapshotPath(relative);
  const sidebar = page?.sidebar ?? (snapshot ? 'specification-' + snapshot.view : 'specification');
  result.frontMatter = {...result.frontMatter, slug: route, displayed_sidebar: sidebar, ...(title ? {title} : {})};
  if (snapshot?.file === 'README.md' || relative === specSourcePrefix + 'README.md') {
    result.frontMatter.title ??= documentationSections.specification.label;
    result.frontMatter.hide_title ??= true;
  }
  return result;
}

module.exports = {agentKitOverview, architectureOverview, backends, canonicalRepository, checkoutRepository, cli, cliSchemaDirectory, commands, components, conformance, developerToolsOverview, documentationRoutes, documentationSections, guides, implementationDocs, implementationsRoute, inspector, parseFrontMatter, pluginDocs, preprocessor, publicationFiles, publicationIncludes, repositorySourceBase, repositoryUrl, rewriteSourceLinks, sdk, sidebarCategory, sourceId, sourceRoute, specificationPages, workspace};
