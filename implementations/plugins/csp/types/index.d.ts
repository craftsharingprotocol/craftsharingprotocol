export type CraftHint = {
  id: string
  text: string
  when: string
  at: number
  from?: string
  created?: boolean
  ignored?: boolean
}

export type CraftHintSort = 'newest' | 'todo'

declare module 'claude-code' {
  interface PluginState {
    csp: {
      hints: CraftHint[]
      seenCount: number
      sort: CraftHintSort
      ignoredOpen: boolean
    }
  }
}
