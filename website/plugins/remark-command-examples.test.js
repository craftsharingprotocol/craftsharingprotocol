const assert = require('node:assert/strict');
const test = require('node:test');
const commandExamples = require('./remark-command-examples');

async function transform(markdown) {
  const {createProcessor} = await import('@mdx-js/mdx');
  const tree = createProcessor().parse(markdown);
  commandExamples()(tree);
  return tree.children;
}

test('pairs terminal commands and agent prompts with their labeled results', async () => {
  const groups = await transform([
    '```sh title="Terminal"',
    'csp init workspace --check',
    '```',
    '',
    '```text title="Expected output"',
    'CSP setup is ready.',
    '```',
    '',
    '```sh title="Terminal"',
    'csp status',
    '```',
    '',
    '```text title="Sample output"',
    'Workspace: /home/alice/.csp',
    '```',
    '',
    '```user title="AI agent"',
    '/csp:capture Save what we learned.',
    '```',
    '',
    '```agent title="Sample response"',
    '⏺ I saved a draft named "retry".',
    '```',
  ].join('\n'));

  assert.deepEqual(groups.map(group => group.name), ['CommandExample', 'CommandExample', 'CommandExample']);
  assert.deepEqual(groups.map(group => Object.fromEntries(group.attributes.map(({name, value}) => [name, value]))), [
    {title: 'Terminal', inputLabel: 'Command', outputLabel: 'Expected output', output: 'CSP setup is ready.'},
    {title: 'Terminal', inputLabel: 'Command', outputLabel: 'Sample output', output: 'Workspace: /home/alice/.csp'},
    {title: 'AI agent', inputLabel: 'You', outputLabel: 'Sample response', output: '⏺ I saved a draft named "retry".'},
  ]);
  assert.deepEqual(groups.map(group => group.children.map(({type, lang, meta, value}) => [type, lang, meta, value])), [
    [['code', 'sh', null, 'csp init workspace --check']],
    [['code', 'sh', null, 'csp status']],
    [['code', 'user', null, '/csp:capture Save what we learned.']],
  ]);
});

test('leaves separate and unrelated code blocks alone', async () => {
  const nodes = await transform([
    '```sh title="Terminal"',
    'csp init workspace --check',
    '```',
    '',
    'Continue when the workspace is ready.',
    '',
    '```text title="Expected output"',
    'CSP setup is ready.',
    '```',
    '',
    '```user title="AI agent"',
    '/csp:capture Save what we learned.',
    '```',
    '',
    '```text title="Sample response"',
    'An unrelated text block.',
    '```',
  ].join('\n'));

  assert.deepEqual(nodes.map(({type, meta}) => [type, meta]), [
    ['code', 'title="Terminal"'],
    ['paragraph', undefined],
    ['code', 'title="Expected output"'],
    ['code', 'title="AI agent"'],
    ['code', 'title="Sample response"'],
  ]);
});
