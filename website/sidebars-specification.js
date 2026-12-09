const {sidebarCategory, sourceId} = require('./documentation-sources');
const {snapshotRoot, websiteSpecification} = require('./plugins/specification/versions');

const {views} = websiteSpecification();

function sidebar(view) {
  const prefix = `${snapshotRoot}/${view.id}/`;
  const pages = new Set(view.pages);
  function doc(file, label) {
    if (!pages.delete(file)) return null;
    return {type: 'doc', id: sourceId(prefix + file), ...(label ? {label} : {})};
  }
  function group(label, items) {
    const children = items.filter(Boolean);
    return children.length ? sidebarCategory(label, children) : null;
  }
  const articles = [
    doc('README.md', 'Overview'),
    group('Data model', [
      doc('spec/data-model.md', 'Data model specification'),
      doc('spec/schemas/README.md', 'JSON Schemas'),
    ]),
    group('Protocol', [
      doc('spec/protocol.md', 'Protocol specification'),
      doc('spec/openrpc.md'),
      doc('spec/protocol-errors.md'),
    ]),
    doc('spec/client-requirements.md', 'Client requirements'),
    group('Build and test', [
      doc('docs/MINIMAL.md', 'Minimal implementation'),
      doc('docs/build-a-client.md', 'Build a client'),
      doc('docs/build-a-backend.md', 'Build a backend'),
      doc('conformance/README.md', 'Conformance'),
    ]),
    group('Reference', [
      doc('spec/glossary.md'),
      doc('docs/LIMITATIONS.md', 'Known limitations'),
      doc('docs/ROADMAP.md'),
      doc('docs/faq.md', 'FAQ'),
      doc('docs/contributors.md'),
    ]),
  ].filter(Boolean);
  articles.push(...Array.from(pages, file => doc(file)));
  return articles;
}

module.exports = Object.fromEntries(views.map(view => ['specification-' + view.id, sidebar(view)]));
