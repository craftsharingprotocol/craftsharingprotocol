// @ts-check
const fs = require('node:fs');
const path = require('node:path');
const {snapshotRoot, specDirectory, specFileRoute, specRoute, websiteSpecification} = require('./versions');

function versionNavigation(views) {
  const [current, draft, ...releases] = views;
  const latest = releases[0];
  const pagesByRoute = {};
  const versions = [];

  for (const view of views) {
    const version = view === current ? latest ?? draft : view;
    const overview = specRoute(view.id);
    const pages = {};
    for (const file of view.pages) {
      const route = specFileRoute(file, overview);
      pages[file] = route;
      pagesByRoute[route] = {file, version: version.id, overview};
    }
    if (view !== current) {
      versions.push({id: view.id, label: view.label, latest: view === latest, overview, pages});
    }
  }

  return {pagesByRoute, versions};
}

module.exports = function specSchemas(context, {publication = websiteSpecification()} = {}) {
  const {siteDir} = context;
  const generated = path.join(siteDir, '.generated-spec-schemas');

  function publish(root) {
    for (const {id} of publication.views) {
      const source = path.resolve(siteDir, '..', snapshotRoot, id, 'spec');
      const destination = path.join(root, specRoute(id));
      const schemas = path.join(destination, 'schemas');
      fs.rmSync(schemas, {recursive: true, force: true});
      fs.mkdirSync(schemas, {recursive: true});
      for (const entry of fs.readdirSync(path.join(source, 'schemas'), {withFileTypes: true})) {
        if (entry.isFile() && entry.name.endsWith('.schema.json')) {
          fs.copyFileSync(path.join(source, 'schemas', entry.name), path.join(schemas, entry.name));
        }
      }
      fs.copyFileSync(path.join(source, 'openrpc.json'), path.join(destination, 'openrpc.json'));
    }
  }

  return {
    name: 'csp-spec-schemas',
    getPathsToWatch() {
      const root = path.resolve(siteDir, '..', specDirectory).split(path.sep).join('/');
      return publication.views.some(view => view.workingTree)
        ? ['README.md', 'conformance/README.md', 'spec/*.md', 'docs/*.md', 'spec/openrpc.json', 'spec/schemas/README.md', 'spec/schemas/*.json'].map(file => root + '/' + file)
        : [];
    },
    async loadContent() {
      publication.refreshDraft();
      fs.rmSync(generated, {recursive: true, force: true});
      publish(generated);
      return versionNavigation(publication.views);
    },
    async contentLoaded({content, actions}) {
      actions.setGlobalData(content);
    },
    async postBuild({outDir}) {
      publish(outDir);
      for (const {id} of publication.views) {
        const directory = path.join(outDir, specRoute(id));
        // Downloads create directories beside Docusaurus's flat HTML entry pages.
        fs.copyFileSync(directory + '.html', path.join(directory, 'index.html'));
      }
    },
  };
};
