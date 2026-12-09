import assert from 'node:assert/strict';
import test from 'node:test';
import {addPrompts, stripPrompts} from './prompt.mjs';

test('adds a shell prompt to each command but not to continuations, comments, or blanks', () => {
  const code = [
    '# Install',
    'uv sync --locked',
    'uv run csp-inspector -- \\',
    '  serve --stdio',
    '',
    'csp status',
  ].join('\n');

  assert.equal(addPrompts(code, 'sh'), [
    '# Install',
    '$ uv sync --locked',
    '$ uv run csp-inspector -- \\',
    '  serve --stdio',
    '',
    '$ csp status',
  ].join('\n'));
  assert.equal(stripPrompts(addPrompts(code, 'sh')), code);
});

test('adds an agent prompt to user fences', () => {
  assert.equal(addPrompts('/csp:capture Save what we learned.', 'user'), '❯ /csp:capture Save what we learned.');
});

test('keeps existing prompts and leaves other languages alone', () => {
  assert.equal(addPrompts('$ csp status', 'sh'), '$ csp status');
  assert.equal(addPrompts('csp status', 'bash'), 'csp status');
  assert.equal(addPrompts('csp status', 'text'), 'csp status');
});
