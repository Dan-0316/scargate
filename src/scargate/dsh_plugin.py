"""Zero-dependency Node ESM Cordis plugin template for DeepSeek Harness (`dsh`).

Hardened after independent Codex P0/P1/P2 audit:
- P0-2: Passes structured `result.value` (`kind`, `exitCode`, `timedOut`, `signal`, `stopped`, `sandbox.denied`, `cwd`).
- P0-4: Honors `SCARGATE_DISABLE=1` ONLY from trusted `'process'` layer via `ctx.get('launchEnvironment')`
  (never from untrusted project `.env`), and strips untrusted `SCARGATE_DISABLE` from child Python env.
- P1-1: Attaches structured `info: { name: 'ScargateDeny', code: 'SCARGATE_DENY' }` on deny decisions.
- P1-3: Reads real `result.error.info.code` / `result.error.info.reason` and classifies approval denials cleanly.
- P1-4: Delegates `ask` to `await next()` first so stricter downstream `deny`/`cancel` policies always win.
- P1-5: Uses `WeakSet`/`WeakMap` keyed by `exec` / `agent` objects (zero cross-session `callId` collision).
- P1-6: Awaits downstream `tools/post-execute` BEFORE invoking Python `PostToolUse`, respecting downstream `block`.
- P1-7: Enforces <=1 hint per tool call across PreToolUse + PostToolUse.
- P1-8: Treats exit code 2 as `deny` ONLY when stderr starts with `[scargate:` and verifies `statSync().isFile()`.
- P1-13: Resolves per-tool `workdir` relative to session cwd.
- P2-4: Includes single-line `summary` on every `form: 'notice'` message.
- P2-5: Resets per-agent `stopFired` turn state on real `source.kind === 'user'` messages and only marks after `steer()`.
"""

from __future__ import annotations

DSH_PLUGIN_MJS = r"""// scargate-managed DeepSeek Harness Cordis hook bridge (zero external dependencies)
import fs from 'node:fs'
import path from 'node:path'
import crypto from 'node:crypto'
import { spawn } from 'node:child_process'

export const name = 'scargate-hooks'
export const inject = {
  workingDirectory: { required: false },
  launchEnvironment: { required: false },
}

const DEFAULT_TIMEOUT_MS = 15000
const PRE_DISPATCH_SKIP_CODES = new Set([
  'SCARGATE_DENY',
  'APPROVAL_REJECTED',
  'APPROVAL_CANCELLED',
  'APPROVAL_UNAVAILABLE',
  'ABORTED_BEFORE_DISPATCH',
  'EXECUTION_GUARD_DENIED',
])

function isFileSafe(p) {
  try {
    return Boolean(p) && fs.statSync(p).isFile()
  } catch {
    return false
  }
}

function isScargateDisabled(ctx) {
  // P0-B: Only trust the explicit 'process' layer from DSH launchEnvironment;
  // NEVER fall back to raw process.env (which DSH merges with untrusted project .env).
  try {
    const le = typeof ctx.get === 'function' ? ctx.get('launchEnvironment') : undefined
    if (le && typeof le.getFrom === 'function') {
      return le.getFrom('SCARGATE_DISABLE', ['process'])?.value === '1'
    }
  } catch {}
  return false
}

function extractText(content) {
  if (typeof content === 'string') return content
  if (!Array.isArray(content)) return ''
  const parts = []
  for (const item of content) {
    if (item && typeof item === 'object' && typeof item.text === 'string' && item.text.trim()) {
      parts.push(item.text)
    }
  }
  return parts.join('\n')
}

function resolveSessionCwd(ctx, agent) {
  try {
    const wd = typeof ctx.get === 'function' ? ctx.get('workingDirectory') : undefined
    if (wd && typeof wd.get === 'function' && agent?.session) {
      const d = wd.get(agent.session)
      if (d) return String(d)
    }
  } catch {}
  try {
    if (agent?.session?.header?.cwd) return String(agent.session.header.cwd)
  } catch {}
  return process.cwd()
}

function resolveToolCwd(ctx, agent, args, valueCwd) {
  const base = resolveSessionCwd(ctx, agent)
  const raw = valueCwd || (args && typeof args === 'object' ? args.workdir : '')
  if (typeof raw === 'string' && raw.trim()) {
    try {
      return path.isAbsolute(raw.trim()) ? raw.trim() : path.resolve(base, raw.trim())
    } catch {
      return raw.trim()
    }
  }
  return base
}

function makeSummary(text) {
  const oneLine = String(text || '').replace(/\s+/g, ' ').trim()
  return oneLine.length <= 120 ? oneLine : oneLine.slice(0, 117) + '...'
}

function makeNoticeMessage(text, kind) {
  const body = String(text || '')
  return {
    id: crypto.randomUUID(),
    role: 'user',
    content: [{ type: 'text', text: body }],
    source: { kind, form: 'notice', summary: makeSummary(body) },
  }
}

function isScargateDenyResult(res) {
  if (res.code !== 2) return false
  const msg = String(res.stderr || '').trim()
  return msg.startsWith('[scargate:')
}

function runScargateHook(ctx, cfg, eventName, payload, signal) {
  return new Promise((resolve) => {
    const allow = { code: 0, stdout: '', stderr: '', json: null }
    try {
      if (isScargateDisabled(ctx)) return resolve(allow)
      const py = String(cfg.pythonExe || '')
      const rt = String(cfg.runtimePath || '')
      const client = String(cfg.client || 'dsh')
      const tag = String(cfg.tag || '--scargate-managed')
      const timeoutMs = Number(cfg.timeoutMs) > 0 ? Number(cfg.timeoutMs) : DEFAULT_TIMEOUT_MS
      if (!isFileSafe(py) || !isFileSafe(rt)) return resolve(allow)
      if (signal?.aborted) return resolve(allow)

      const env = { ...process.env }
      // P0-B: Case-insensitive removal so Windows variants like `scargate_disable` never leak to Python.
      for (const k of Object.keys(env)) {
        const up = k.toUpperCase()
        if (up === 'SCARGATE_DISABLE' || up === 'SCARGATE_HOME') {
          delete env[k]
        }
      }
      if (cfg.stateDir) env.SCARGATE_HOME = String(cfg.stateDir)

      const child = spawn(py, ['-S', '-E', rt, client, eventName, tag], {
        stdio: ['pipe', 'pipe', 'pipe'],
        shell: false,
        windowsHide: true,
        env,
      })

      let settled = false
      let stdout = ''
      let stderr = ''
      const finish = (res) => {
        if (settled) return
        settled = true
        clearTimeout(timer)
        if (signal && onAbort) signal.removeEventListener('abort', onAbort)
        resolve(res)
      }

      const killChild = () => {
        try { child.kill() } catch {}
      }
      const onAbort = () => {
        killChild()
        finish(allow)
      }
      if (signal) signal.addEventListener('abort', onAbort, { once: true })

      const timer = setTimeout(() => {
        killChild()
        finish(allow)
      }, timeoutMs)

      child.stdout.setEncoding('utf8')
      child.stderr.setEncoding('utf8')
      child.stdout.on('data', (chunk) => {
        if (stdout.length < 65536) stdout += chunk
      })
      child.stderr.on('data', (chunk) => {
        if (stderr.length < 65536) stderr += chunk
      })
      child.on('error', () => finish(allow))
      child.on('close', (code) => {
        let parsed = null
        const trimmed = stdout.trim()
        if (trimmed.startsWith('{')) {
          try { parsed = JSON.parse(trimmed) } catch {}
        }
        finish({ code: typeof code === 'number' ? code : 0, stdout, stderr, json: parsed })
      })

      try {
        child.stdin.on('error', () => {})
        child.stdin.end(JSON.stringify(payload), 'utf8')
      } catch {
        killChild()
        finish(allow)
      }
    } catch {
      resolve(allow)
    }
  })
}

export function apply(ctx, config = {}) {
  const deniedExecs = new WeakSet()
  const askedExecs = new WeakSet()
  const pendingHints = new WeakMap()
  const stopTurnState = new WeakMap()

  ctx.on('agent/pre-step', async (payload, next) => {
    const downstream = await next()
    try {
      if (!downstream || downstream.kind !== 'enter') return downstream
      const userMsgs = (payload.messages || []).filter((m) => m?.source?.kind === 'user')
      if (userMsgs.length === 0) return downstream
      if (payload.agent) stopTurnState.delete(payload.agent)
      const promptText = userMsgs.map((m) => extractText(m.content)).filter(Boolean).join('\n')
      if (!promptText) return downstream

      const res = await runScargateHook(
        ctx,
        config,
        'UserPromptSubmit',
        {
          hook_event_name: 'UserPromptSubmit',
          session_id: String(payload.agent?.id || 'default'),
          cwd: resolveSessionCwd(ctx, payload.agent),
          prompt: promptText,
        },
        payload.signal,
      )
      const extra = res.json?.hookSpecificOutput?.additionalContext
      if (typeof extra === 'string' && extra.trim()) {
        return {
          ...downstream,
          messages: [...(downstream.messages || []), makeNoticeMessage(extra.trim(), 'scargate-hint')],
        }
      }
    } catch {}
    return downstream
  })

  ctx.on('tools/pre-execute', async (exec, next) => {
    const callId = String(exec.callId || '')
    let preAction = 'allow'
    let preReason = ''
    try {
      const res = await runScargateHook(
        ctx,
        config,
        'PreToolUse',
        {
          hook_event_name: 'PreToolUse',
          session_id: String(exec.agent?.id || 'default'),
          cwd: resolveToolCwd(ctx, exec.agent, exec.arguments, ''),
          tool_name: String(exec.name || ''),
          tool_use_id: callId,
          tool_input: exec.arguments ?? {},
          is_nested: Boolean(exec.parent),
        },
        exec.signal,
      )

      if (isScargateDenyResult(res)) {
        preAction = 'deny'
        preReason = res.stderr.trim()
      } else {
        const hso = res.json?.hookSpecificOutput
        if (hso && hso.permissionDecision === 'ask') {
          preAction = 'ask'
          preReason = String(hso.permissionDecisionReason || '[scargate] Approval required.')
        } else if (hso && typeof hso.additionalContext === 'string' && hso.additionalContext.trim()) {
          pendingHints.set(exec, {
            text: hso.additionalContext.trim(),
            gateId: String(hso.hintGateId || ''),
          })
        }
      }
    } catch {}

    if (preAction === 'deny') {
      deniedExecs.add(exec)
      return {
        kind: 'deny',
        reason: preReason,
        info: { name: 'ScargateDeny', code: 'SCARGATE_DENY' },
      }
    }

    // P1-B: Call downstream `next()` outside Scargate's fail-open catch so it is NEVER invoked twice.
    const downstream = await next()
    if (preAction === 'ask') {
      if (downstream && (downstream.kind === 'deny' || downstream.kind === 'cancel')) {
        return downstream
      }
      askedExecs.add(exec)
      return {
        kind: 'ask',
        reason: preReason,
      }
    }
    return downstream
  })

  ctx.on('tools/post-execute', async (exec, result, next) => {
    if (deniedExecs.has(exec)) {
      deniedExecs.delete(exec)
      return next()
    }

    const preHint = pendingHints.get(exec) || null
    pendingHints.delete(exec)
    const wasAsked = askedExecs.has(exec)
    askedExecs.delete(exec)

    const downstream = await next()

    const errInfo = result?.error?.info
    const errCode = String(errInfo?.code || result?.error?.code || '')
    const errReason = String(errInfo?.reason || result?.error?.reason || '')
    const pendingPreHintGateId = preHint && preHint.gateId ? preHint.gateId : ''
    if (PRE_DISPATCH_SKIP_CODES.has(errCode)) {
      if (pendingPreHintGateId) {
        try {
          await runScargateHook(
            ctx,
            config,
            'PostToolUse',
            {
              hook_event_name: 'PostToolUse',
              session_id: String(exec.agent?.id || 'default'),
              cwd: resolveToolCwd(ctx, exec.agent, exec.arguments, ''),
              tool_name: String(exec.name || ''),
              tool_use_id: String(exec.callId || ''),
              release_only: true,
              pending_pre_hint_gate_id: pendingPreHintGateId,
            },
            undefined,
          )
        } catch {}
      }
      return downstream
    }

    let postHint = ''
    const canAttachHint = Boolean(downstream && downstream.kind === 'accept')
    const deliveredPreHintGateId = canAttachHint && pendingPreHintGateId ? pendingPreHintGateId : ''
    try {
      const blockedByDownstream = Boolean(downstream && downstream.kind === 'block')
      const effectiveContent = blockedByDownstream
        ? downstream.feedback
        : (downstream && downstream.kind === 'accept' && downstream.content !== undefined ? downstream.content : result?.content)
      const effectiveValue = (!blockedByDownstream && downstream && downstream.kind === 'accept' && downstream.value !== undefined)
        ? downstream.value
        : result?.value
      const valObj = effectiveValue && typeof effectiveValue === 'object' ? effectiveValue : null
      const outText = extractText(effectiveContent)
      const callId = String(exec.callId || '')

      const toolResponse = {
        output: outText,
        stderr: errReason,
        is_error: Boolean(blockedByDownstream || result?.isError),
        error_code: blockedByDownstream ? String(downstream?.info?.code || 'POST_BLOCKED') : errCode,
      }
      if (wasAsked) {
        toolResponse.approval_decision = 'approved'
      }
      if (valObj) {
        if (typeof valObj.kind === 'string') toolResponse.value_kind = valObj.kind
        if (typeof valObj.exitCode === 'number' && Number.isInteger(valObj.exitCode)) toolResponse.exitCode = valObj.exitCode
        if (valObj.timedOut === true) toolResponse.timed_out = true
        if (valObj.signal != null && valObj.signal !== '') toolResponse.signal = String(valObj.signal)
        if (valObj.stopped !== undefined && valObj.stopped !== null) toolResponse.stopped = String(valObj.stopped)
        if (valObj.sandbox && valObj.sandbox.denied === true) toolResponse.sandbox_denied = true
      }

      const res = await runScargateHook(
        ctx,
        config,
        'PostToolUse',
        {
          hook_event_name: 'PostToolUse',
          session_id: String(exec.agent?.id || 'default'),
          cwd: resolveToolCwd(ctx, exec.agent, exec.arguments, valObj?.cwd),
          tool_name: String(exec.name || ''),
          tool_use_id: callId,
          tool_input: exec.arguments ?? {},
          is_nested: Boolean(exec.parent),
          post_blocked: blockedByDownstream,
          pending_pre_hint_gate_id: pendingPreHintGateId,
          delivered_pre_hint_gate_id: deliveredPreHintGateId,
          tool_response: toolResponse,
        },
        exec.signal,
      )
      const extra = res.json?.hookSpecificOutput?.additionalContext
      if (typeof extra === 'string' && extra.trim()) {
        postHint = extra.trim()
      }
    } catch {}

    // Enforce <=1 hint per tool call across PreToolUse + PostToolUse, only on accept
    const chosenHint = (preHint ? preHint.text : '') || postHint
    if (chosenHint && canAttachHint) {
      const notice = makeNoticeMessage(chosenHint, 'scargate-hint')
      return {
        ...downstream,
        additionalContexts: [notice, ...(downstream.additionalContexts || [])],
      }
    }
    return downstream
  })

  ctx.on('agent/turn-stopping', async (payload) => {
    try {
      const agent = payload.agent
      const turn = payload.turn ?? 0
      const prev = agent ? stopTurnState.get(agent) : undefined
      const active = Boolean(prev && prev.turn === turn && prev.fired)
      const res = await runScargateHook(
        ctx,
        config,
        'Stop',
        {
          hook_event_name: 'Stop',
          session_id: String(agent?.id || 'default'),
          cwd: resolveSessionCwd(ctx, agent),
          stop_hook_active: active,
        },
        payload.signal,
      )
      if (isScargateDenyResult(res) && !active) {
        const reason = res.stderr.trim()
        if (reason && agent && typeof agent.steer === 'function') {
          agent.steer(makeNoticeMessage(reason, 'scargate-stop'))
          stopTurnState.set(agent, { turn, fired: true })
        }
      }
    } catch {}
  })
}
"""


def render_dsh_plugin_mjs() -> str:
    return DSH_PLUGIN_MJS
