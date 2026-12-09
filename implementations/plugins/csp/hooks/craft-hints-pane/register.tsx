import { atom, read, update } from 'claude-code'
import type { EngineInterface as Engine, Register } from 'claude-code'

import type { CraftHint, CraftHintSort } from '../../types'
import { parseHints } from './parse'

const PANE = 'craft_hints'
const TITLE = 'Craft hints'
const KEEP = 100
const hints = atom({ plugin: 'csp', key: 'hints' } as const, [] as CraftHint[])
const seenCount = atom({ plugin: 'csp', key: 'seenCount' } as const, 0)
const sort = atom({ plugin: 'csp', key: 'sort' } as const, 'newest' as CraftHintSort)
const ignoredOpen = atom({ plugin: 'csp', key: 'ignoredOpen' } as const, false)

async function markSeen($: Engine): Promise<void> {
  const total = (await read($, hints)).length
  await update($, seenCount, () => total)
}

async function openPane($: Engine): Promise<void> {
  await $.ui.open({ id: PANE, title: TITLE })
  await markSeen($)
}

async function patch($: Engine, id: string, change: Partial<CraftHint>): Promise<void> {
  await update($, hints, all => all.map(one => (one.id === id ? { ...one, ...change } : one)))
}

export const register: Register = on => {
  let lastPrompt = ''

  on('session.start', async ($, e, next) => {
    await $.command.register({
      name: 'craft_hints',
      description: 'List the craft hints raised in this session',
    })

    return next(e)
  })

  on('command.run', { command: 'craft_hints' }, async $ => {
    await openPane($)

    return { text: 'Craft hints pane opened.' }
  })

  on('prompt.submit', async ($, e, next) => {
    if (!e.text.startsWith('/')) lastPrompt = e.text.replace(/\s+/g, ' ').trim().slice(0, 80)

    return next(e)
  })

  on('turn.complete', async ($, e, next) => {
    const found = parseHints(e.answer, e.turnId)
    if (found.length === 0) return next(e)
    const at = await $.clock.now()
    const isFirst = (await read($, hints)).length === 0
    await update($, hints, list =>
      [...list, ...found.map(hint => ({ ...hint, at, from: lastPrompt }))].slice(-KEEP),
    )
    const isOpen = (await $.ui.panes()).some(pane => pane.id === PANE)
    if (isFirst || isOpen) await openPane($)

    return next(e)
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const list = await read($, hints)
    const seen = await read($, seenCount)
    const fresh = list.filter((hint, i) => i >= seen && !hint.ignored).length
    if (e.props.hasSurvey || fresh === 0) return next(e)
    const { Box, Text, Button } = $.ui.resolve(e)

    return (
      <Box gap={1}>
        <Text color="cyan">⬣</Text>
        <Text>
          {fresh} new craft {fresh === 1 ? 'hint' : 'hints'}
        </Text>
        <Button key="band-open" onPress={() => openPane($)}>
          Open
        </Button>
      </Box>
    )
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button } = $.ui.resolve(e)
    const list = await read($, hints)
    const seen = await read($, seenCount)
    const mode = await read($, sort)
    const isIgnoredOpen = await read($, ignoredOpen)
    const numbered = list.map((hint, i) => ({ hint, n: i + 1 })).reverse()
    const open = numbered.filter(one => !one.hint.ignored)
    const active =
      mode === 'todo'
        ? [...open.filter(one => !one.hint.created), ...open.filter(one => one.hint.created)]
        : open
    const ignored = numbered.filter(one => one.hint.ignored)
    const create = async (hint: CraftHint) => {
      await patch($, hint.id, { created: true })
      await $.prompt.fill({ text: `/csp:capture ${hint.text}\n\nWhen: ${hint.when}` })
    }

    return (
      <Box flexDirection="column" paddingX={1} gap={1}>
        <Box gap={2}>
          <Text bold color="cyan">
            ⬣ Craft hints{open.length > 0 ? ` (${open.length})` : ''}
          </Text>
          {open.length > 1 && (
            <Button
              key="sort"
              plain
              onPress={() => update($, sort, v => (v === 'newest' ? 'todo' : 'newest'))}
            >
              {mode === 'newest' ? 'Sort: newest first' : 'Sort: to do first'}
            </Button>
          )}
        </Box>
        {active.length === 0 && (
          <Box flexDirection="column">
            <Text>{ignored.length > 0 ? 'All hints ignored.' : 'Nothing has cleared the bar yet.'}</Text>
            <Text dimColor>Hints appear here as they are raised at the end of a response.</Text>
          </Box>
        )}
        {active.map(({ hint, n }) => {
          return (
            <Box flexDirection="column" borderStyle="round" borderColor="gray" paddingX={1}>
              <Text dimColor>
                #{n} · {clock(hint.at)}
                {n > seen ? <Text color="cyan"> · new</Text> : null}
                {hint.created ? <Text color="green"> · created</Text> : null}
              </Text>
              <Text bold>{hint.text}</Text>
              <Text>
                <Text color="yellow">▸ when </Text>
                <Text dimColor>{hint.when}</Text>
              </Text>
              {hint.from ? <Text dimColor>after: {hint.from}</Text> : null}
              <Box gap={1}>
                <Button
                  key={`create:${hint.id}`}
                  variant="primary"
                  onPress={() => create(hint)}
                >
                  Create
                </Button>
                <Button
                  key={`copy:${hint.id}`}
                  onPress={press => {
                    $.ui.copy({ text: `${hint.text}\n\nWhen: ${hint.when}`, surface: press.surface })
                    $.ui.toast('Copied hint')
                  }}
                >
                  Copy
                </Button>
                <Button
                  key={`ignore:${hint.id}`}
                  onPress={() => patch($, hint.id, { ignored: true })}
                >
                  Ignore
                </Button>
              </Box>
            </Box>
          )
        })}
        {ignored.length > 0 && (
          <Box flexDirection="column" gap={1}>
            <Button key="ignored-toggle" plain onPress={() => update($, ignoredOpen, v => !v)}>
              {`${isIgnoredOpen ? '▾' : '▸'} Ignored (${ignored.length})`}
            </Button>
            {isIgnoredOpen &&
              ignored.map(({ hint, n }) => (
                <Box flexDirection="column" borderStyle="round" borderColor="gray" paddingX={1}>
                  <Text dimColor>
                    #{n} · {clock(hint.at)} · ignored
                  </Text>
                  <Text dimColor>{hint.text}</Text>
                  <Text dimColor>▸ when {hint.when}</Text>
                  <Box>
                    <Button key={`restore:${hint.id}`} onPress={() => patch($, hint.id, { ignored: false })}>
                      Restore
                    </Button>
                  </Box>
                </Box>
              ))}
          </Box>
        )}
        <Text dimColor>
          <Text color="cyan">/csp:capture</Text> to capture
        </Text>
      </Box>
    )
  })
}

const pad = (n: number) => String(n).padStart(2, '0')

const clock = (at: number): string => {
  const d = new Date(at)

  return `${pad(d.getHours())}:${pad(d.getMinutes())}`
}
