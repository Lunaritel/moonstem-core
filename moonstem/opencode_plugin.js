// Moonstem for OpenCode: automatic recall from your shared Moonstem memory.
// Installed by `python -m moonstem install` (template: moonstem/opencode_plugin.js). Don't edit the
// copy in ~/.config/opencode/plugins: reinstalling overwrites it.
//
// How it works (OpenCode 2, the default export)
//   session hook "context"   runs just before each model request. Take the latest message you typed,
//                            ask the background Moonstem service (127.0.0.1, ~0.1 s) for relevant
//                            memory (once per new message, cached per session), and add it plus a
//                            short how-to to event.system for this request.
// OpenCode 1 (the named export `Moonstem`) does the same with chat.message +
// experimental.chat.system.transform.
// Unlike a block appended to the conversation, the memory here is REPLACED every turn, so old
// recalls never pile up in the context. Any error is swallowed: Moonstem must never break OpenCode.

import { execFile } from "node:child_process"
import { promises as fs } from "node:fs"
import os from "node:os"
import path from "node:path"

const PYTHON = "__MOONSTEM_PYTHON__"     // filled in by the installer
const HOME = process.env.MOONSTEM_DB ? path.dirname(process.env.MOONSTEM_DB) : path.join(os.homedir(), ".moonstem")
const PORT = Number(process.env.MOONSTEM_DAEMON_PORT || 47815)

const GUIDE = [
  "Moonstem is the user's long-term memory, shared with their other AI tools (moonstem_memory_* tools).",
  "Search it (memory_context) before answering personal or project questions it might know about.",
  "Save as you go: whenever the user tells you anything lasting about themselves or their projects",
  "(a fact, decision, preference, plan, person, deadline, something they're learning), save it in the same",
  "reply with memory_remember (or memory_update if a note already covers it) and mention it in a few words.",
  "Skip small talk and one-off requests. One idea per note, a clear title, a space (school|hobbies|habits|projects|writing),",
  "and 3-8 keywords people might ask with. Never save secrets. Real life and fiction never mix:",
  "story lore goes in that world's own universe.",
].join(" ")

const recalled = new Map()   // sessionID → memory block for the latest message

async function key() {
  const line = await fs.readFile(path.join(HOME, "daemon.header"), "utf8")
  return line.split(":").slice(1).join(":").trim()
}

// The service starts each hook reply with this secret. It is never sent to the port, so a reply
// without it came from some other program holding the port: ignore it.
async function proof() {
  try { return (await fs.readFile(path.join(HOME, "daemon.proof"), "utf8")).trim() } catch { return "" }
}

function unwrap(raw) {
  if (!raw || !raw.trim()) return ""
  try {
    return JSON.parse(raw)?.hookSpecificOutput?.additionalContext ?? ""
  } catch {
    return ""
  }
}

// Fast path: the background service. Slow path (service not running): run the search in Python
// once, which also starts the service so the next message takes the fast path.
async function recall(prompt) {
  const body = JSON.stringify({ prompt })
  try {
    const mark = await proof()
    const headers = { "X-Moonstem-Token": await key(), "Content-Type": "application/json" }
    if (mark) headers["X-Moonstem-Proof"] = "1"
    const res = await fetch(`http://127.0.0.1:${PORT}/hook`, {
      method: "POST", headers, body, signal: AbortSignal.timeout(3000),
    })
    if (res.ok) {
      const text = await res.text()
      if (!mark) return unwrap(text)
      if (text.startsWith(mark)) return unwrap(text.slice(mark.length))
    }
  } catch {}
  return await new Promise((resolve) => {
    const child = execFile(PYTHON, ["-m", "moonstem", "hook"], { timeout: 20000, windowsHide: true },
      (err, stdout) => resolve(err ? "" : unwrap(stdout)))
    child.stdin.end(body)
  })
}

// ------------------------------------------------------------------------------- OpenCode 2
// What you typed last, from the messages about to be sent. Content can be plain text or a list of
// parts; reminders OpenCode inserts are placed before your message, so the last user one is yours.
function lastUserText(messages) {
  for (let i = (messages || []).length - 1; i >= 0; i--) {
    const m = messages[i]
    if (!m || m.role !== "user") continue
    const content = m.content ?? m.parts ?? m.text
    if (typeof content === "string") return content.trim()
    if (Array.isArray(content)) {
      return content.filter((p) => p && p.type === "text" && !p.synthetic && typeof p.text === "string")
        .map((p) => p.text).join("\n").trim()
    }
    return ""
  }
  return ""
}

const latest = new Map()     // sessionID → { text, block }: one search per new message, not per request

async function memoryFor(sessionID, text) {
  const seen = latest.get(sessionID)
  if (seen && seen.text === text) return seen.block
  const block = await recall(text)
  latest.delete(sessionID)
  latest.set(sessionID, { text, block })
  if (latest.size > 50) latest.delete(latest.keys().next().value)   // keep the newest sessions only
  return block
}

async function setup(ctx) {
  const noop = async () => {}
  // OpenCode also calls setup with other contexts (e.g. the terminal UI): only the server one has sessions
  if (typeof ctx?.session?.hook !== "function") return noop
  try {
    await ctx.session.hook("context", async (event) => {
      try {
        if (!Array.isArray(event?.system)) return
        event.system.push({ type: "text", text: GUIDE })
        const text = lastUserText(event.messages)
        if (!text) return
        const block = await memoryFor(event.sessionID ?? "", text)
        if (block) event.system.push({ type: "text", text: block })
      } catch {}
    })
  } catch {}
  return noop                // hook registrations are removed by OpenCode when the plugin unloads
}

export default { id: "moonstem", setup }

// ------------------------------------------------------------------------------- OpenCode 1
export const Moonstem = async () => ({
  "chat.message": async (input, output) => {
    try {
      const text = (output.parts || [])
        .filter((p) => p.type === "text" && !p.synthetic)
        .map((p) => p.text)
        .join("\n")
        .trim()
      if (!text) return
      recalled.set(input.sessionID, await recall(text))
    } catch {}
  },
  "experimental.chat.system.transform": async (input, output) => {
    try {
      output.system.push(GUIDE)
      const block = input.sessionID ? recalled.get(input.sessionID) : ""
      if (block) output.system.push(block)
    } catch {}
  },
})
