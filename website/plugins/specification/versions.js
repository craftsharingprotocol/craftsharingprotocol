const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');

const specDirectory = 'specification';
const historicalSpecDirectory = 'csp-spec';
const snapshotRoot = 'website/.generated-spec';
const specTag = /^spec-v((?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))$/;
const bundle = 'spec/openrpc.json';
const schemaDirectory = 'spec/schemas';
const conformanceReadme = 'conformance/README.md';
const schemaReadme = schemaDirectory + '/README.md';
const openrpcPage = 'spec/openrpc.md';
const openrpcContent = `---
title: OpenRPC
toc_max_heading_level: 3
---
# OpenRPC

[Download the OpenRPC bundle](openrpc.json).
`;
const schemaName = /^[\w-]+\.schema\.json$/;
const isPage = file => file === 'README.md' || file === schemaReadme || file === conformanceReadme || /^(spec|docs)\/[\w-]+\.md$/.test(file);

function workingSpecFiles(source) {
  const files = ['', 'spec', 'docs', schemaDirectory].flatMap(directory =>
    fs.readdirSync(path.join(source, directory), {withFileTypes: true})
      .filter(entry => entry.isFile()).map(entry => path.posix.join(directory, entry.name)));
  if (fs.existsSync(path.join(source, conformanceReadme))) files.push(conformanceReadme);
  return files;
}

function workingSpecPages(source) {
  return workingSpecFiles(source).filter(isPage);
}

function compareVersions(a, b) {
  const fields = b.slice(1).split('.').map(BigInt);
  for (const [i, value] of a.slice(1).split('.').map(BigInt).entries()) {
    if (value !== fields[i]) return value < fields[i] ? 1 : -1;
  }
  return 0;
}

function specRoute(view) {
  return '/specification' + (view === 'current' ? '' : '/' + view);
}

function snapshotPath(relative) {
  if (!relative.startsWith(snapshotRoot + '/')) return null;
  const [view, ...parts] = relative.slice(snapshotRoot.length + 1).split('/');
  return {view, file: parts.join('/')};
}

function specFileRoute(file, prefix, markdown = false) {
  if (file === bundle || (path.posix.dirname(file) === schemaDirectory && schemaName.test(path.posix.basename(file)))) {
    return prefix + '/' + file.slice('spec/'.length);
  }
  if (file === conformanceReadme) return prefix + '/conformance' + (markdown ? '.md' : '');
  if (file === schemaReadme) return prefix + '/json-schemas' + (markdown ? '.md' : '');
  if (isPage(file)) {
    const name = path.posix.basename(file, '.md');
    return prefix + (name === 'README' && !markdown ? '' : '/' + name + (markdown ? '.md' : ''));
  }
  return null;
}

function prepareSpecification(root, draftRef) {
  const git = (...args) => execFileSync('git', args, {cwd: root, maxBuffer: 16 * 1024 * 1024});
  const text = (...args) => git(...args).toString('utf8').trim();
  const commit = ref => text('rev-parse', '--verify', '--end-of-options', ref + '^{commit}');
  function directoryAt(revision) {
    const entries = text('ls-tree', '--name-only', revision, '--', specDirectory, historicalSpecDirectory).split('\n');
    const directory = [specDirectory, historicalSpecDirectory].find(name => entries.includes(name));
    if (!directory) throw new Error('Missing specification directory at ' + revision);
    return directory;
  }
  const read = ({revision, directory}, file) => git('show', revision + ':' + directory + '/' + file);
  const draftRevision = commit(draftRef || 'HEAD');
  const draft = {
    id: 'draft', label: 'Draft', revision: draftRevision, workingTree: !draftRef,
    directory: draftRef ? directoryAt(draftRevision) : specDirectory,
  };
  const releaseTags = text('for-each-ref', '--format=%(refname:short)', 'refs/tags/spec-v*');
  const releases = releaseTags.split('\n').filter(Boolean).map(tag => {
    const match = specTag.exec(tag);
    if (!match) throw new Error(`Invalid CSP specification release tag: ${tag}`);
    const version = match[1];
    const revision = commit('refs/tags/' + tag);
    const directory = directoryAt(revision);
    if (read({revision, directory}, 'VERSION').toString('utf8').trim() !== version) {
      throw new Error(`Specification tag ${tag} does not match ${directory}/VERSION at ${revision}`);
    }
    return {id: 'v' + version, label: 'v' + version, revision, directory, workingTree: false};
  }).sort((a, b) => compareVersions(a.id, b.id));
  const views = [{...(releases[0] || draft), id: 'current'}, draft, ...releases];
  const destination = path.join(root, snapshotRoot);
  fs.mkdirSync(destination, {recursive: true});
  for (const entry of fs.readdirSync(destination, {withFileTypes: true})) {
    if (entry.isDirectory() && !views.some(view => view.id === entry.name)) {
      fs.rmSync(path.join(destination, entry.name), {recursive: true, force: true});
    }
  }

  function materialize(view) {
    const folder = path.join(destination, view.id);
    const source = path.join(root, view.directory);
    const prefix = view.directory + '/';
    const files = view.workingTree
      ? workingSpecFiles(source)
      : text('ls-tree', '-r', '--name-only', view.revision, '--', prefix)
        .split('\n').filter(Boolean).map(file => file.slice(prefix.length));
    const pages = files.filter(isPage);
    if (!pages.includes(openrpcPage)) pages.push(openrpcPage);
    const schemas = files.filter(file => path.posix.dirname(file) === schemaDirectory
      && schemaName.test(path.posix.basename(file)));
    if (!pages.includes('README.md')) throw new Error(`Missing specification README for ${view.label}`);
    if (!schemas.length) throw new Error(`No specification schemas for ${view.label} at ${view.revision}`);
    const owned = [...pages, bundle, ...schemas];
    for (const file of owned) {
      const bytes = file === openrpcPage ? Buffer.from(openrpcContent)
        : view.workingTree ? fs.readFileSync(path.join(source, file)) : read(view, file);
      const target = path.join(folder, file);
      if (!fs.existsSync(target) || !fs.readFileSync(target).equals(bytes)) {
        fs.mkdirSync(path.dirname(target), {recursive: true});
        fs.writeFileSync(target, bytes);
      }
    }
    for (const directory of ['', 'spec', 'docs', schemaDirectory, 'conformance']) {
      const parent = path.join(folder, directory);
      if (!fs.existsSync(parent)) continue;
      for (const entry of fs.readdirSync(parent, {withFileTypes: true})) {
        if (entry.isFile() && !owned.includes(path.posix.join(directory, entry.name))) {
          fs.unlinkSync(path.join(parent, entry.name));
        }
      }
    }
    view.pages = pages;
  }

  for (const view of views) materialize(view);
  return {views, refreshDraft: () => views.filter(view => view.workingTree).forEach(materialize)};
}

let publication;
function websiteSpecification() {
  publication ||= prepareSpecification(path.resolve(__dirname, '../../..'), process.env.CSP_SPEC_DRAFT_REF);
  return publication;
}

module.exports = {prepareSpecification, snapshotPath, snapshotRoot, specDirectory, specFileRoute, specRoute, websiteSpecification, workingSpecPages};
