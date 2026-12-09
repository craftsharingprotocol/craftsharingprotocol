import { expect, test } from 'claude-code/testing'

import { parseHints } from './parse'

const hint = (what: string, when: string) =>
  `\`⬣ Craft hint ───────\`\n${what}\n\n\`▸ when\` ${when}\n\`─────────\``

test('finds nothing in a plain answer', () => {
  expect(parseHints('done', 't1')).toEqual([])
})

test('reads every hint in an answer', () => {
  const answer = `ok\n${hint('A', 'x')}\n${hint('B', 'y')}`
  expect(parseHints(answer, 't1')).toEqual([
    { id: 't1:0', text: 'A', when: 'x' },
    { id: 't1:1', text: 'B', when: 'y' },
  ])
})
