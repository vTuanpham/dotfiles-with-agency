import { expect, mock, test } from 'claude-code/testing'
import type { EngineInterface } from 'claude-code'
import { quotaTick } from '../hooks/register'
import { quotaDetails } from '../hooks/sources/accounts'
import { quotaText } from '../hooks/crew-row'
import type { WakeChip, WakeQuota } from '../types'
import { job, snapshot } from './status-world'

const chip = (owner?: string, running = true): WakeChip => ({
  owner, name: 'worker', backend: 'codex', account: '01', model: 'gpt-6-sol', effort: 'high',
  running, isStale: false, since: 1,
})

function quotaEngine() {
  const calls: string[][] = []
  const writes: string[] = []
  const values = new Map<string, unknown>([['owners', ['owner']], ['chips', []], ['quotas', []], ['quotaErrors', []]])
  const s = snapshot()
  s.jobs = [job()]
  s.quotas = ['01', '02'].map(account => ({ backend: 'codex', account, plan: null, active: false,
    status: null, freshness: 'stale', windows: [{ label: 'w', remaining_percent: 42, resets: null }] }))
  let version = 1
  const $ = {
    state: {
      get: async (ref: { key: string }) => ({ value: values.get(ref.key), version }),
      set: async (ref: { key: string }, value: unknown) => {
        writes.push(ref.key)
        values.set(ref.key, value)
        return { isSet: true, version: ++version }
      },
    },
    process: { run: async (args: readonly string[]) => {
      calls.push([...args])
      const value = { ...s, jobs: [{}], peers: null, errors: [] }
      return { stdout: JSON.stringify(value), exitCode: 0, isStdoutTruncated: false }
    } },
  } as unknown as EngineInterface
  return { $, calls, values, s, writes }
}

test('periodic quotas update without a Bridge worker', async () => {
  const w = quotaEngine()
  await quotaTick(w.$)
  expect(w.calls).toEqual([['agent-accounts', 'snapshot'], ['agent-accounts', 'refresh', '--backend', 'all', '--if-stale'], ['agent-accounts', 'snapshot']])
  expect((w.values.get('quotas') as WakeQuota[]).map(quota => [quota.account, quota.freshness])).toEqual([
    ['01', 'stale'], ['02', 'stale'],
  ])
})

test('a stale saved login uses the session limits across both snapshot reads until reset', async () => {
  const w = quotaEngine()
  const row = { ...w.s.quotas[0]!, backend: 'claude', status: 'cswap stale', active: true, windows: [] }
  w.s.quotas = [row, { ...row, account: '02', active: false, status: 'relogin required' }]
  let now = Date.parse('2026-12-14T08:00:00Z')
  Object.assign(w.$, {
    clock: { now: async () => now },
    session: { usage: async () => ({ rateLimits: [
      { kind: 'five_hour', percentUsed: 97, resetsAt: '2026-12-14T10:00:00Z' },
      { kind: 'seven_day', percentUsed: 27, resetsAt: '2026-12-19T10:00:00Z' },
      { kind: 'spend_limit', percentUsed: 45 }, { kind: 'five_hour', percentUsed: -1 },
    ] }) },
  })
  const rows = () => w.values.get('quotas') as WakeQuota[]
  await quotaTick(w.$)
  expect(quotaText(rows()[0]!)).toContain('session*! h3%')
  expect(quotaText(rows()[0]!)).toContain('w73%')
  expect(quotaDetails(rows()[0]!, now).join(' ')).toContain('cswap add')
  expect(quotaText(rows()[1]!)).toContain('02 sign in')
  now = Date.parse('2026-12-14T10:00:00Z')
  await quotaTick(w.$)
  expect(rows()[0]!.parts.map(p => p.label)).toEqual(['w'])
  now = Date.parse('2026-12-19T10:00:00Z')
  await quotaTick(w.$)
  expect(quotaText(rows()[0]!)).toContain('01* cswap stale')
})

test('publishes the snapshot before a slow refresh and never overlaps a second refresh', async () => {
  const w = quotaEngine()
  const run = w.$.process.run
  let release: () => void = () => {}
  let started: () => void = () => {}
  const blocked = new Promise<void>(resolve => { release = resolve })
  const entered = new Promise<void>(resolve => { started = resolve })
  w.$.process.run = (async (args: readonly string[], options: unknown) => {
    if (args[1] === 'refresh') { started(); await blocked }
    return run(args as never, options as never)
  }) as typeof run
  const pending = quotaTick(w.$)
  await entered
  expect((w.values.get('quotas') as WakeQuota[]).length).toBe(2)
  await quotaTick(w.$)
  expect(w.calls.filter(args => args[1] === 'snapshot')).toHaveLength(2)
  release()
  await pending
  expect(w.calls.filter(args => args[1] === 'refresh')).toHaveLength(1)
})

test('an empty current reading cannot inherit another account reading by display number', async () => {
  const w = quotaEngine()
  const previous: WakeQuota = { cli: 'codex', account: '01', plan: '', active: false,
    freshness: 'stale', parts: [{ label: 'w', pct: 17, resets: null }] }
  w.values.set('chips', [chip('owner')])
  w.values.set('quotas', [previous])
  w.s.quotas[0]!.windows = []
  await quotaTick(w.$)
  expect((w.values.get('quotas') as WakeQuota[])[0]?.parts).toEqual([])
})

test('unchanged quotas avoid writes while a changed freshness reading still publishes', async () => {
  const w = quotaEngine()
  w.values.set('chips', [chip('owner')])
  await quotaTick(w.$)
  expect(w.writes).toEqual(['quotas'])
  w.writes.length = 0
  await quotaTick(w.$)
  expect(w.writes).toEqual([])
  w.s.quotas[0]!.freshness = 'unknown'
  await quotaTick(w.$)
  expect(w.writes).toEqual(['quotas'])
})

test('an empty quota reading adopts metadata without retaining old account numbers', async () => {
  const w = quotaEngine()
  const previous: WakeQuota = { cli: 'codex', account: '01', plan: 'old', active: false,
    freshness: 'fresh', parts: [{ label: 'w', pct: 17, resets: null }] }
  w.values.set('chips', [chip('owner')])
  w.values.set('quotas', [previous])
  Object.assign(w.s.quotas[0]!, { windows: [], freshness: 'unknown', active: true, plan: 'current' })
  await quotaTick(w.$)
  expect(w.writes).toEqual(['quotas'])
  expect((w.values.get('quotas') as WakeQuota[])[0]).toMatchObject({
    ...previous, parts: [], freshness: 'unknown', active: true, plan: 'current',
  })
  w.writes.length = 0
  await quotaTick(w.$)
  expect(w.writes).toEqual([])
})

test('quota rows remain visible without active Bridge work', async ($, on) => {
  mock.clock(on, { now: 1_000_000 })
  mock.env(on, { HOME: '/home/u' })
  on('http.fetch', () => ({ deny: 'offline test' }))
  on('session.cwd', () => ({ value: '/repo' }))
  on('ui.render', () => ({ type: 'Text', props: {}, children: ['engine'] }) as never)
  let active = true
  on('state.get', { plugin: 'wake', key: 'chips' }, () => ({ value: { value: [
    { ...chip('owner', active), title: 'Quota crew', awaitingRoot: !active },
  ], version: 1 } }))
  on('state.get', { plugin: 'wake', key: 'quotas' }, () => ({ value: { value: [
    { cli: 'codex', account: '99', plan: '', active: false, freshness: 'fresh', parts: [{ label: 'w', pct: 17, resets: null }] },
  ], version: 1 } }))
  type Node = string | { children?: Node[] }
  const text = (node: Node): string => typeof node === 'string' ? node : (node.children ?? []).map(text).join('')
  for (const running of [true, false]) {
    active = running
    const bar = await $.ui.mount({ plugin: 'wake', surface: 'terminal', component: 'AbovePrompt',
      props: { hasSurvey: false, isWorking: false, maxRows: 16, bodyColumns: 100, scroll: { offset: 0, bodyRows: 16 } },
    } as never)
    const rendered = text((await bar.drawn()) as Node)
    expect(rendered).toContain('Quota crew')
    expect(rendered.includes('w17%')).toBe(true)
    await bar.unmount()
  }
  const summary = await $.command.run({ command: 'wake', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: false, columns: 100 } } as never)
  expect(summary.text).toContain('w17%')
})

test('while a Bridge worker runs, readings older than two minutes are due', async () => {
  const w = quotaEngine()
  w.values.set('chips', [chip('owner', true)])
  await quotaTick(w.$)
  expect(w.calls.filter(args => args[1] === 'refresh')).toEqual([['agent-accounts', 'refresh', '--backend', 'all', '--if-stale', '--max-age', '120']])
})

test('a finished account tool asks for its own backend, not the ten-minute freshness rule', async () => {
  const w = quotaEngine()
  await quotaTick(w.$, 'claude')
  expect(w.calls.filter(args => args[1] === 'refresh')).toEqual([['agent-accounts', 'refresh', '--backend', 'claude']])
})
