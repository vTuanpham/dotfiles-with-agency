import { Plugin } from "@opencode/plugin/tui"
import { createEffect, createRoot } from "solid-js"
import { readFileSync, renameSync, rmSync, writeFileSync } from "node:fs"
import { homedir } from "node:os"
import { join } from "node:path"

export default Plugin.define({
  id: "agent-bridge-tabs",
  async setup(ctx) {
    if (process.env.AGENT_BRIDGE_WORKER || process.argv.some(arg =>
      arg === "--standalone" || arg === "--server" || arg.startsWith("--server="))) return

    const state = process.env.XDG_STATE_HOME || join(homedir(), ".local/state")
    const file = join(state, "opencode", `bridge-tabs-${process.pid}.json`)
    let server, start
    try {
      server = (await ctx.client.server.info()).pid
      const stat = readFileSync("/proc/self/stat", "utf8")
      start = stat.slice(stat.lastIndexOf(")") + 1).trim().split(/\s+/)[19]
    } catch {
      return
    }

    return createRoot(dispose => {
      let previous = ""
      function publish(ids) {
        const sessions = [...new Set(ids.filter(id => /^ses_[a-zA-Z0-9_-]+$/.test(id)))].sort()
        const data = sessions.length ? JSON.stringify({ server, start, sessions }) : ""
        if (data === previous) return
        const temp = file + "." + crypto.randomUUID()
        try {
          if (data) {
            writeFileSync(temp, data, { mode: 0o600, flag: "wx" })
            renameSync(temp, file)
          } else rmSync(file, { force: true })
          previous = data
        } catch {
          // Discovery must never interrupt a terminal session.
          try { rmSync(temp, { force: true }) } catch {}
        }
      }
      createEffect(() => {
        const ids = ctx.ui.tabs.list().map(tab => tab.sessionID)
        const route = ctx.ui.router.current()
        if (route.type === "session") ids.push(route.sessionID)
        publish(ids)
      })
      return () => { dispose(); publish([]) }
    })
  },
})
