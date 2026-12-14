import { expect, mock, test } from "bun:test"
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"

let refresh
mock.module("@opencode/plugin/tui", () => ({ Plugin: { define: plugin => plugin } }))
mock.module("solid-js", () => ({
  createRoot: setup => setup(() => {}),
  createEffect: effect => { refresh = effect; effect() },
}))
const { default: plugin } = await import("../opencode/bridge-tabs/tui.js")

test("the local TUI publishes only its open IDs and retires the file on close", async () => {
  const previous = process.env.XDG_STATE_HOME
  const dir = mkdtempSync(join(tmpdir(), "bridge-tabs-"))
  try {
    process.env.XDG_STATE_HOME = dir
    mkdirSync(join(dir, "opencode"))
    let tabs = [{ sessionID: "ses_a" }, { sessionID: "ses_b" }, { sessionID: "invalid" }]
    let route = { type: "session", sessionID: "ses_b" }
    const close = await plugin.setup({
      client: { server: { info: async () => ({ pid: 42 }) } },
      ui: { tabs: { list: () => tabs }, router: { current: () => route } },
    })
    const path = join(dir, "opencode", `bridge-tabs-${process.pid}.json`)
    const read = () => JSON.parse(readFileSync(path, "utf8"))
    expect(statSync(path).mode & 0o777).toBe(0o600)
    expect(read()).toEqual({ server: 42, start: expect.stringMatching(/^\d+$/), sessions: ["ses_a", "ses_b"] })
    tabs = []
    refresh()
    expect(read().sessions).toEqual(["ses_b"])
    route = { type: "home" }
    refresh()
    expect(existsSync(path)).toBe(false)
    tabs = [{ sessionID: "ses_c" }]
    refresh()
    expect(read().sessions).toEqual(["ses_c"])
    close()
    expect(existsSync(path)).toBe(false)
  } finally {
    if (previous === undefined) delete process.env.XDG_STATE_HOME
    else process.env.XDG_STATE_HOME = previous
    rmSync(dir, { recursive: true, force: true })
  }
})
