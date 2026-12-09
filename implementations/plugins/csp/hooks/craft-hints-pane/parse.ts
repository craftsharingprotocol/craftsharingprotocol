import type { CraftHint } from '../../types'

export type ParsedHint = Omit<CraftHint, 'at'>

const HINT = /`?⬣ Craft hint[^\n]*\n([\s\S]*?)`?▸ when`?\s*([^\n]*)/g

export const parseHints = (answer: string, turnId: string): ParsedHint[] =>
  Array.from(answer.matchAll(HINT), (m, i) => ({
    id: `${turnId}:${i}`,
    text: m[1].trim(),
    when: m[2].trim(),
  }))
