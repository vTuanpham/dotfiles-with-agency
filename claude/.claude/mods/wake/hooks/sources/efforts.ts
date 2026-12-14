import type { EngineInterface } from 'claude-code'

/** Ordered model scales from `model-guide models --json`. */
export type EffortLevels = Record<string, Record<string, string[]>> // backend -> model id -> levels, weakest first

// AGY lists unordered sibling IDs. Bridge supplies its session's ordered options instead.
const BACKENDS = ['codex', 'claude', 'opencode'] as const

/** Strictly decode one backend's inventory; an unexpected shape yields nothing rather than a guess. */
export function readInventory(backend: string, stdout: string): Record<string, string[]> {
  const value: unknown = JSON.parse(stdout)
  if (typeof value !== 'object' || value === null || !Array.isArray((value as { models?: unknown }).models)) return {}
  const out: Record<string, string[]> = {}
  for (const row of (value as { models: unknown[] }).models) {
    if (typeof row !== 'object' || row === null) continue
    const { id, model, efforts } = row as { id?: unknown; model?: unknown; efforts?: unknown }
    if (typeof id !== 'string' || !id) continue
    if (Array.isArray(efforts) && efforts.length && efforts.every(e => typeof e === 'string' && /^[\w-]+$/.test(e))
      && new Set(efforts).size === efforts.length) {
      out[id] = efforts
      if (backend === 'claude' && typeof model === 'string' && model) out[model] = efforts
    }
  }
  return out
}

/** Ask the inventory for each backend in use; a backend that fails keeps its last known levels. */
export async function scanEfforts($: EngineInterface, backends: readonly string[], previous: EffortLevels): Promise<EffortLevels> {
  const next: EffortLevels = { ...previous }
  for (const backend of backends.filter((b): b is (typeof BACKENDS)[number] => (BACKENDS as readonly string[]).includes(b))) {
    const result = await $.process.run(['model-guide', 'models', '--backend', backend, '--json'], { timeoutMs: 60_000 }).catch(() => undefined)
    if (result?.exitCode !== 0 || result.isStdoutTruncated) continue
    try {
      const levels = readInventory(backend, result.stdout)
      if (Object.keys(levels).length) next[backend] = levels
    } catch { /* malformed output: keep what we had */ }
  }
  return next
}

/** An alias can resolve to a different release. Use only the catalog's actual bindings. */
export function levelsFor(all: EffortLevels, backend: string, model: string): string[] | undefined {
  const table = all[backend]
  if (!table || !model) return undefined
  if (Object.hasOwn(table, model)) return table[model]
  const base = model.replace(/\[1m\]$/, '')
  return backend === 'claude' && Object.hasOwn(table, base) ? table[base] : undefined
}

/** A meter on the model's own scale: one dot per level it offers, lit up to the chosen one. Unknown scale: undefined. */
export function effortDots(effort: string, levels: string[] | undefined): string | undefined {
  if (!levels?.length) return undefined
  const at = levels.indexOf(effort.toLowerCase())
  if (at < 0) return undefined
  return '●'.repeat(at + 1) + '○'.repeat(levels.length - at - 1)
}
