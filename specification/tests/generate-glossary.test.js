const assert = require('node:assert/strict');
const test = require('node:test');
const {render} = require('../scripts/generate-glossary');

const section = '<a id="section"></a>\n\n### 1.2 Section\n\n';
const mark = line => `<!-- glossary -->\n\n${line}\n\n`;
const documents = (model, protocol = '') => new Map([
  ['data-model.md', model],
  ['protocol.md', protocol],
]);

test('sorts definitions across sources and links to the original sections', () => {
  const output = render(documents(
    section + mark('**Zebra.** See [details](#section).'),
    section + mark('**Asset.** A supporting file.'),
  ));
  assert.match(output, /- \*\*Asset\.\*\* A supporting file\. \[Protocol §1\.2\]\(protocol\.md#section\)\n- \*\*Zebra\.\*\* See \[details\]\(data-model\.md#section\)\. \[Data model §1\.2\]\(data-model\.md#section\)/);
});

test('joins wrapped definition lines and keeps the section link', () => {
  const wrapped = section + mark('**Craft revision.**\nOne immutable published state\nof a Craft.');
  const singleLine = section + mark('**Craft revision.** One immutable published state of a Craft.');
  assert.equal(render(documents(wrapped + 'Other prose.')), render(documents(singleLine)));
  assert.match(render(documents(wrapped)), /\[Data model §1\.2\]\(data-model\.md#section\)/);
});

test('stops a definition at the next Markdown block', () => {
  const model = section + '<!-- glossary -->\n\n**Asset.** A supporting\nfile.';
  for (const block of ['- A list item', '## Another section', '`'.repeat(3) + 'json']) {
    assert.equal(render(documents(model + '\n' + block + '\n')), render(documents(model)));
  }
});

test('ignores markers and headings inside fenced examples', () => {
  const code = '\x60\x60\x60\x60markdown\n\x60\x60\x60\n### 2.3 Example\n\n' +
    mark('**Example.** A sample term.') + '\x60\x60\x60\x60\n\n';
  const output = render(documents(section + code + mark('**Asset.** A supporting file.')));
  assert.doesNotMatch(output, /Example/);
  assert.match(output, /data-model\.md#section/);
});

test('rejects duplicate terms regardless of case across sources', () => {
  assert.throws(() => render(documents(
    section + mark('**Store.** One definition.'),
    section + mark('**store.** A second definition.'),
  )), /protocol\.md:5 duplicates "store" from data-model\.md:5/);
});

test('rejects malformed markers and definitions', () => {
  for (const block of [
    mark('**Store** A location.'),
    mark('**Store.**\n\nA separate paragraph.'),
    '<!-- glossary: store -->\n\n**Store.** A location.\n',
  ]) {
    assert.throws(() => render(documents(section + block)), /data-model\.md:5 must mark/);
  }
});

test('requires an explicitly anchored section', () => {
  const model = section + '#### 1.2.1 Without an anchor\n\n' + mark('**Store.** A location.');
  assert.throws(() => render(documents(model)), /needs a stable anchored section/);
});
