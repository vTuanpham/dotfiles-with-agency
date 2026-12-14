import { expect, test } from 'claude-code/testing'
import { effortDots, levelsFor, readInventory } from '../hooks/sources/efforts'

test('effort levels come from the native inventory, never a fixed scale', () => {
  const codex = readInventory('codex', JSON.stringify({ models: [
    { id: 'gpt-6.1-sol', efforts: ['low', 'medium', 'high', 'xhigh', 'max', 'ultra'] },
    { id: 'mystery', efforts: null },
  ] }))
  expect(codex['gpt-6.1-sol']).toEqual(['low', 'medium', 'high', 'xhigh', 'max', 'ultra'])
  expect(codex.mystery).toBeUndefined() // unknown stays unknown
  // Unordered sibling IDs alone cannot establish the order of a session's choices.
  const agy = readInventory('agy', JSON.stringify({ models: [
    { id: 'gemini-3.8-flash-high', efforts: null }, { id: 'gemini-3.8-flash-low', efforts: null }, { id: 'gemini-3.8-flash-medium', efforts: null },
  ] }))
  expect(agy).toEqual({})
  expect(effortDots('high', codex['gpt-6.1-sol'])).toBe('●●●○○○')
  for (const backend of ['codex', 'claude', 'opencode', 'agy']) {
    const models = [{ id: 'x', model: 'resolved', efforts: ['quiet', 'warp', 'high'] }]
    const next = readInventory(backend, JSON.stringify({ models }))
    expect(effortDots('warp', next.x)).toBe('●●○')
    if (backend === 'claude') expect(next.resolved).toEqual(next.x)
  }
  for (const efforts of [['high', 'high'], ['high', 1], ['high', '']])
    expect(readInventory('codex', JSON.stringify({ models: [{ id: 'x', efforts }] })).x).toBeUndefined()
  expect(readInventory('codex', JSON.stringify({ nope: 1 }))).toEqual({})
})

test('a full Claude model ID uses only a proven binding, and an effort off the scale shows no meter', () => {
  const claude = { claude: readInventory('claude', JSON.stringify({ models: [
    { id: 'opus', model: 'claude-opus-5-5', efforts: ['low', 'medium', 'high', 'xhigh', 'max'] },
  ] })) }
  expect(levelsFor(claude, 'claude', 'claude-opus-4-5')).toBeUndefined()
  expect(levelsFor(claude, 'claude', 'claude-opus-5-5[1m]')).toEqual(claude.claude.opus)
  expect(levelsFor(claude, 'claude', 'claude-opus-5-5')).toEqual(['low', 'medium', 'high', 'xhigh', 'max'])
  expect(levelsFor(claude, 'claude', 'claude-haiku-5-5')).toBeUndefined()
  expect(effortDots('ultra', claude.claude.opus)).toBeUndefined()
})
