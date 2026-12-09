const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const {execFileSync} = require('node:child_process');
const specSchemas = require('./index');
const {prepareSpecification, snapshotRoot} = require('./versions');

function checkout(t, directory = 'specification') {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'csp-spec-versions-'));
  t.after(() => fs.rmSync(root, {recursive: true, force: true}));
  const siteDir = path.join(root, 'website');
  let source = path.join(root, directory);
  const git = (...args) => execFileSync('git', [
    '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false', '-c', 'tag.gpgSign=false',
    '-c', 'user.name=Test', '-c', 'user.email=test@example.com', '-C', root, ...args,
  ], {encoding: 'utf8'}).trim();
  function write(file, content) {
    const destination = path.join(source, file);
    fs.mkdirSync(path.dirname(destination), {recursive: true});
    fs.writeFileSync(destination, content);
  }
  function publish(version, text) {
    write('VERSION', version + '\n');
    write('README.md', '# ' + text + '\n');
    write('spec/protocol.md', '# ' + text + ' protocol\n');
    write('docs/MINIMAL.md', '# ' + text + ' example\n');
    write('spec/openrpc-src.json', '{}\n');
    write('spec/openrpc.json', `{ "title": "${text}" }\n`);
    write('spec/schemas/README.md', '# ' + text + ' schemas\n');
    write('spec/schemas/store.schema.json', `{ "title": "${text}" }\n`);
    write('spec/schemas/use.schema.json', '{ "$ref": "store.schema.json" }\n');
    git('add', '-A');
    git('commit', '-qm', text);
    return git('rev-parse', 'HEAD');
  }
  git('init', '-q', '-b', 'main');
  function moveSpecification() {
    const destination = path.join(root, 'specification');
    fs.renameSync(source, destination);
    source = destination;
  }
  return {git, root, siteDir, source, write, publish, moveSpecification};
}

test('deploys draft and releases from their Git commits, with release-consistent bytes', async t => {
  const {git, root, siteDir, write, publish, moveSpecification} = checkout(t, 'csp-spec');
  const first = publish('0.9.0', 'first');
  git('tag', '-a', 'spec-v0.9.0', '-m', 'First');
  moveSpecification();
  write('docs/faq.md', '# FAQ\n');
  write('conformance/README.md', '# Conformance\n');
  const second = publish('0.10.0', 'second');
  git('tag', 'spec-v0.10.0');
  const main = publish('0.11.0', 'draft');
  git('tag', 'v9.0.0'); // Implementation tag, outside the spec release namespace.
  git('checkout', '--quiet', '--detach', first);
  fs.writeFileSync(path.join(root, 'csp-spec/README.md'), '# Uncommitted\n');

  const publication = prepareSpecification(root, 'refs/heads/main');
  assert.deepEqual(publication.views.map(({id, revision, directory}) => [id, revision, directory]), [
    ['current', second, 'specification'], ['draft', main, 'specification'],
    ['v0.10.0', second, 'specification'], ['v0.9.0', first, 'csp-spec'],
  ]);
  const outDir = path.join(root, 'build');
  const plugin = specSchemas({siteDir}, {publication});
  assert.deepEqual(plugin.getPathsToWatch(), []);
  const navigation = await plugin.loadContent();
  assert.deepEqual(navigation.pagesByRoute['/specification/protocol'], {
    file: 'spec/protocol.md', version: 'v0.10.0', overview: '/specification',
  });
  assert.deepEqual(navigation.pagesByRoute['/specification/draft/protocol'], {
    file: 'spec/protocol.md', version: 'draft', overview: '/specification/draft',
  });
  assert.deepEqual(navigation.versions.map(({id, latest}) => [id, latest]), [
    ['draft', false], ['v0.10.0', true], ['v0.9.0', false],
  ]);
  assert.equal(navigation.versions[1].pages['spec/protocol.md'], '/specification/v0.10.0/protocol');
  assert.equal(navigation.versions[1].pages['docs/faq.md'], '/specification/v0.10.0/faq');
  assert.equal(navigation.versions[2].pages['docs/faq.md'], undefined);
  assert.equal(navigation.versions[1].pages['conformance/README.md'], '/specification/v0.10.0/conformance');
  assert.equal(navigation.versions[2].pages['conformance/README.md'], undefined);
  assert.equal(navigation.versions[2].overview, '/specification/v0.9.0');
  fs.mkdirSync(path.join(outDir, 'specification'), {recursive: true});
  fs.writeFileSync(path.join(outDir, 'specification.html'), '<h1>current</h1>');
  for (const id of ['draft', 'v0.9.0', 'v0.10.0']) {
    fs.writeFileSync(path.join(outDir, 'specification', id + '.html'), '<h1>' + id + '</h1>');
  }
  await plugin.postBuild({outDir});

  for (const [id, label] of [['current', 'second'], ['draft', 'draft'], ['v0.10.0', 'second'], ['v0.9.0', 'first']]) {
    const snapshot = path.join(root, snapshotRoot, id);
    assert.equal(fs.readFileSync(path.join(snapshot, 'README.md'), 'utf8'), '# ' + label + '\n');
    assert.equal(fs.readFileSync(path.join(snapshot, 'spec/schemas/README.md'), 'utf8'), '# ' + label + ' schemas\n');
    const contract = '{ "title": "' + label + '" }\n';
    assert.equal(fs.readFileSync(path.join(snapshot, 'spec/openrpc.json'), 'utf8'), contract);
    assert.equal(fs.readFileSync(path.join(snapshot, 'spec/schemas/store.schema.json'), 'utf8'), contract);
    assert.match(fs.readFileSync(path.join(snapshot, 'spec/openrpc.md'), 'utf8'), /\]\(openrpc\.json\)/);
    const directory = path.join(outDir, 'specification', id === 'current' ? '' : id);
    assert.equal(fs.readFileSync(path.join(directory, 'index.html'), 'utf8'), '<h1>' + id + '</h1>');
    for (const destination of [path.join(siteDir, '.generated-spec-schemas'), outDir]) {
      const published = path.join(destination, 'specification', id === 'current' ? '' : id);
      const filenames = ['openrpc.json', 'schemas/store.schema.json', 'schemas/use.schema.json'];
      for (const name of filenames) {
        assert.deepEqual(fs.readFileSync(path.join(published, name)), fs.readFileSync(path.join(snapshot, 'spec', name)));
      }
      assert.equal(fs.existsSync(path.join(published, 'openrpc-src.json')), false);
    }
  }
});

test('previews working changes and drops removed draft schemas', async t => {
  const {root, siteDir, source, write, publish} = checkout(t);
  publish('0.1.0', 'main');
  const publication = prepareSpecification(root);
  const plugin = specSchemas({siteDir}, {publication});
  const navigation = await plugin.loadContent();
  assert.deepEqual(navigation.versions.map(({id}) => id), ['draft']);
  assert.equal(navigation.pagesByRoute['/specification'].version, 'draft');
  assert.ok(plugin.getPathsToWatch().includes(source + '/spec/openrpc.json'));
  write('spec/openrpc.json', '{ "title": "edited" }\n');
  fs.unlinkSync(path.join(source, 'spec/schemas/use.schema.json'));
  await plugin.loadContent();
  for (const id of ['', 'draft']) {
    const published = path.join(siteDir, '.generated-spec-schemas', 'specification', id);
    assert.equal(fs.readFileSync(path.join(published, 'openrpc.json'), 'utf8'), '{ "title": "edited" }\n');
    assert.equal(fs.existsSync(path.join(published, 'schemas/use.schema.json')), false);
  }
  fs.unlinkSync(path.join(source, 'spec/openrpc.json'));
  await assert.rejects(plugin.loadContent(), /ENOENT/);
});

test('spec release tags must match the VERSION in the tagged commit', t => {
  const {git, root, publish} = checkout(t);
  publish('0.1.0', 'main');
  git('tag', 'spec-v0.1.0');
  assert.ok(prepareSpecification(root).views.some(view => view.id === 'v0.1.0'));
  git('tag', 'spec-v0.2.0');
  assert.throws(() => prepareSpecification(root), /spec-v0\.2\.0 does not match specification\/VERSION/);
});
